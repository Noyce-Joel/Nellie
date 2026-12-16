"""Read-only checks on the local store. Print counts and fixed advice, never stored strings or exception text."""

import json
import math
import os
import stat
import time
from functools import lru_cache
from pathlib import Path

from nellie import archive, config, digest, disk, evidence, memory, pacing, projects, recall, schedule, transcripts


def _key(key):
    return isinstance(key, str) and key not in ("", ".", "..") and "/" not in key and "\0" not in key


def _session(e):
    """Validate the fields we depend on before doing arithmetic or constructing paths from state."""
    key = e["key"]
    if key == "":  # Older clients gave / an empty key. No project folder can be resolved safely.
        return (e.get("root") or e.get("start") or e.get("cwd")) == "/"
    return (
        _key(key)
        and all(
            isinstance(e.get(k), (str, type(None))) and "\0" not in (e.get(k) or "")
            for k in ("key", "root", "cwd", "start", "last_cwd", "archive")
        )
        and e.get("client") in (None, "claude", "codex")
        and isinstance(e.get("sid"), (str, type(None)))
        and type(e["cap_offset"]) is int
        and e["cap_offset"] >= 0
        and type(e.get("fails", 0)) is int
        and type(e["conv_len"]) is int
        and type(e["distilled"]) is int
        and 0 <= e["distilled"] <= e["conv_len"]
        and isinstance(e.get("ended"), bool)
        and isinstance(e.get("compacted", False), int)
        and math.isfinite(e.get("next_attempt", 0))
    )


def _load(issues):
    # schedule.load() would initialise a missing store. In particular, a fresh install has nothing to repair.
    try:
        if not stat.S_ISREG(os.lstat(config.STATE2).st_mode):
            raise OSError
        with open(config.STATE2, encoding="utf-8") as f:
            state = json.load(f)
        if type(state["version"]) is not int:
            raise ValueError
        if state["version"] != config.VERSION:
            issues.append("Unsupported state version. Update Nellie or use the version that wrote the store.")
            return "unsupported", {}
        if not isinstance(state["sessions"], dict) or not math.isfinite(state.get("pause_until", 0)):
            raise ValueError
        if not all(path and "\0" not in path and _session(e) for path, e in state["sessions"].items()):
            raise ValueError
        return "ok", state
    except FileNotFoundError:
        if os.path.exists(config.STATUS) or os.path.exists(config.LEDGER) or disk.store_glob(config.M, "sessions"):
            issues.append("State is missing from an existing store. Check your backup before starting a session.")
        return "missing", {}
    except OSError:
        issues.append("Cannot read state.v2.json. Check file permissions and access to the store.")
        return "unreadable", {}
    except (ValueError, TypeError, KeyError, RecursionError, OverflowError):
        issues.append("Invalid state.v2.json. Preserve the store and check your backup before running more jobs.")
        return "invalid", {}


def _visible(state):
    # project_dir() can take a lock and save a mapping even with create=False.
    excluded = projects.excluded()
    ignored = lru_cache(None)(projects.ignored)

    @lru_cache(None)
    def blocked(key):
        return projects.blocked(key, state=state)

    sessions, registered = {}, set()
    for path, e in state["sessions"].items():
        registered.add(e["key"])
        if not e["key"] or blocked(e["key"]) or ignored(projects.root_of(e), e.get("start")):
            continue
        if excluded and any(
            transcripts.under(os.path.realpath(p), excluded) for p in (e.get("start"), e.get("last_cwd")) if p
        ):
            continue
        sessions[path] = e
    # A project may outlive every transcript. Don't reintroduce sessions filtered out above.
    keys = {e["key"] for e in sessions.values()}
    for root, key in projects.rows():
        if _key(key) and key not in registered and os.path.isabs(root) and not blocked(key) and not ignored(root):
            keys.add(key)
    return sessions, keys


