"""Read-only checks on the local store. Print counts and fixed advice, never stored strings or exception text."""

import json
import math
import os
import stat
import time
from functools import lru_cache
from pathlib import Path

from nellie import archive, config, digest, disk, evidence, pacing, projects, recall, schedule, transcripts


def _session(e):
    """Validate the fields we depend on before doing arithmetic or constructing paths from state."""
    key = e["key"]
    return (
        isinstance(key, str)
        and key not in ("", ".", "..")
        and "/" not in key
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

    for path, e in state["sessions"].items():
        if blocked(e["key"]) or ignored(projects.root_of(e), e.get("start")):
            continue
        if excluded and any(
            transcripts.under(os.path.realpath(p), excluded) for p in (e.get("start"), e.get("last_cwd")) if p
        ):
            continue
        yield path, e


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
    counts = dict(checked=0, missing=0, invalid=0, collisions=0)
    handoff = dict(enabled=config.opt("handoff", "on") != "off", checkpoints=0, invalid=0)
    seen = set()

    @lru_cache(None)
    def safe_directory(key):
        base = Path(config.M, "projects", key, "sessions")
        if not (base.is_symlink() or base.parent.is_symlink() or base.parent.parent.is_symlink()):
            return base
        return None

    for e in sessions.values():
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
        except (OSError, ValueError):
            counts["invalid"] += 1
    if counts["missing"]:
        issues.append("Registered archives are missing. Check retention or a backup if you still need them.")
    if counts["invalid"] or counts["collisions"]:
        issues.append("Check archive locations, headers and ownership against a backup before running more jobs.")
    if handoff["invalid"]:
        issues.append("Handoff evidence is missing or changed. A fresh turn can create a new checkpoint.")
    return counts, handoff


def _valid_cache(path):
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
    if "hookSpecificOutput" not in obj:
        return isinstance(obj.get("systemMessage"), str)  # startup can have just a warning
    out = obj["hookSpecificOutput"]
    return out["hookEventName"] == "SessionStart" and isinstance(out["additionalContext"], str)


def _caches(sessions, issues):
    counts = dict(checked=0, stale=0, invalid=0, missing=0, refresh_pending=0)

    def check(path, newest):
        if not os.path.lexists(path):
            return  # a project may have nothing to inject yet
        counts["checked"] += 1
        try:
            if path.is_symlink() or not path.is_file() or not _valid_cache(path):
                counts["invalid"] += 1
            elif path.stat().st_mtime_ns < newest:
                counts["stale"] += 1
        except (OSError, ValueError, TypeError, AttributeError, KeyError, RecursionError):
            counts["invalid"] += 1

    def newest(*paths):
        return max((disk.stat(p) or (0, 0))[0] for p in paths)

    shared = newest(config.RULES, config.USER, digest.__file__, recall.__file__)
    check(Path(config.GLOBAL), shared)
    for key in {e["key"] for e in sessions.values()}:
        p = Path(config.M, "projects", key)
        if p.is_symlink() or p.parent.is_symlink():
            counts["invalid"] += 1
            continue
        counts["refresh_pending"] += (p / ".needs-render").exists()
        # The two reminder indexes are built together, even if empty. No digest is required for an empty project.
        if (p / "recall.json").exists() != (p / "recall.tsv").exists():
            counts["missing"] += 1
        notes = newest(p / "memory.md", p / "topics", *(p / "topics").glob("*.md"), recall.__file__)
        check(p / "inject.json", max(shared, notes, newest(p / "rules.md")))
        check(p / "recall.json", notes)
        check(p / "recall.tsv", notes)
    if counts["invalid"] or counts["stale"] or counts["missing"]:
        issues.append("Startup or reminder files need rebuilding. Run nellie show --render in the affected repo.")
    return counts


def diagnose():
    now, issues = time.time(), []
    health, state = _load(issues)
    hooks = {"claude": "unknown", "codex": "unknown"}
    result = dict(state=health, hooks=hooks, issues=issues)
    if config.disabled():
        issues.append("Nellie is disabled in Claude settings. Enable it there to resume capture.")
        hooks.update(claude="disabled", codex="disabled")
    elif state:
        try:
            if os.path.lexists(config.STATUS) and (
                not os.path.isfile(config.STATUS) or not isinstance(disk.load(config.STATUS, None), dict)
            ):
                issues.append("Cannot read status.json as a record. Check access and file contents locally.")
            sessions = dict(_visible(state))
            for e in sessions.values():
                # adopt can register and capture text too. End, compaction and checkpoints are hook events.
                if e.get("ended") or e.get("compacted") or e.get("handoff"):
                    hooks[e.get("client") or "claude"] = "observed"
            archives, handoff = _archives(sessions, issues, now)
            result.update(
                sessions=len(sessions),
                ended=sum(e["ended"] for e in sessions.values()),
                summaries=_summaries(state, sessions, issues, now),
                archives=archives,
                handoff=handoff,
                caches=_caches(sessions, issues),
            )
        except (ValueError, TypeError, OverflowError, OSError):
            issues.append("Could not inspect the store. Check settings, file permissions and state.v2.json.")
    result["verdict"] = "attention" if issues else "ok" if result.get("sessions") else "empty"
    return result


def _print(result):
    def details(counts, *fields):
        return "".join(f", {counts[k]} {k.replace('_', ' ')}" for k in fields if counts[k])

    verdict = {"ok": "Local checks passed", "empty": "No sessions to check yet", "attention": "Needs attention"}
    print(f"Nellie · {verdict[result['verdict']]}")
    hooks = result["hooks"]
    print(f"Past hooks · Claude Code {hooks['claude']}, Codex {hooks['codex']}. Current trust is unknown.")
    if result["verdict"] == "empty":
        print("Start a session in an included repo, finish a turn and check again. In Codex, review /hooks.")
    elif "sessions" in result:
        s, a, h, c = (result[k] for k in ("summaries", "archives", "handoff", "caches"))
        print(
            f"Archives · {a['checked']} checked across {result['sessions']} sessions ({result['ended']} ended)"
            + details(a, "missing", "invalid", "collisions")
        )
        if s["enabled"]:
            calls = s["calls_today"] if s["calls_today"] is not None else "?"
            print(
                f"Summaries · {s['pending_chars']} characters pending, {s['due']} due"
                + details(s, "overdue", "failed", "skipped")
                + f" · {calls}/{s['daily_call_cap']} calls today"
                + (" (paused)" if s["paused"] else "")
            )
        else:
            print("Summaries · off (archive only)")
        print(
            f"Handoff · {'on' if h['enabled'] else 'off'}, {h['checkpoints']} recent checkpoints"
            + details(h, "invalid")
        )
        print(
            f"Startup and reminders · {c['checked']} files checked"
            + details(c, "stale", "missing", "invalid", "refresh_pending")
        )
    for issue in result["issues"]:
        print(f"- {issue}")


def run(args):
    if args not in ([], ["--json"]):
        print("usage: nellie doctor [--json]")
        return 0 if args in (["--help"], ["-h"]) else 2
    result = diagnose()
    if args:
        print(json.dumps(result, indent=2))
    else:
        _print(result)
    return int(result["verdict"] == "attention")
