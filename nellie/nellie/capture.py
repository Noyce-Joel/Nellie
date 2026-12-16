"""Capture: a session's new transcript lines into its archive, and the store's housekeeping."""

import contextlib
import datetime as dt
import json
import os
import signal
import sys

from nellie import archive, config, disk, edits, evidence, inject, llm, projects, schedule, transcripts

SLICE_BYTES = 4 << 20
ALARM_S = 0


def capture_session(
    path,
    sid,
    key,
    pdir,
    excludes,
    ended=False,
    claude=None,
    root=None,
    compacted=False,
    reopened=False,
    start=None,
    defer_render=False,
    observe=False,
):
    """Register the session if new, then append its new transcript lines to its archive, one committed slice of
    about SLICE_BYTES at a time (a deadline only ever cuts off the tail): read and redact outside the state lock,
    append under it. If another capture moved the offset meanwhile, read again (twice at most). A compaction marks
    what is captured by then as due, however short."""
    # Interruption need not fire Stop. Record the checkout at registration so an explicit
    # pickup can check the branch even when the transcript is still empty at SessionStart.
    scope = None
    if reopened and start and config.opt("handoff", "on") != "off":
        with contextlib.suppress(OSError, ValueError):
            tree, branch, _ = evidence.checkout(start)
            if branch is not None:
                scope = [tree, branch]
    with schedule.lock():
        state = schedule.load()
        if projects.blocked(key, root, start or state["sessions"].get(path, {}).get("start"), state):
            return
        e = state["sessions"].setdefault(path, archive.new_entry(sid, key))
        # SessionStart can precede even the first complete record. Retry until we have captured something.
        if not e["cap_offset"] and transcripts.client_of(path) == "codex":
            e["client"] = "codex"
        if e.get("client") == "codex" and (codex := llm.find_codex()):  # for a job a Claude Code session starts
            state["codex_bin"] = codex
        newly = ended and not e["ended"]
        e["ended"] = (
            e["ended"] and not reopened
        ) or ended  # sticky against a late Stop; SessionStart (a resume) re-opens
        if reopened:
            # Keep this through SessionEnd. The final slice may carry no branch of its own.
            e.pop("registered_checkout", None)
            if scope:
                e["registered_checkout"] = scope
        if root:
            e.setdefault("root", root)
        if start:  # the folder it started in: what exclude_paths is checked against
            e.setdefault("start", start)
        if claude:
            state["claude_bin"] = claude
        config.save(config.STATE2, state)
    if newly:  # now due with no new text: a running distiller must still look again
        schedule.touch_pending()
    misses = 0
    try:  # SessionEnd's capture never leaves the rest to another (the app may delete the transcript once its hook
        # returns); each miss means the other one committed, so it still ends at the file's end
        while (ended or misses < 2) and os.path.exists(path):
            with schedule.lock():
                snap = dict(schedule.load()["sessions"][path])
            current = set(excludes).union(projects.excluded())
            text, off, meta = archive.capture_text(snap, path, current, SLICE_BYTES)
            if off == snap["cap_offset"]:
                break
            mark = None
            if observe and text and config.opt("handoff", "on") != "off":
                with contextlib.suppress(OSError, ValueError):  # optional, never hold up saving the turn
                    mark = evidence.checkpoint(snap, text, meta, current)
            with schedule.lock():
                state = schedule.load()
                e = state["sessions"][path]
                if projects.blocked(key, root, e.get("start"), state):
                    return
                if e["cap_offset"] != snap["cap_offset"] or set(projects.excluded()) - current:
                    misses += 1
                    continue
                # Publish the marker before the slice, even if a racing Stop wins this slice and then dies.
                with contextlib.suppress(OSError):
                    disk.atomic_write(inject.render_marker(pdir), "")
                archive.capture_commit(e, text, off, meta, os.path.join(pdir, "sessions"))
                if text:
                    if mark:
                        e["handoff"] = mark
                    else:
                        e.pop("handoff", None)
                config.save(config.STATE2, state)
            schedule.touch_pending()
    except Exception as ex:  # noqa: BLE001 - said in the digest too, not only in nellie.log; the next capture retries
        with schedule.lock(), contextlib.suppress(OSError, ValueError):
            st = schedule.load()
            inject.warn(
                pdir,
                projects.root_of(st["sessions"][path]),
                disk.load(config.STATUS, {}),
                st,
                f"turns aren't saved ({type(ex).__name__}: {ex})"[:200],
            )
        raise
    if compacted:
        with schedule.lock():
            state = schedule.load()
            state["sessions"][path]["compacted"] = state["sessions"][path]["conv_len"]
            config.save(config.STATE2, state)
        schedule.touch_pending()
    if defer_render:  # hook.sh starts the job with the same event, which renders before it distills
        return
    with schedule.lock(), contextlib.suppress(OSError, ValueError):  # its live line, at once
        state = schedule.load()
        inject.warn(pdir, projects.root_of(state["sessions"][path]), disk.load(config.STATUS, {}), state)