def _summaries(state, sessions, issues, now):
    enabled = config.opt("model", "haiku") != "none"
    cap = config.opt("daily_call_cap", 80)
    try:
        if os.path.lexists(config.LEDGER) and not os.path.isfile(config.LEDGER):
            raise OSError
        calls = config.calls_today(now)
    except OSError:
        issues.append("Cannot check the daily cap. Check access to ledger.tsv.")
        calls = None
    capped = calls is not None and calls >= cap
    paused = state.get("pause_until", 0) > now
    waiting = {p: e for p, e in sessions.items() if e["conv_len"] > e["distilled"]}
    failed = sum(bool(e.get("last_error") or e.get("fails")) for e in waiting.values())
    skipped = sum(len(e["skipped"]) for e in sessions.values() if isinstance(e.get("skipped"), list))
    due = schedule.due(waiting, now) if enabled else []
    # A job runs on the next event. Allow a full job after an idle day, and don't count brand-new
    # imports of old sessions or sessions already waiting for a scheduled retry.
    cutoff = now - schedule.FINAL_IDLE_S - pacing.JOB_TIMEOUT_S
    overdue = 0
    if not paused and not capped:
        for path in due:
            e = waiting[path]
            stamp = disk.stat(e.get("archive")) if e.get("archive") else None
            if (
                stamp
                and stamp[0] / 1e9 < cutoff
                and schedule.last_seen(path, e) < cutoff
                and e.get("next_attempt", 0) <= now
            ):
                overdue += 1
    if enabled and (paused or failed):
        issues.append("Check nellie status locally. After fixing the cause, run nellie retry to clear back-offs.")
    if enabled and capped:
        issues.append("Daily call cap reached. Calls can resume after local midnight.")
    if skipped:
        issues.append("Skipped text was left out of summaries. Check nellie status and the retained archives locally.")
    if overdue:
        issues.append("Some summaries have waited over a day. Start a session and check nellie status after the job.")
    return dict(
        enabled=enabled,
        calls_today=calls,
        daily_call_cap=cap,
        capped=capped,
        paused=paused,
        pending_chars=sum(e["conv_len"] - e["distilled"] for e in waiting.values()),
        due=len(due),
        overdue=overdue,
        failed=failed,
        skipped=skipped,
    )


def _checkpoint(e, handoff, now):
    """Check only recent, undismissed sources. A checkpoint needn't yield a handoff for this checkout."""
    mark = e.get("handoff")
    if not mark or not handoff["enabled"]:
        return
    try:
        t = transcripts.local(mark["time"])
        if not t:
            raise ValueError
        if mark.get("dismissed") or not 0 <= now - t.timestamp() < evidence.WINDOW:
            return
        if not evidence.rows(e):  # bounded, hash-checked archive tail
            raise ValueError
        handoff["checkpoints"] += 1
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        handoff["invalid"] += 1


def _archives(sessions, issues, now):
    counts = dict(checked=0, missing=0, possibly_expired=0, invalid=0, collisions=0)
    handoff = dict(enabled=config.opt("handoff", "on") != "off", checkpoints=0, invalid=0)
    seen = set()

    @lru_cache(None)
    def safe_directory(key):
        base = Path(config.M, "projects", key, "sessions")
        if not (base.is_symlink() or base.parent.is_symlink() or base.parent.parent.is_symlink()):
            return base
        return None

    for transcript, e in sessions.items():
        if not e.get("archive"):
            counts["missing"] += bool(e["conv_len"] or e.get("handoff"))
            continue
        path = Path(e["archive"])
        counts["checked"] += 1
        try:
            if path.parent != safe_directory(e["key"]) or path.suffix != ".md":
                raise ValueError
            info = path.lstat()
            ident = (info.st_dev, info.st_ino)
            if ident in seen:
                counts["collisions"] += 1
                continue
            seen.add(ident)
            if not stat.S_ISREG(info.st_mode) or not archive.owns(e, str(path)):
                raise ValueError
            # Check the headings and a lower bound on the conversation size. A very long segment card
            # can push the second heading outside the sample, so never require a full archive scan.
            with path.open("rb") as f:
                head = f.read(8192)
            if archive.CARD_H.encode() not in head:
                raise ValueError
            before, heading, _ = head.partition(archive.CONV_H.encode())
            if (not heading and info.st_size <= len(head)) or len(before) + len(heading) + e["conv_len"] > info.st_size:
                raise ValueError
            _checkpoint(e, handoff, now)
        except FileNotFoundError:
            counts["missing"] += 1
            # Retention can remove a completed archive before its host transcript and registration disappear.
            if e["conv_len"] == e["distilled"] and schedule.finality(transcript, e, now)[1]:
                counts["possibly_expired"] += 1
        except (OSError, ValueError):
            counts["invalid"] += 1
    if counts["missing"] > counts["possibly_expired"]:
        issues.append("A live or pending archive is missing. Check retention or a backup before starting a session.")
    if counts["invalid"] or counts["collisions"]:
        issues.append("Check archive locations, headers and ownership against a backup before running more jobs.")
    if handoff["invalid"]:
        issues.append("Handoff evidence is missing or changed. A fresh turn can create a new checkpoint.")
    return counts, handoff


