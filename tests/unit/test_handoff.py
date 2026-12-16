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


def test_an_old_checkpoint_with_fresh_unread_activity_is_not_quiet_at_startup():
    tree, pdir = _fixture()
    path = Path(tree, "open.jsonl")
    entry = _entry(tree, pdir, age=1200)
    entry["ended"] = False
    _append(entry, "U: Investigate invoices.\nA: Next: verify the old queue.")
    state = {"sessions": {str(path): entry}}

    def select():
        return handoff._current(pdir, evidence.checkout(tree), state, {}, time.time())

    assert select(), "a missing host transcript should not suppress the archived source"
    path.write_text("New request still being written")
    assert not select(), "a newly active thread could have superseded the archived request"
    entry["cap_offset"] = path.stat().st_size
    assert select(), "the file timestamp alone is insufficient"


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


def test_excluded_paths_are_checked_again_when_a_missing_file_was_never_stamped():
    tree, pdir = _fixture()
    entry = _entry(tree, pdir)
    _append(entry, "U: Review private/.env.\nA: I still need to check the invoice path.")
    assert evidence.rows(entry)
    assert not evidence.rows(entry, [str(Path(tree, "private"))])
    assert evidence.rows(entry, [str(Path(tree, "other"))])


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


def _captured(body, distilled=True, model="haiku"):
    tree, pdir = _fixture()
    entry = _entry(tree, pdir)
    _append(entry, body)
    if distilled:
        entry["distilled"] = entry["conv_len"]
    with patch.object(config, "opt", return_value=model):
        return handoff._build(pdir, ("chat", entry, dt.datetime.now(), entry["handoff"]["head"]), [])


def test_plain_agent_account_survives_a_summary_without_a_link():
    for report in (
        "I still need to update src/retry.py and rerun the tests.",
        "I’m blocked on the missing billing fixture.",
        "I was interrupted before fixing the timeout in src/retry.py.",
        "I had to stop before running test_retry.",
        "I stopped before I could patch the webhook.",
    ):
        body = "U: Fix the timeout.\nA: I reproduced it. " + report
        item = _captured(body)
        assert item and report in item["block"] and "Agent report [A]" in item["block"], report
        assert item["proofs"][0][1] == "A" and report in item["proofs"][0][2]
        assert "Archive only" in _captured(body, False, "none")["block"]
        assert "Summary pending" in _captured(body, False)["block"]


def test_an_unverified_codex_script_can_label_a_runner_but_never_trigger_startup():
    for runner, script in (
        ("npm test", """await eval(load('helper'))("npm test -- private-args | tee local.log")"""),
        ("pytest", """text(await tools.exec_command({cmd:'pytest private-args',yield_time_ms:1}))"""),
        ("yarn test", 'await eval(load("run"))("yarn test ' + "x" * 170),
        ("tests/run.py", """await eval(load("run"))("/usr/bin/python3 -I -B tests/run.py private-args")"""),
    ):
        body = f"U: Verify billing.\nT: exec {script}\nR: Script running with session ID 342. 45 passed"
        assert not _captured(body), runner
        item = _captured(body + "\nA: I still need to fix the retry key.")
        assert f"{runner} · result unverified" in item["block"], item["block"]
        assert "private-args" not in item["block"] and "45 passed" not in item["block"]
        assert any(p[1] == "T" for p in item["proofs"])
    for script in ('text("npm test")', "const cmd = 'pytest';", "await eval(load('w'))('echo pytest')"):
        item = _captured(f"U: Review.\nT: exec {script}\nA: I still need to fix billing.")
        assert "result unverified" not in item["block"]


def test_unverified_retry_supersedes_the_same_runner_but_not_a_separate_failure():
    rows = [
        [800, "T", 'exec_command {"cmd":"pytest"}'],
        [600, "R", "2 failed"],
        [500, "T", 'exec_command {"cmd":"npm test"}'],
        [400, "R", "4 passed"],
        [300, "T", """exec await eval(load('w'))('npm test -- package')"""],
        [100, "R", "Script running"],
    ]
    lines = handoff._tests(rows, list("aabbcc"))
    assert len(lines) == 2 and lines[0][2] and "2 failed" in lines[0][0], lines
    assert "result unverified" in lines[1][0] and not lines[1][2], lines
    lines = handoff._tests(rows[2:] + rows[:2], list("bbccaa"))
    assert len(lines) == 2 and "result unverified" in lines[0][0] and lines[-1][2], lines


