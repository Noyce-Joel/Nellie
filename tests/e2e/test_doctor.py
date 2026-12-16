"""nellie doctor inspects only the existing local store. Neither output format includes private content."""

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from harness import PLUGIN, fresh_home, terminal

from nellie import archive, config, evidence


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value) if not isinstance(value, str) else value)


def snapshot(home):
    return {
        p: (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).digest() if p.is_file() else None)
        for p in home.rglob("*")
    }


def run(home, *args, code=0):
    before = snapshot(home)
    p = subprocess.run(
        [sys.executable, "-I", "-B", os.path.join(PLUGIN, "nellie"), "doctor", *args],
        env={"HOME": str(home), "PATH": "", "NELLIE_INCLUDE_PATHS": str(home.parent)},
        cwd=home,
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert snapshot(home) == before
    assert p.returncode == code and not p.stderr, p
    assert "PRIVATE" not in p.stdout and str(home.parent) not in p.stdout, p.stdout
    return p.stdout


def report(home, code=0):
    result = json.loads(run(home, "--json", code=code))
    assert result["verdict"] in (("ok", "empty") if not code else ("attention",)), result
    return result


def store(name, ended=False):
    home, root = map(Path, fresh_home("doctor-" + name))
    m = home / ".nellie"
    p = m / "projects" / "PRIVATE-key"
    t = home / "PRIVATE-transcript.jsonl"
    write(t, "PRIVATE-host-text")
    e = archive.new_entry("PRIVATE-sid", p.name)
    text = "U: PRIVATE-content\n"
    path = p / "sessions" / "2026-11-01-PRIVATE.md"
    e.update(archive=str(path), root=str(root), start=str(root), ended=ended, conv_len=len(text))
    write(path, archive.archive_text(archive.header(e), [], text))
    state = {"version": config.VERSION, "sessions": {str(t): e}}
    write(m / "state.v2.json", state)
    return home, m, p, state, e


def test_first_use_never_creates_the_store_or_claims_hook_trust():
    home = Path(fresh_home("doctor-empty")[0])
    write(home / ".claude/settings.json", {"enabledPlugins": {"nellie@nellie": True}})
    result = report(home)
    assert result["verdict"] == "empty" and result["state"] == "missing"
    assert result["hooks"] == {"claude": "unknown", "codex": "unknown"}
    assert "session" in run(home).lower()
    assert "--json" in run(home, "--help")
    assert "usage" in run(home, "--PRIVATE", code=2)
    write(home / ".nellie/state.v2.json", {"version": config.VERSION, "sessions": {}})
    assert report(home)["verdict"] == "empty"


def test_terminal_doctor_wraps_and_preserves_plain_json_and_exit_status():
    home, m, _, _, e = store("terminal")
    env = dict(HOME=str(home), NELLIE_INCLUDE_PATHS=str(home.parent), PATH="/usr/bin:/bin", TERM="xterm")
    root = e["root"]
    before = snapshot(home)
    assert "\033[" in terminal("doctor", env, root)
    assert terminal("doctor --plain", env, root) == run(home)
    assert json.loads(terminal("doctor --json", env, root)) == report(home)
    env["NO_COLOR"] = "1"
    for width in (24, 44, 80):
        output = terminal("doctor", env, root, width)
        assert "Doctor" in output and "Archives" in output and "Past hooks" in output, output
        assert "PRIVATE" not in output and "\033" not in output and max(map(len, output.splitlines())) <= width
    assert snapshot(home) == before
    write(m / "state.v2.json", "PRIVATE invalid JSON")
    issue = terminal("doctor", env, root, 40, code=1)
    assert "Needs attention" in issue and "state.v2.json" in issue and "PRIVATE" not in issue, issue
    assert max(map(len, issue.splitlines())) <= 40, issue


def test_active_capture_is_normal_and_last_error_is_history():
    home, m, p, state, e = store("active")
    write(m / "status.json", {"last_error": "PRIVATE-error", "last_error_at": "2025-02-01", "backlog": 30})
    write(p / "inject.json", {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "PRIVATE"}})
    write(p / "recall.json", {"terms": {}, "facts": []})
    write(p / "recall.tsv", "")
    result = report(home)
    assert result["verdict"] == "ok" and result["archives"]["checked"] == 1
    assert result["ended"] == 0
    assert result["summaries"]["pending_chars"] == e["conv_len"]
    assert result["summaries"]["due"] == result["summaries"]["overdue"] == 0
    assert result["hooks"]["claude"] == "unknown"  # adoption can create the same state
    assert result["handoff"]["enabled"] and result["handoff"]["checkpoints"] == 0
    assert "pending" in run(home).lower()
    e.update(ended=True)
    write(m / "state.v2.json", state)
    closed = report(home)
    assert closed["ended"] == 1
    assert closed["summaries"]["due"] == 1 and closed["summaries"]["overdue"] == 0
    assert closed["hooks"]["claude"] == "observed"
    for path in [*state["sessions"], e["archive"]]:
        os.utime(path, (time.time() - 2 * 86400,) * 2)
    assert report(home, 1)["summaries"]["overdue"] == 1
    write(m / "options.json", {"model": "none", "handoff": "off"})
    result = report(home)
    assert not result["summaries"]["enabled"] and not result["summaries"]["overdue"]
    assert not result["handoff"]["enabled"]


