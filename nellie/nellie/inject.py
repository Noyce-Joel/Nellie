"""inject.json: the digest hook.sh prints at session start, plus warnings while updates fail."""

import contextlib
import json
import os
import time

from nellie import config, digest, disk, github, memory, projects, recall, schedule, transcripts

LIVE_S = 2 * 3600  # live: active in the last 2 h


def render_marker(pdir):
    """A captured turn whose live line may still be missing. Set and cleared under the same state lock."""
    return os.path.join(pdir, ".needs-render")


def warn(pdir, root, status, state, note=None):
    """Rewrite inject.json: the digest with this repo's live sessions, plus a warning you see while calls are
    paused or capped, this repo's turns aren't saved (`note`), its updates are failing or its text was skipped. A
    memory.md that can't be read keeps its last digest, with a warning. A session that just ended is live while its
    text waits: after /clear, the next session starts before that text is distilled."""
    if projects.blocked(os.path.basename(pdir), root, state=state):
        return
    mp, path, now = os.path.join(pdir, "memory.md"), os.path.join(pdir, "inject.json"), time.time()
    mine = {p: e for p, e in state["sessions"].items() if e.get("key") == os.path.basename(pdir)}
    live = sorted(
        (
            e
            for p, e in mine.items()
            if e["conv_len"] > e["distilled"]
            and now - schedule.last_seen(p, e) < LIVE_S
            and not transcripts.under(e.get("start") or projects.root_of(e), projects.excluded())
        ),
        key=lambda e: e.get("last_activity") or "",
        reverse=True,
    )
    notes, errors = [note] if note else [], [e["last_error"] for e in mine.values() if e.get("last_error")]
    try:
        um = memory.parse(disk.read(config.USER))
        rules = [
            (p, memory.parse(disk.read(p))) for p in (config.RULES, os.path.join(pdir, disk.RULES_MD))
        ]  # global, then here
        md = disk.read(mp)
        mem = memory.parse(md, root) if md else memory.empty(root)
        mem["sessions"] = digest.archive_sessions(pdir)  # the session log is sessions/: each archive's Status line
        roots = [root] + [
            x
            for p, e in mine.items()
            if now - schedule.last_seen(p, e) < LIVE_S  # not `live`: a distill drops it
            for x in (e.get("start"), e.get("last_cwd"))
            if x
        ]
        out = digest.render(
            mem,
            mp,
            config.budget(),
            live,
            roots=roots,
            user=(config.USER, um),
            status=github.pr_status(root, mine),
            rules=rules,
        )
    except (OSError, ValueError) as ex:
        mem, out = None, disk.load(path, {})
        notes.append(
            f"{getattr(ex, 'filename', None) or mp} can't be read ({type(ex).__name__}); fix it, then run nellie retry"
        )
    if mem is not None:  # what the edit and prompt hooks match: memory.md and topic pages, never trash or forgotten
        with contextlib.suppress(OSError, ValueError):
            pages = [m for k, m in memory.pages(pdir).items() if k not in recall.NEVER]
            recall.build(pdir, root, mem["facts"] + [f for m in pages for f in m["facts"]])
        with contextlib.suppress(OSError):  # the Bash hook's gates: your rules with `ask:` or `deny:`, global and here
            recall.gates(os.path.join(pdir, "gates.tsv"), rules)
    out.pop("systemMessage", None)
    waiting = any(e["conv_len"] > e["distilled"] for e in mine.values())  # pause and cap notes only where text waits
    if state.get("pause_until", 0) > now and config.opt("model", "haiku") != "none" and waiting:  # a weekly limit: days
        notes.append(
            f"model calls paused until {time.strftime('%Y-%m-%d %H:%M', time.localtime(state['pause_until']))}"
            f" ({str(status.get('last_error'))[:100]}); turns are still saved"
        )
    elif errors and not notes:
        notes.append(f"memory updates are failing ({errors[0][:160]})")
    if status.get("note") and waiting:  # the daily cap
        notes.append(status["note"])
    skipped = sum(len(e["skipped"]) for e in mine.values() if isinstance(e.get("skipped"), list))
    if skipped:
        notes.append(
            f"{skipped} piece(s) of this repo's sessions were skipped after repeated errors; their text is "
            "still in sessions/"
        )
    msgs = ["nellie: " + "; ".join(notes) + ". Run nellie status."] if notes else []
    if msgs:
        out["systemMessage"] = " ".join(msgs)
    if (
        msgs
        or live
        or (mem and (mem["facts"] or mem["sessions"] or digest.about_lines(um) or digest.rules_block(rules, 9000)))
    ):
        disk.atomic_write(path, json.dumps(out, ensure_ascii=False))
    elif mem is not None:  # nothing to say: a warning from before goes too
        with contextlib.suppress(FileNotFoundError):
            os.remove(path)
    # A read error publishes a warning, which the next start must also see.
    with contextlib.suppress(FileNotFoundError):
        os.remove(render_marker(pdir))


def warn_global():
    """Rewrite inject.global.json: the rules and profile every folder gets. hook.sh prints it where there is no
    project digest: a temp or app-data folder (ignored()), or a new folder before its first digest."""
    with contextlib.suppress(OSError, ValueError):
        rules = memory.parse(disk.read(config.RULES))
        recall.gates(os.path.join(config.M, "gates.tsv"), [(config.RULES, rules)])
        out = digest.render_global(
            (config.RULES, rules),
            (config.USER, memory.parse(disk.read(config.USER))),
            config.budget(),
        )
        if out:
            disk.atomic_write(config.GLOBAL, json.dumps(out, ensure_ascii=False))
        else:
            with contextlib.suppress(FileNotFoundError):
                os.remove(config.GLOBAL)