def test_only_a_current_unconditional_agent_step_can_reopen_work():
    for tail in (
        "A: I reproduced it. Done.",
        "A: I can update src/retry.py if you want.",
        "A: I still need to update src/retry.py if we decide to support backoff.",
        "A: I still need to update src/retry.py, but the request was cancelled.",
        "A: I still need to think about this.",
        "A: I still need to finish it.",
        "A: I stopped before lunch.",
        "A: I stopped here.",
        "A: You still need to update src/retry.py.",
        "A: I'll update src/retry.py and rerun the tests.",
        "A: I still need to update src/retry.py. I’ve now done that.",
        "A: Next: update src/retry.py.\n  Done.",
        "A: Next: you need to update src/retry.py.",
        "A: Next: I can update src/retry.py if you want.",
        "A: Next: update src/retry.py. Done.",
        "A: Example:\n  ```\n  I still need to update src/retry.py.\n  ```",
        "A: I still need to update src/retry.py.\nT: Edit src/retry.py\nR: edited",
        "A: I still need to update src/retry.py.\nA: Done.",
        "A: I still need to update src/retry.py.\nU: Never mind.",
        "S: I still need to update src/retry.py.",
    ):
        body = "U: Fix retries in src/retry.py.\n" + tail
        assert not _captured(body) and not _captured(body, False), tail


def test_investigation_without_a_reply_quotes_the_actual_request():
    for call in (
        "Read src/retry.py",
        "Bash cat src/retry.py",
        'exec_command {"cmd":"rg timeout src/retry.py"}',
        'exec text(await tools.exec_command({cmd:"cat src/retry.py"}))',
    ):
        request = "Please fix the timeout in src/retry.py."
        investigation = "\nT: " + call + "\nR: LOCAL_OUTPUT"
        item = _captured("U: " + request + "\nA: I'll take a look." + investigation)
        assert item and request in item["block"] and "No final reply" in item["block"], call
        assert "LOCAL_OUTPUT" not in item["block"] and "I'll take" not in item["block"]
        assert [p[1] for p in item["proofs"]] == ["U", "T"]
        paused = _captured("U: " + request + investigation + "\nU: [Request interrupted by user]")
        assert paused and request in paused["block"], call
        for prompt in ("Thanks!", "What happened?", "I need to fix the timeout myself.", "Fix it."):
            assert not _captured("U: " + prompt + investigation), prompt
        assert not _captured("U: " + request + investigation + "\nA: Done.")
        assert not _captured("U: " + request + investigation + "\nU: Stop.")
        assert not _captured("U: " + request)
        assert not _captured(investigation.lstrip())
        assert not _captured("U: " + request + "\nA: Done." + investigation)
        assert not _captured("U: " + request + "\nT: Bash cat src/retry.py && echo done > src/retry.py")
        assert not _captured("U: " + request + '\nT: exec text(await tools.exec_command({cmd:"cat x; do_more"}))')
        assert not _captured("U: " + request + """\nT: exec await eval(load('w'))('cat src/retry.py')""")


def test_summary_must_not_promote_offers_old_plans_or_user_tasks_to_agent_work():
    tree, pdir = _fixture()
    mp = Path(pdir, "memory.md")
    mp.write_text("# memory\n\n## Open work\n- [o2] 2026-12-01 · Agent: update src/retry.py.\n")
    op = dict(op="add", type="open", owner="agent", text="update src/retry.py.", quote="update src/retry.py")
    for body in (
        "A: I can update src/retry.py if you want.",
        "A: You still need to update src/retry.py.",
        "A: I still need to update src/retry.py. Done.",
        "U: I'll update src/retry.py myself.",
    ):
        entry = _entry(tree, pdir)
        _append(entry, body)
        evidence.link(entry, [op], str(mp), [], body)
        assert "open" not in entry["handoff"], body

    for body in ("A: I still need to update src/retry.py.", "U: Please update src/retry.py."):
        entry = _entry(tree, pdir)
        _append(entry, body)
        evidence.link(entry, [op], str(mp), [], body)
        assert entry["handoff"]["open"]["id"] == "o2"
        entry["distilled"] = entry["conv_len"]
        selected = ("chat", entry, dt.datetime.now(), entry["handoff"]["head"])
        assert "Proposed next [o2]" in handoff._build(pdir, selected, [])["block"]
    mp.unlink()
    assert handoff._build(pdir, selected, []) is None