def test_current_pause_failures_skips_and_cap_are_visible_without_their_text():
    home, m, _, state, e = store("paused", ended=True)
    state["pause_until"] = time.time() + 3600
    e.update(fails=1, last_error="PRIVATE-current", skipped=[[0, 1, "PRIVATE-skip"]])
    write(m / "state.v2.json", state)
    write(m / "options.json", {"daily_call_cap": 1})
    write(m / "ledger.tsv", time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + "\tPRIVATE\n")
    result = report(home, 1)["summaries"]
    assert result["paused"] and result["capped"]
    assert result["failed"] == result["skipped"] == result["calls_today"] == 1
    output = run(home, code=1).lower()
    assert "paused" in output and "retry" in output and "skipped" in output
    e.update(distilled=e["conv_len"], skipped=[], fails=0)
    state["pause_until"] = 1
    write(m / "state.v2.json", state)
    write(m / "options.json", {})
    assert not report(home)["summaries"]["failed"]


def test_damaged_or_incompatible_state_never_looks_empty():
    home, m, _, _, _ = store("state")
    path = m / "state.v2.json"
    path.unlink()
    assert report(home, 1)["state"] == "missing"
    for bad in ("{", [], {"version": config.VERSION}, {"version": config.VERSION, "sessions": {"PRIVATE": []}}):
        write(path, bad)
        assert report(home, 1)["state"] == "invalid"
    write(path, {"version": config.VERSION + 1, "sessions": {}})
    assert report(home, 1)["state"] == "unsupported"
    assert "update" in run(home, code=1).lower()
    path.unlink()
    path.mkdir()
    assert report(home, 1)["state"] == "unreadable"


def test_missing_foreign_and_shared_archives():
    home, m, _, state, e = store("archives")
    path = Path(e["archive"])
    path.unlink()
    assert report(home, 1)["archives"]["missing"] == 1
    write(path, archive.archive_text(archive.header(dict(e, sid="PRIVATE-other")), [], "U: PRIVATE-content\n"))
    assert report(home, 1)["archives"]["invalid"] == 1
    write(path, archive.archive_text(archive.header(e), [], "U: PRIVATE-content\n"))
    state["sessions"][str(home / "PRIVATE-second")] = dict(e, sid="PRIVATE-other")
    write(m / "state.v2.json", state)
    assert report(home, 1)["archives"]["collisions"] == 1
    assert "archive" in run(home, code=1).lower()


def test_truncated_archive_and_symlink_stay_untouched():
    home, m, _, state, e = store("truncated")
    path = Path(e["archive"])
    write(path, archive.header(e) + "\n")
    assert report(home, 1)["archives"]["invalid"] == 1
    write(path, archive.archive_text(archive.header(e), [], "U: short\n"))
    assert report(home, 1)["archives"]["invalid"] == 1
    path.unlink()
    path.symlink_to(next(iter(state["sessions"])))
    assert report(home, 1)["archives"]["invalid"] == 1
    e.update(archive=None, conv_len=0)
    write(m / "state.v2.json", state)
    assert report(home)["archives"]["missing"] == 0


