"""The command views on a terminal, and their original output when redirected."""

import json
import os
import re
import time
import unicodedata
from pathlib import Path

from harness import env, fresh_home, nellie, terminal, transcript


def test_terminal_without_a_reported_size_uses_a_readable_default():
    home, repo = fresh_home("tty-size")
    text = terminal("status", dict(env(home=home), NO_COLOR="1"), repo, width=0)
    assert "Calls today" in text and "None recorded" in text and max(map(len, text.splitlines())) <= 80, text


def test_status_separates_current_failures_from_history_and_keeps_json():
    home, repo = fresh_home("tty-status")
    e = dict(env(home=home), TERM="xterm-256color")
    store = Path(home, ".nellie")
    store.mkdir()
    (store / "status.json").write_text(
        json.dumps(dict(last_success_at="2026-12-15T11:12:13.456", last_success=home + "/log.jsonl", backlog=2))
    )
    entry = dict(conv_len=2401, distilled=1, last_error="try again", skipped=[[0, 1, "old failure"]])
    (store / "state.v2.json").write_text(json.dumps(dict(sessions={"test": entry}, pause_until=time.time() + 600)))
    color = terminal("status", e, repo)
    plain = terminal("", dict(e, NO_COLOR="1"), repo)
    assert "\033[" in color and "\033" not in plain and re.sub(r"\033\[[0-9;]+m", "", color) == plain, color
    assert "Calls today" in plain and "0 / 80" in plain and "2,400" in plain and "Paused until" in plain, plain
    assert "~/log.jsonl" in plain and "2026-12-15 11:12:13 UTC" in plain and "Backlog" in plain, plain
    assert plain.index("Failing") < plain.index("try again") < plain.index("Skipped") < plain.index("old failure")
    raw = nellie("status", e=e, cwd=repo)
    assert json.loads(raw)["pending_chars"] == 2400
    assert raw == terminal("status --json", e, repo) == terminal("status --plain", e, repo)


def test_project_folders_clones_and_keys_fit_even_in_a_narrow_terminal():
    home, repo = fresh_home("tty-projects")
    e = dict(env(home=home), TERM="dumb")
    assert "No projects" in terminal("projects", e, repo)
    store = Path(home, ".nellie")
    key = "Users-lee-work-" + "長" * 20
    folder = store / "projects" / key / "sessions"
    folder.mkdir(parents=True)
    (folder / "one.md").touch()
    (store / "projects" / "old").mkdir()
    clone = Path(home, "other copy")
    clone.mkdir()
    (store / "paths.tsv").write_text(f"{os.path.realpath(repo)}\t{key}\n{clone}\t{key}\n{home}/gone\told\n")
    for width in (36, 80, 120):
        text = terminal("projects", e, repo, width)
        assert "\033" not in text and "Projects" in text and "live" in text and "orphan" in text, text
        if width == 36:
            assert "1 session" in text and "0 sessions" in text, text
        else:
            assert "Sessions" in text and re.search(r"\s+1\s+live\n", text), text
        assert "~/other copy" in text and "~/gone" in text and "›" in text, text
        joined = "".join(text.split())
        assert key in joined and os.path.basename(repo) in joined, text
        for line in text.splitlines():
            assert sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in line) <= width, line
    assert terminal("projects --plain", e, repo) == nellie("projects", e=e, cwd=repo)


def test_project_table_does_not_repeat_the_folder_in_a_generated_key():
    home, repo = fresh_home("tty-key")
    e = dict(env(home=home), NO_COLOR="1")
    store = Path(home, ".nellie")
    folder = Path(home, "checkout")
    folder.mkdir()
    key = str(folder).lstrip("/").replace("/", "-")
    (store / "projects" / key).mkdir(parents=True)
    (store / "paths.tsv").write_text(f"{folder}\t{key}\n")
    text = terminal("projects", e, repo)
    assert "Sessions" in text and "~/checkout" in text and "projects --plain" in text, text
    assert key not in "".join(text.split()), text
    assert key in nellie("projects", e=e, cwd=repo)


def test_show_keeps_facts_readable_and_plain_preserves_the_session_text():
    home, repo = fresh_home("tty-show")
    e = dict(env(home=home), NO_COLOR="1")
    folder = Path(home, ".nellie", "projects", "api")
    folder.mkdir(parents=True)
    (folder.parent.parent / "paths.tsv").write_text(f"{os.path.realpath(repo)}\tapi\n")
    digest = (
        "Nellie's memory of this repo: ~/.nellie/projects/api/ (memory.md, topics/, sessions/: full conversations). "
        "Before your first edit, search the archive.\n\nProject\n- Use an event ID for all retries. (4d)\n"
        "- Check for \033[2Jcontrol characters.\n\nRecent sessions\n- 2026-11-01 main [ab12]: Fixed the bug."
    )
    (folder / "inject.json").write_text(json.dumps(dict(hookSpecificOutput=dict(additionalContext=digest))))
    text = terminal("show", e, repo, 42)
    assert "Nellie" in text and "Digest" in text and "Project" in text and "Recent sessions" in text, text
    assert "~/.nellie/projects/api/" in text and "show --plain" in text and "Before your first edit" not in text, text
    assert "Use an event ID" in text and "4d" in text and "Fixed the bug." in text and "[ab12]" in text, text
    assert "\033" not in text and max(map(len, text.splitlines())) <= 42, text
    narrow = terminal("show", e, repo, 24)
    assert "• Check for" in narrow and "4d     Use" in narrow, narrow
    assert terminal("show --plain", e, repo) == nellie("show", e=e, cwd=repo) == digest + "\n"


def test_help_and_maintenance_have_the_same_layout_and_useful_empty_states():
    home, repo = fresh_home("tty-help")
    e = dict(env(home=home), NO_COLOR="1")
    for cmd, expected in (
        ("--help", "--plain"),
        ("adopt", "0 sessions"),
        ("retry", "cleared"),
        ("show", "no memory"),
        ("why", "No current handoff"),
    ):
        text = terminal(cmd, e, repo, 44)
        assert "Nellie" in text and expected in text and max(map(len, text.splitlines())) <= 44, text


def test_adopt_labels_each_result_and_shortens_home_paths():
    home, repo = fresh_home("tty-adopt")
    e = dict(env(home=home), NO_COLOR="1")
    folder = Path(home, ".claude", "projects", "api")
    folder.mkdir(parents=True)
    transcript(str(folder / "first.jsonl"), "first", "one session", repo=repo)
    (folder / "empty.jsonl").touch()
    text = terminal("adopt --hours 1", e, repo)
    assert "Adopted" in text and "~/.claude/projects/api/first.jsonl" in text, text
    assert "Skipped" in text and "no folder in its first records" in text and "1 session adopted" in text, text
