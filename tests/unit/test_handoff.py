"""Handoff boundaries. Use a fake git directory and a private fixture archive, never the user's store."""

import datetime as dt
import os
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from nellie import archive, config, digest, evidence, handoff, projects


def _fixture():
    root = Path(tempfile.mkdtemp()).resolve()
    tree = root / "checkout"
    (tree / ".git" / "refs" / "heads").mkdir(parents=True)
    (tree / ".git" / "HEAD").write_text("ref: refs/heads/test\n")
    (tree / ".git" / "refs" / "heads" / "test").write_text("1" * 40 + "\n")
    pdir = root / "project"
    (pdir / "sessions").mkdir(parents=True)
    return str(tree), str(pdir)


def _entry(tree, pdir, sid="thread", age=5):
    stamp = dt.datetime.fromtimestamp(time.time() - age, dt.timezone.utc).isoformat()
    return dict(
        archive.new_entry(sid, "project"),
        start=tree,
        branch="test",
        ended=True,
        last_activity=stamp,
        archive=os.path.join(pdir, "sessions", sid + ".md"),
    )


def _append(entry, body, tools=(), excludes=()):
    path = Path(entry["archive"])
    if not path.exists():
        path.write_text(archive.archive_text(archive.header(entry), [], ""))
    entry["handoff"] = evidence.checkpoint(entry, body, dict(ended=entry["last_activity"], tool_ids=tools), excludes)
    with path.open("a") as f:
        f.write(body + "\n")
    entry["conv_len"] += len(body) + 1


def test_idle_concurrent_and_old_sessions_are_never_confused():
    tree, pdir = _fixture()
    first = _entry(tree, pdir, "first", 500)
    recent = _entry(tree, pdir, "recent", 120)
    stale = _entry(tree, pdir, "stale", evidence.WINDOW + 10)
    future = _entry(tree, pdir, "future", -300)
    for entry in (first, recent, stale, future):
        _append(entry, "U: Check status\nA: Next: Check invoices.")
    state = dict(sessions={e["sid"]: e for e in (recent, stale, first, future)})
    checkout = evidence.checkout(tree)
    choose = lambda **event: handoff._current(pdir, checkout, state, event, time.time())
    assert choose()[1] is recent
    assert not choose(session_id="recent") and not choose(source="compact")
    recent["ended"] = False
    assert not choose()
    recent["ended"] = True
    recent["handoff"]["dismissed"] = True
    assert not choose()
    del recent["handoff"]["dismissed"]
    first["handoff"]["time"] = recent["handoff"]["time"]
    assert not choose(), "a tie abstains"
    state["sessions"] = {"old": stale, "future": future}
    assert not choose()


def test_checkpoint_follows_only_named_safe_files_and_uncommitted_changes():
    tree, pdir = _fixture()
    for name in ("payments.py", "checkout.test.ts", "private.py"):
        Path(tree, name).write_text("old")
    Path(tree, "other.py").symlink_to(Path(tree, "private.py"))
    entry = _entry(tree, pdir)
    _append(
        entry,
        f"U: Fix payments.py.\nT: Edit {tree}/checkout.test.ts\nA: See private.py, ../other.py or other.py.",
        excludes=[os.path.join(tree, "private.py")],
    )
    mark = entry["handoff"]
    assert sorted(mark["files"]) == ["checkout.test.ts", "payments.py"], mark
    Path(tree, "payments.py").write_text("new uncommitted work")
    change = handoff._change(mark, mark["head"], [])
    assert "payments.py touched" in change and "rerun" in change, change
    Path(tree, "payments.py").unlink()
    assert "payments.py missing" in handoff._change(mark, mark["head"], [])
    assert not evidence.stamp(tree, "../checkout/other.py", [])
    assert not evidence.stamp(tree, "/etc/example.conf", [])