def test_legacy_headers_are_accepted_and_only_registered_archives_are_checked():
    home, m, p, state, e = store("legacy")
    sessions = p / "sessions"
    old = dict(e, sid="PRIVATE-legacy", client="codex", ended=True, distilled=e["conv_len"])
    old["archive"] = str(sessions / f"2026-11-01-{archive.sid8(old)}.md")
    write(
        Path(old["archive"]),
        archive.archive_text("# Session - · branch - · PRIVATE-legacy", [], "U: PRIVATE-content\n"),
    )
    write(sessions / "2025-01-01-PRIVATE-expired.md", "old archive, no state entry")
    state["sessions"][str(home / "PRIVATE-rolled-off")] = old
    write(m / "state.v2.json", state)
    result = report(home)
    assert result["sessions"] == result["archives"]["checked"] == 2
    assert result["hooks"] == {"claude": "unknown", "codex": "observed"}


def test_launches_no_client_or_raw_transcript_reader_and_finds_bad_bookkeeping():
    home, m, _, state, _ = store("offline")
    transcript = Path(next(iter(state["sessions"])))
    transcript.unlink()
    os.mkfifo(transcript)  # a reader would block, stat for idle time is fine
    marker = home / "PRIVATE-client-ran"
    trap = home / "PRIVATE-client"
    write(trap, f"#!/bin/sh\n: > '{marker}'\n")
    trap.chmod(0o700)
    state.update(claude_bin=str(trap), codex_bin=str(trap))
    write(m / "state.v2.json", state)
    report(home)
    assert not marker.exists()
    write(m / "status.json", ["PRIVATE"])
    assert "status.json" in run(home, code=1)
    write(m / "status.json", {})
    (m / "ledger.tsv").mkdir()
    assert "ledger.tsv" in run(home, code=1)
    write(home / ".claude/settings.json", {"enabledPlugins": {"nellie@nellie": False}})
    assert report(home, 1)["hooks"]["codex"] == "disabled"


def test_exclusions_apply_to_clones_and_to_session_subfolders():
    home, m, p, state, e = store("exclude")
    Path(e["archive"]).unlink()
    write(p / "inject.json", "{")
    other = home / "PRIVATE-clone"
    write(m / "paths.tsv", f"{other}\t{p.name}\n")
    write(m / "options.json", {"exclude_paths": str(other)})
    assert report(home)["sessions"] == 0
    e["start"] = os.path.join(e["root"], "PRIVATE-sub")
    write(m / "options.json", {"exclude_paths": e["start"]})
    write(m / "state.v2.json", state)
    assert report(home)["sessions"] == 0


def test_checkpoint_source_is_verified_and_expired_marks_do_not_warn():
    home, m, _, state, e = store("checkpoint")
    tail = b"U: PRIVATE-content\n"
    e["handoff"] = {
        "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "tree": e["root"],
        "branch": "PRIVATE",
        "head": "",
        "files": {},
        "hash": evidence.fingerprint(tail),
        "size": len(tail),
    }
    write(m / "state.v2.json", state)
    assert report(home)["handoff"]["checkpoints"] == 1
    e["handoff"]["hash"] = "PRIVATE-broken"
    write(m / "state.v2.json", state)
    assert report(home, 1)["handoff"]["invalid"] == 1
    e["handoff"]["time"] = "2000-01-01T12:00:00Z"
    write(m / "state.v2.json", state)
    assert report(home)["handoff"]["checkpoints"] == 0


def test_malformed_and_stale_caches_are_diagnosed_without_refresh():
    home, _, p, _, _ = store("caches")
    write(p / "inject.json", {"hookSpecificOutput": {"additionalContext": ["PRIVATE"]}})
    write(p / "recall.json", {"terms": {"PRIVATE": [3]}, "facts": []})
    write(p / "recall.tsv", "PRIVATE\n")
    assert report(home, 1)["caches"]["invalid"] == 3
    write(p / "inject.json", {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "PRIVATE"}})
    write(p / "recall.json", {"terms": {}, "facts": []})
    write(p / "recall.tsv", "")
    for path in ("inject.json", "recall.json", "recall.tsv"):
        os.utime(p / path, (1, 1))
    write(p / "topics/PRIVATE.md", "PRIVATE")
    assert report(home, 1)["caches"]["stale"] == 3
    write(p / ".needs-render", "")
    assert report(home, 1)["caches"]["refresh_pending"] == 1