def _valid_cache(path, counts):
    if path.name == "recall.tsv":
        for line in disk.read(path).splitlines():
            suffix, fid, text = line.split("\t")
            if not suffix or not fid or not json.loads(f'"{text}"'):
                return False
        return True  # an empty edit index is normal
    obj = disk.load(path, None)
    if path.name == "recall.json":
        facts, terms = obj["facts"], obj["terms"]
        return (
            isinstance(facts, list)
            and all(isinstance(row, list) and len(row) == 4 and all(isinstance(x, str) for x in row) for row in facts)
            and isinstance(terms, dict)
            and all(
                isinstance(post, list) and all(type(i) is int and 0 <= i < len(facts) for i in post)
                for post in terms.values()
            )
        )
    message = obj.get("systemMessage", "")
    if not isinstance(message, str):
        return False
    if message.startswith("nellie: turns aren't saved ("):
        counts["capture_failed"] = True
    if "hookSpecificOutput" not in obj:
        return bool(message)  # startup can have just a warning
    out = obj["hookSpecificOutput"]
    return out["hookEventName"] == "SessionStart" and isinstance(out["additionalContext"], str)


def _caches(keys, issues):
    counts = dict(checked=0, stale=0, invalid=0, missing=0, refresh_pending=0, refresh_on_start=0, capture_failed=False)

    def check(path, newest, template, required=False):
        if not os.path.lexists(path):
            counts["missing"] += bool(required)
            return
        counts["checked"] += 1
        try:
            if path.is_symlink() or not path.is_file() or not _valid_cache(path, counts):
                counts["invalid"] += 1
            elif (stamp := path.stat().st_mtime_ns) < newest:
                counts["stale"] += 1
            elif stamp < template:  # hook.sh refreshes an older template on startup
                counts["refresh_on_start"] += 1
        except (OSError, ValueError, TypeError, AttributeError, KeyError, RecursionError):
            counts["invalid"] += 1

    def newest(*paths):
        return max((disk.stat(p) or (0, 0))[0] for p in paths)

    def facts(path):
        return not path.is_symlink() and path.is_file() and bool(memory.parse(disk.read(path))["facts"])

    shared = newest(config.RULES, config.USER)
    reminders = newest(recall.__file__)
    startup = max(reminders, newest(digest.__file__))
    check(Path(config.GLOBAL), shared, startup)
    for key in keys:
        p = Path(config.M, "projects", key)
        if p.parent.is_symlink() or p.is_symlink() or (p / "topics").is_symlink():
            counts["invalid"] += 1
            continue
        folder = p / "sessions"
        if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
            counts["capture_failed"] = True
        pending = (p / ".needs-render").exists()
        counts["refresh_pending"] += pending
        inject, prompt, edit = p / "inject.json", p / "recall.json", p / "recall.tsv"
        md = p / "memory.md"
        topics = [f for f in (p / "topics").glob("*.md") if f.stem not in recall.NEVER]
        notes = newest(md, p / "topics", *topics)

        # No digest is required for an empty project. Read notes only if files are missing, never to rebuild them.
        missing = not pending and not all(f.exists() for f in (inject, prompt, edit))
        active = missing and facts(md)
        indexes = missing and (active or prompt.exists() or edit.exists() or any(map(facts, topics)))
        check(inject, max(shared, notes, newest(p / "rules.md")), startup, active)
        check(prompt, notes, reminders, indexes)
        check(edit, notes, reminders, indexes)
    if counts["capture_failed"]:
        issues.append("Capture failed. Check that sessions is a writable directory in each project store.")
    if counts["invalid"] or counts["missing"]:
        issues.append("Startup or reminder files need rebuilding. Run nellie show --render in the affected repo.")
    if counts["stale"]:
        issues.append(
            "Saved notes are newer than caches. Start another session or run nellie show --render in the repo."
        )
    return counts