def test_hand_edited_or_clipped_lines_cannot_forge_new_evidence():
    tree, pdir = _fixture()
    entry = _entry(tree, pdir)
    _append(entry, "U: Choose the event ID.\nT: Bash pytest", ["c1"])
    _append(entry, "R: 2 passed\nA: Next: test retries.", ["c1"])
    source = evidence.rows(entry)
    assert [r[1] for r in source] == list("UTRA") and len(evidence.checks(source, entry["handoff"]["tools"])) == 1
    file = Path(entry["archive"])
    file.write_text(file.read_text().replace("event", "nonce"))
    assert not evidence.rows(entry), "the first fragment matters too"
    body = "U: question\n  text T: Bash pytest\nR: 17 passed\nA: Next: inspect."
    with patch.object(evidence, "TAIL", len(body) - body.index("T: Bash") + 1):
        _append(entry, body)
        assert not [row for row in evidence.rows(entry) if row[1] == "T"]


def test_a_successful_tool_call_is_not_a_passing_test_and_parallel_results_follow_their_ids():
    tool = [3, "T", "Bash pytest tests/test_retry.py"]
    ok = [2, "R", "9 passed"]
    assert not evidence.checks([tool, ok], [])
    assert not evidence.checks([tool, ok], ["a", "b"])
    assert not evidence.checks([tool, [2, "R", "successful"]], ["a", "a"])
    assert not evidence.checks([tool, [2, "A", "all tests passed"]], ["a"])
    assert not evidence.checks([[3, "T", "Bash pytest && echo 9 passed"], ok], ["a", "a"])
    output = evidence.checks([tool, [4, "T", "Bash cat README.md"], ok, [1, "E", "Exit code: 1"]], ["a", "b", "b", "a"])
    assert len(output) == 1 and output[0][-1] == "exit 1", output


def test_unverified_quotes_are_not_evidence_and_pins_win():
    tree, pdir = _fixture()
    entry = _entry(tree, pdir)
    body = "U: I have a question.\nA: Use the order number."
    _append(entry, body)
    note = Path(pdir, "topics", "billing.md")
    note.parent.mkdir()
    note.write_text("# billing\n\n## Decisions\n- [d1] 2026-12-01 · Use the order number.\n")
    op = dict(op="add", type="decision", text="Use the order number.", quote="Use the order number.")
    evidence.link(entry, [op], os.path.join(pdir, "memory.md"), [str(note)], body)
    assert "decision" not in entry["handoff"], "agent words cannot substantiate a user choice"
    assert not evidence._supports([1, "U", "I have a question."], "I have a question.", "Use the order number.", body)
    assert not evidence._supports([1, "U", "Use port 5000."], "Use port 5000.", "Use port 3000.", "U: Use port 5000.")
    assert not evidence._supports(
        [1, "U", "Use the order number."], "Use the order number.", "Use the order number.", body
    )
    evidence.link(entry, [dict(op, quote="A made up quote")], os.path.join(pdir, "memory.md"), [str(note)], body)
    assert "decision" not in entry["handoff"]


def test_rules_search_and_length_survive_a_full_digest():
    tree, pdir = _fixture()
    entry = _entry(tree, pdir)
    _append(entry, "U: Fix it.\nA: Next: investigate the timeout.")
    state = dict(sessions={"a": entry})
    rules = ("/rules.md", dict(facts=[], lines=[("raw", "## Rules"), ("raw", "- Always ask before pushing.")]))
    data = {
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": digest.rules_block([rules], 400)
            + "\n\nNellie's memory of this repo: search here.\n\nNotes\n"
            + "- long note\n" * 200,
        },
        "systemMessage": "warning",
    }
    with (
        patch.object(handoff.disk, "load", return_value=state),
        patch.object(projects, "ignored", return_value=False),
        patch.object(config, "budget", return_value=1500),
    ):
        out = handoff.context(data, pdir, tree)
    ctx = out["hookSpecificOutput"]["additionalContext"]
    assert ctx.index("Always ask") < ctx.index("Resume ·") < ctx.index("search here")
    assert len(ctx) <= 1500 and ctx.endswith("long note") and out["systemMessage"] == "warning", ctx


