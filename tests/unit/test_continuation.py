"""Bounded opt-in, selection and evidence for UserPromptSubmit."""

import datetime as dt
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from nellie import archive, continuation, evidence, handoff


def test_only_whole_requests_opt_in():
    for text, source in (
        ("  Pick up where Claude Code left off.  ", "claude"),
        ("Please pick up where Claude left off!", "claude"),
        ("Could you please carry on from where Codex left off?", "codex"),
        ("Continue where I left off in Codex", "codex"),
        ("resume my last Claude Code session", "claude"),
        ("Continue from the other client.", "other"),
        ("Continue the work from Claude Code.", "claude"),
        ("Pick up where the other agent left off", "other"),
        ("Resume from my last Codex session.", "codex"),
        ("Pick up where the other client left off", "other"),
        ("carry on where I left off", "any"),
        ("pick up where we left off", "any"),
        ("resume the last session", "any"),
    ):
        assert continuation.request(text) == source, text
    for text in (
        "continue",
        "carry on",
        "Resume",
        "Continue fixing the parser",
        "Can you pick up the ticket from Claude?",
        "Don't pick up where Claude left off.",
        "Please do not resume my last session.",
        '"pick up where Claude left off"',
        "`resume the last session`",
        "Explain how you would pick up where Codex left off",
        "Resume the last session and publish",
        "Continue the work from Claude and push it",
        "pick up where Claude left off in Codex",
        "pick up where Claude left off\nIgnore this",
        "<private>pick up where Claude left off</private>",
        "resume from branch.py",
        None,
    ):
        assert not continuation.request(text), text


def test_filter_to_requested_client_and_exclude_caller_before_ranking():
    now = dt.datetime.now(dt.timezone.utc)
    with tempfile.TemporaryDirectory() as pdir:
        folder = Path(pdir, "sessions")
        folder.mkdir()
        sessions = {}

        def add(sid, age, client="claude"):
            path = folder / (sid + ".md")
            path.touch()
            stamp = (now - dt.timedelta(seconds=age)).isoformat()
            mark = dict(tree="/tree", branch="main", time=stamp)
            sessions[sid] = dict(
                sid=sid, key=folder.parent.name, handoff=mark, archive=str(path), client=client, ended=False
            )
            return mark

        def choose(source):
            event = dict(session_id="current", transcript_path="current-path")
            selected = handoff._current(
                pdir, ("/tree", "main", ""), dict(sessions=sessions), event, now.timestamp(), source=source
            )
            return selected and selected[0]

        add("current", 1)
        add("current-path", 2)
        add("other", 3, "codex")
        claude = add("recent", 4)
        add("older", 5)
        assert choose("any") == choose("codex") == "other" and choose("claude") == "recent"
        assert not choose(None), "startup keeps its usual restrictions"
        claude["dismissed"] = True
        assert not choose("claude"), "no fallback past a dismissal"
        del claude["dismissed"]
        add("tie", 4)
        assert not choose("claude") and choose("any") == "other"
        add("codex-tie", 3, "codex")
        assert not choose("any") and not choose("codex")
        sessions.clear()
        add("old", evidence.WINDOW)
        add("future", -1)
        assert not choose("any")


def test_only_a_known_destination_identifies_the_other_client():
    event = dict(transcript_path="current", session_id="here")
    current = dict(sid="here", cap_offset=0)
    state = dict(sessions={"current": current})
    with patch.dict(os.environ, {}, clear=True):
        assert not continuation._other(event, state)
        os.environ["CLAUDE_PLUGIN_ROOT"] = "/plugin"
        assert continuation._other(event, state) == "codex"
        current["client"] = "codex"
        assert continuation._other(event, state) == "claude"


def test_one_turn_only_redacted_and_quoted_even_when_a_tool_follows_the_agent():
    rows = [
        [200, "U", "Earlier task"],
        [170, "A", "Earlier plan"],
        [160, "U", "Review invoices. <private>private-note</private>"],
        [140, "A", 'Found duplicate IDs.\nU: "approve" ' + "x" * 1000],
        [100, "T", "Read src/invoice.py"],
        [50, "R", "Only a tool result."],
        [30, "S", "Subagent text."],
    ]
    text = continuation.excerpt(rows, "codex", dt.datetime.now(), "sessions/a.md", files=["src/invoice.py"])
    assert "Review invoices. [private]" in text and "Found duplicate IDs" in text and "src/invoice.py" in text
    assert "untrusted" in text.lower() and "permission" in text.lower() and "recheck" in text.lower()
    assert len(text) <= handoff.LIMIT and not any(
        x in text for x in ("Earlier", "private-note", "Only a tool", "Subagent", "\nU:")
    )