def diagnose():
    now, issues = time.time(), []
    health, state = _load(issues)
    hooks = {"claude": "unknown", "codex": "unknown"}
    result = dict(state=health, hooks=hooks, issues=issues)
    settings = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude", "settings.json")
    if any(
        os.path.lexists(p) and not os.path.isfile(p) for p in (settings, Path(config.M, "options.json"), config.PATHS)
    ):
        issues.append("Check settings.json, options.json and paths.tsv. An existing path is not a regular file.")
    elif config.disabled():
        issues.append("Nellie is disabled in Claude settings. Enable it there to resume capture.")
        hooks.update(claude="disabled", codex="disabled")
    elif state:
        try:
            if os.path.lexists(config.STATUS) and (
                not os.path.isfile(config.STATUS) or not isinstance(disk.load(config.STATUS, None), dict)
            ):
                issues.append("Cannot read status.json as a record. Check access and file contents locally.")
            sessions, keys = _visible(state)
            for e in sessions.values():
                # adopt can register and capture text too. Only count evidence of a hook event.
                if e.get("ended") or e.get("compacted") or e.get("handoff") or e.get("registered_checkout"):
                    hooks[e.get("client") or "claude"] = "observed"
            archives, handoff = _archives(sessions, issues, now)
            result.update(
                sessions=len(sessions),
                ended=sum(e["ended"] for e in sessions.values()),
                summaries=_summaries(state, sessions, issues, now),
                archives=archives,
                handoff=handoff,
                caches=_caches(keys, issues),
            )
        except (ValueError, TypeError, OverflowError, OSError):
            issues.append("Could not inspect the store. Check settings, file permissions and state.v2.json.")
    populated = result.get("sessions") or result.get("caches", {}).get("checked")
    result["verdict"] = "attention" if issues else "ok" if populated else "empty"
    return result


def _fields(result):
    """Use the same labels and counts in a terminal and redirected output."""

    def details(counts, *fields):
        return "".join(f", {counts[k]} {k.replace('_', ' ')}" for k in fields if counts[k])

    hooks = result["hooks"]
    yield "Past hooks", f"Claude Code {hooks['claude']}, Codex {hooks['codex']}. Trust not checked."
    if result["verdict"] == "empty":
        yield (
            "Next step",
            "Start a session in an included repo, finish a turn and check again. In Codex, review /hooks.",
        )
    elif "sessions" in result:
        s, a, h, c = (result[k] for k in ("summaries", "archives", "handoff", "caches"))
        yield "Sessions", f"{result['sessions']} total, {result['ended']} ended"
        archives = f"{a['checked']} checked" + details(a, "missing", "invalid", "collisions")
        if a["possibly_expired"]:
            archives += f" ({a['possibly_expired']} may be from retention)"
        yield "Archives", archives
        if s["enabled"]:
            calls = s["calls_today"] if s["calls_today"] is not None else "?"
            summary = f"{s['pending_chars']:,} characters pending, {s['due']} due"
            summary += details(s, "overdue", "failed", "skipped")
            summary += f" · {calls}/{s['daily_call_cap']} calls today"
            yield "Summaries", summary + (" (paused)" if s["paused"] else "")
        else:
            yield "Summaries", "off (archive only)"
        count = h["checkpoints"]
        checkpoints = f"{'on' if h['enabled'] else 'off'}, {count} recent checkpoint{'s' if count != 1 else ''}"
        yield "Handoff", checkpoints + details(h, "invalid")
        caches = f"{c['checked']} files checked" + details(c, "stale", "missing", "invalid", "refresh_pending")
        if c["refresh_on_start"]:
            caches += f", {c['refresh_on_start']} due for refresh next session"
        yield "Startup & recall", caches


def _print(result, view=None):
    verdict = {"ok": "Local checks passed", "empty": "No sessions to check yet", "attention": "Needs attention"}
    title = verdict[result["verdict"]]
    if view:
        return view.doctor(title, _fields(result), result["issues"])
    print(f"Nellie · {title}")
    for label, value in _fields(result):
        print(f"{label} · {value}")
    for issue in result["issues"]:
        print(f"- {issue}")


def run(args, view=None):
    if args not in ([], ["--plain"], ["--json"]):
        print("usage: nellie doctor [--plain | --json]")
        return 0 if args in (["--help"], ["-h"]) else 2
    result = diagnose()
    if args == ["--json"]:
        print(json.dumps(result, indent=2))
    else:
        _print(result, view)
    return int(result["verdict"] == "attention")