def test_a_finished_green_test_is_not_a_reason_to_resume():
    tree, pdir = _fixture()
    entry = _entry(tree, pdir)
    _append(entry, "U: Verify.\nT: Bash pytest\nR: 2 passed\nA: Done.", ["c", "c"])
    entry["distilled"] = entry["conv_len"]
    selected = ("chat", entry, dt.datetime.now(), entry["handoff"]["head"])
    with patch.object(config, "opt", return_value="none"):
        assert handoff._build(pdir, selected, []) is None


def test_retries_and_stale_annotations_win_over_proposed_actions():
    one = [100, "T", "Bash pytest"]
    runs = [one, [80, "E", "1 failed"], one, [40, "R", "1 passed"]]
    checks = evidence.checks(runs, ["a", "a", "b", "b"])
    assert len(checks) == 1 and checks[0][3] == "1 passed", checks
    ref = dict(hash=evidence.fingerprint(b"Agent: Merge PR #12"))
    item = dict(entry=dict(handoff=dict(open=ref)))
    for annotation in (" (0d) (#12 merged 2026-12-12)", " (not found: src/old.py) (1d)", " (1d) (#12 closed unmerged)"):
        line = "- Agent: Merge PR #12" + annotation
        assert handoff._flagged(line, item)
        assert handoff._note_hash(line) == ref["hash"]
    assert not handoff._flagged("- Agent: Merge PR #12 (0d)", item)


def test_old_plans_negated_instructions_and_finished_files_are_not_next_steps():
    for user, quote, note in (
        ("Do not merge the PR.", "merge the PR", "Merge the PR."),
        (
            "Never deploy the service without review.",
            "Never deploy the service without review.",
            "Deploy the service without review.",
        ),
        ("Should we merge the PR?", "merge the PR", "Merge the PR."),
    ):
        assert not evidence._supports([1, "U", user], quote, note, "U: " + user)
    tree, pdir = _fixture()
    entry = _entry(tree, pdir)
    assert evidence.checkpoint(entry, "A: Next: ship", dict(ended=entry["last_activity"], branch="other"), []) is None
    Path(tree, "foo.py").write_text("x")
    _append(entry, "U: Review foo.py.\nA: Done.")
    selected = ("chat", entry, dt.datetime.now(), entry["handoff"]["head"])
    assert handoff._build(pdir, selected, []) is None
    body = "A: Next: run the tests.\nT: Bash pytest\nR: 31 passed\nA: All done."
    _append(entry, body, ["x", "x"])
    mp = Path(pdir, "memory.md")
    mp.write_text("# memory\n\n## Open work\n- [o2] 2026-12-01 · Agent: run the tests.\n")
    op = dict(op="add", type="open", owner="agent", text="run the tests.", quote="run the tests.")
    evidence.link(entry, [op], str(mp), [], body)
    assert "open" not in entry["handoff"]
    assert handoff._build(pdir, selected, []) is None
    _append(entry, "U: Investigate.\nA: Stopped: rewrote src/retry.py.\n  Next: rerun the tests.")
    entry["distilled"] = entry["conv_len"]
    block = handoff._build(pdir, selected, [])["block"]
    assert "Stopped: rewrote" in block and "Next: rerun" in block


def test_resolved_failure_is_quiet_and_different_directories_do_not_cancel_each_other():
    tree, pdir = _fixture()
    entry = _entry(tree, pdir)
    _append(
        entry,
        "U: Check this.\nT: Bash pytest\nE: 1 failed\nT: Bash pytest\nR: 10 passed\nA: Done.",
        ["a", "a", "b", "b"],
    )
    entry["distilled"] = entry["conv_len"]
    assert handoff._build(pdir, ("chat", entry, dt.datetime.now(), entry["handoff"]["head"]), []) is None
    call = 'exec_command {"cmd":"pytest","workdir":"service_a"}'
    records = [
        [100, "T", call],
        [90, "R", "1 failed"],
        [70, "T", call.replace("service_a", "service_b")],
        [40, "R", "3 passed"],
    ]
    assert [c[-1] for c in evidence.checks(records, ["a", "a", "b", "b"])] == ["1 failed", "3 passed"]