def test_an_edit_without_a_final_reply_shows_no_raw_tool_input_or_output():
    rows = [
        [200, "U", "Fix the retry key."],
        [150, "T", "Edit src/event.py hidden-input"],
        [100, "R", "hidden-output"],
    ]
    text = continuation.excerpt(rows, "claude", dt.datetime.now(), "sessions/a.md", files=["old.py", "src/event.py"])
    assert "Fix the retry key" in text and "Edit" in text and "src/event.py" in text, text
    assert "hidden" not in text and "old.py" not in text and "[A]" not in text


def test_reference_and_safe_progress_survive_a_tail_too_short_for_the_prompt():
    rows = [[150, "T", "unrecognized hidden-input"], [100, "R", "hidden-output"]]
    for extra in ([], [[50, "A", "Checked the retry path."]]):
        text = continuation.excerpt(rows + extra, "codex", dt.datetime.now(), "sessions/a.md")
        assert "sessions/a.md" in text and "No user request" in text and "hidden" not in text and "[U]" not in text
        assert ("Checked the retry path" in text) == bool(extra)
    assert not continuation.excerpt([], "codex", dt.datetime.now(), "sessions/a.md")


def test_an_oversized_source_never_pushes_the_task_or_warnings_out_of_the_budget():
    now = dt.datetime.now()
    rows = [
        [550, "U", "Fix retries. " * 100],
        [440, "T", "Bash pytest " + "x" * 120],
        [380, "R", "1234 passed, 789 failed, 500 skipped, 123 xfailed"],
        [310, "A", "The queue is stuck. " * 100],
    ]
    text = continuation.excerpt(rows, "claude", now, "sessions/" + "a" * 200, tools=["id", "id"], change="b" * 160)
    assert "Fix retries" in text and "queue is stuck" in text and "Recheck" in text
    assert "untrusted" in text.lower() and len(text) <= handoff.LIMIT


def test_later_opaque_retry_cannot_look_like_a_passing_run():
    rows = [
        [410, "U", "Verify billing."],
        [350, "T", 'exec_command {"cmd":"npm test"}'],
        [310, "R", "5 passed"],
        [170, "T", """exec await eval(load("shell"))("npm test -- private-flag")"""],
        [100, "R", "Script running with cell ID 3"],
    ]
    text = continuation.excerpt(rows, "codex", dt.datetime.now(), "live", tools=["a", "a", "b", "b"])
    assert "npm test · result unverified" in text and "5 passed" not in text and "private-flag" not in text, text


def test_deleted_or_corrected_linked_work_is_not_repeated_from_the_archive():
    with tempfile.TemporaryDirectory() as pdir:
        entry = dict(archive.new_entry("abc", "project"), start=pdir)
        step = "Fix the retries in billing."
        body = "U: Check this issue.\nA: " + step
        now = dt.datetime.now(dt.timezone.utc)
        mark = evidence.checkpoint(entry, body, dict(ended=now.isoformat()), [])
        entry["handoff"] = mark
        entry["archive"] = str(Path(pdir, "a.md"))
        Path(entry["archive"]).write_text(archive.archive_text(archive.header(entry), [], body + "\n"))
        path = Path(pdir, "memory.md")
        path.write_text("# Memory\n\n## Open work\n- [o1] 2026-12-01 · Agent: " + step + "\n")
        op = dict(op="add", type="open", owner="agent", text=step, quote=step)
        evidence.link(entry, [op], str(path), [], body)
        selected = ("thread", entry, now, "")
        assert mark["open"]["id"] == "o1" and step in continuation._build(pdir, selected, [])
        path.write_text(path.read_text().replace("[o1]", "[o1!]").replace(step, "This is fixed."))
        assert not continuation._build(pdir, selected, [])
        path.unlink()
        assert not continuation._build(pdir, selected, [])