def test_one_missing_reminder_index_is_different_from_no_cache_yet():
    home, _, p, _, _ = store("partial-cache")
    assert report(home)["caches"]["missing"] == 0
    write(p / "recall.tsv", "")
    assert report(home, 1)["caches"]["missing"] == 1


def test_retention_can_leave_a_finished_session_registered_without_its_file():
    home, m, _, state, e = store("retained", ended=True)
    old = time.time() - 3 * 86400
    os.utime(next(iter(state["sessions"])), (old, old))
    write(m / "options.json", {"archive_days": 1})
    e["distilled"] = e["conv_len"]
    write(m / "state.v2.json", state)
    Path(e["archive"]).unlink()
    assert report(home)["archives"]["missing"] == 1
    assert "retention" in run(home).lower()
    e["distilled"] = 0  # unlike ordinary retention, these turns were never summarised
    write(m / "state.v2.json", state)
    assert report(home, 1)["archives"]["missing"] == 1


def test_saved_facts_need_caches_even_after_the_last_session_rolls_off():
    home, m, p, state, e = store("facts")
    write(m / "paths.tsv", f"{e['root']}\t{p.name}\n")
    write(p / "memory.md", "## Open work\n- [o1] 2026-11-01 · Agent: PRIVATE\n")
    write(p / "recall.tsv", "")
    write(p / "recall.json", {"terms": {}, "facts": []})
    assert report(home, 1)["caches"]["missing"] == 1
    for path in [*state["sessions"], e["archive"], p / "recall.tsv", p / "recall.json"]:
        Path(path).unlink()
    state["sessions"].clear()
    write(m / "state.v2.json", state)
    assert report(home, 1)["caches"]["missing"] == 3
    write(m / "options.json", {"exclude_paths": e["root"]})
    assert report(home)["caches"]["missing"] == 0


def test_capture_failures_with_zero_saved_characters_are_visible():
    home, m, p, state, e = store("failed-capture")
    Path(e["archive"]).unlink()
    (p / "sessions").rmdir()
    write(p / "sessions", "PRIVATE-blocking-file")
    e.update(archive=None, conv_len=0)
    write(m / "state.v2.json", state)
    assert "capture" in run(home, code=1).lower()
    (p / "sessions").unlink()
    write(p / "inject.json", {"systemMessage": "nellie: turns aren't saved (OSError: PRIVATE). Run nellie status."})
    assert "capture" in run(home, code=1).lower()


def test_legacy_root_entry_is_skipped_only_for_the_filesystem_root():
    home, m, _, state, e = store("root")
    state["sessions"]["/PRIVATE-transcript"] = dict(e, key="", root="/", start="/")
    write(m / "state.v2.json", state)
    assert report(home)["sessions"] == 1
    state["sessions"]["/PRIVATE-transcript"]["root"] = "/PRIVATE-other"
    write(m / "state.v2.json", state)
    assert report(home, 1)["state"] == "invalid"


def test_session_start_checkout_proves_a_hook_ran_before_any_turn():
    home, m, _, state, e = store("registered")
    e.update(archive=None, conv_len=0, registered_checkout=[e["root"], "PRIVATE-branch"])
    write(m / "state.v2.json", state)
    assert report(home)["hooks"]["claude"] == "observed"


def test_older_than_the_plugin_alone_refreshes_automatically():
    home, _, p, _, _ = store("new-plugin")
    write(p / "inject.json", {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "PRIVATE"}})
    write(p / "recall.json", {"terms": {}, "facts": []})
    write(p / "recall.tsv", "")
    for path in ("inject.json", "recall.json", "recall.tsv"):
        os.utime(p / path, (1, 1))
    assert report(home)["caches"]["refresh_on_start"] == 3
    assert "next session" in run(home).lower()


def test_unsafe_configuration_files_are_not_read():
    home, m, _, _, _ = store("config")
    for path in [home / ".claude/settings.json", m / "options.json", m / "paths.tsv"]:
        path.parent.mkdir(exist_ok=True)
        os.mkfifo(path)
        assert "settings" in run(home, code=1).lower()
        path.unlink()