def housekeep(state, now):
    """Under the state lock (captures append under it): delete archive files older than `archive_days` (0, the
    default: never by age), then
    the oldest across all repos while they total over `archive_mb` (one with text still waiting only while over
    twice that), never a live session's; forget sessions whose transcript is gone and that hold nothing; keep 90 days
    of ledger and the last 1 MB of log; drop forgotten.md's and trash.md's lines older than `archive_days` (if set). memory.md and topic pages are never
    touched."""
    state["housekept"], sess = now, state["sessions"]
    for entry in sess.values():
        mark = entry.get("handoff")
        if mark:
            t = transcripts.local(mark.get("time"))
            if not t or now - t.timestamp() >= evidence.WINDOW or not os.path.isfile(entry.get("archive") or ""):
                entry.pop("handoff")
    live = {e.get("archive") for p, e in sess.items() if not schedule.finality(p, e, now)[1]}
    waiting = {e.get("archive") for e in sess.values() if e["conv_len"] > e["distilled"]}
    files = sorted(
        (os.path.getmtime(f), os.path.getsize(f), f)
        for f in disk.store_glob(  # oldest first
            config.M, "sessions", "*.md"
        )
        if os.path.isfile(f)
    )  # a dangling link: passed over
    total, cap, days = (
        sum(x[1] for x in files),
        max(1, config.opt("archive_mb", 200)) << 20,
        max(0, config.opt("archive_days", 0)),  # 0: no age cap, only the size cap
    )
    for second in (False, True):  # the age cap and finished files over the size cap; then waiting ones over twice it
        for mtime, size, f in files:
            if (
                f not in live
                and os.path.exists(f)
                and (
                    not second
                    and days
                    and now - mtime > days * config.DAY_S
                    or total > cap * (1 + second)
                    and (f in waiting) == second
                )
            ):
                with contextlib.suppress(OSError):
                    os.remove(f)
                    total -= size
    for p in [
        p
        for p, e in sess.items()
        if not os.path.exists(p)
        and e["conv_len"] <= e["distilled"]
        and not e.get("handoff")
        and not (e.get("skipped") and os.path.exists(e.get("archive") or ""))
    ]:  # a skip's note lasts as its text
        del sess[p]
    old = (dt.datetime.utcnow() - dt.timedelta(days=days)).date().isoformat()
    for fp in (
        []
        if not days
        else [
            p for n in (disk.FORGOTTEN, disk.TRASH) for p in [os.path.join(config.M, n)] + disk.store_glob(config.M, n)
        ]
    ):
        with contextlib.suppress(OSError, ValueError):  # a tombstone or trash row lasts archive_days, if set
            rows = disk.read(fp).split("\n")
            keep = [r for r in rows if not (m := edits.TOMB_LINE.match(r)) or m.group(1) >= old]
            if keep != rows:
                disk.atomic_write(fp, "\n".join(keep))
    cut = (dt.datetime.utcnow() - dt.timedelta(days=90)).isoformat()
    with contextlib.suppress(OSError):
        rows = open(config.LEDGER, errors="replace").readlines()
        if rows and rows[0] < cut:
            disk.atomic_write(config.LEDGER, "".join(r for r in rows if r >= cut))
    with contextlib.suppress(OSError), open(config.LOG, "r+b") as f:  # in place: every job's output is appended to it
        if f.seek(0, 2) > 1 << 20:  # ponytail: a line another job writes while this runs can be lost
            f.seek(-(1 << 20), 2)
            tail = f.read()
            f.seek(0)
            f.truncate(f.write(tail[tail.find(b"\n") + 1 :]))


def on_alarm(signum, frame):
    """A job's deadline. Takes no locks, since the main code may hold one: kill the model call's whole group, note
    it, exit. flock locks go with the process."""
    with contextlib.suppress(OSError, TypeError):
        os.killpg(llm.CHILD_PID, signal.SIGKILL)
    with contextlib.suppress(Exception):
        disk.atomic_write(
            config.STATUS,
            json.dumps(
                {
                    **disk.load(config.STATUS, {}),
                    "last_error": f"job deadline ({ALARM_S} s)",
                    "last_error_at": dt.datetime.utcnow().isoformat(),
                }
            ),
        )
    os._exit(1)


def arm(seconds):
    global ALARM_S
    ALARM_S = seconds
    signal.signal(signal.SIGALRM, on_alarm)
    signal.alarm(seconds)


def event(seconds, capture=False):
    """A hook's start: arm its deadline (first: even reading settings.json can hang), read its event, and capture the
    session it names into its folder's project. Returns the transcript's path once captured, "" for an event that
    names no session (with `capture`, nothing is done then), None when Nellie is off or the folder keeps no memory
    (never registered, never stored)."""
    arm(seconds)
    if config.disabled():
        return None
    ev = json.load(sys.stdin)
    tp, sid, name = ev.get("transcript_path"), ev.get("session_id"), ev.get("hook_event_name")
    if capture and not (tp and sid):
        return None
    cwd = os.path.realpath(projects.start_cwd(tp) or ev.get("cwd") or os.getcwd())
    excludes, root = projects.excluded(), projects.repo_root(cwd)
    if transcripts.under(cwd, excludes) or projects.ignored(root, cwd):
        return None
    if name == "Stop":
        archive.wait_for_final(tp, ev.get("last_assistant_message"))
    pdir = projects.project_dir(root)
    if projects.blocked(os.path.basename(pdir), root, cwd):
        return None
    os.makedirs(pdir, mode=0o700, exist_ok=True)
    if not (tp and sid):
        return ""
    capture_session(
        tp,
        sid,
        os.path.basename(pdir),
        pdir,
        excludes,
        ended=name == "SessionEnd",
        claude=llm.find_claude(),
        root=root,
        compacted=ev.get("source") == "compact",
        reopened=name == "SessionStart",
        start=cwd,
        defer_render=capture and name == "SessionEnd",
        observe=name in ("Stop", "SessionEnd") or (name == "SessionStart" and ev.get("source") == "startup"),
    )
    return tp
