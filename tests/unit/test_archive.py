"""Reading transcripts and writing a session's archive: which records are kept, and what is distilled next."""

import json
import os
import tempfile

from support import FAKE_KEY, capture, captured_entry, rec, write_transcript

from nellie import archive, distill, transcripts


def test_read_new_lines_partial():
    with tempfile.NamedTemporaryFile("wb", delete=False) as f:
        f.write(b'{"a":1}\n{"b":2}\n{"c":')
    lines, off = transcripts.read_new_lines(f.name)
    assert lines == ['{"a":1}', '{"b":2}'] and off == 16
    assert transcripts.read_new_lines(f.name, off) == ([], 16)
    os.unlink(f.name)


def test_heal_follows_an_archive_edited_by_hand():
    d = tempfile.mkdtemp()
    e = captured_entry(d, [rec("user", "word " * 200)])
    n = e["conv_len"]
    e.update(distilled=n, compacted=n, fails=2, strike_to=n, first_fail_at=1.0)
    assert archive.heal(e) is None, "nothing changed"
    text = open(e["archive"]).read()
    with open(e["archive"], "w") as f:  # you delete a leaked secret from it
        f.write(text.replace("word " * 20, "", 1))
    assert archive.heal(e) == n and e["conv_len"] == n - 100 == e["distilled"] == e["compacted"], e
    assert e["fails"] == 0 and e["strike_to"] is None, "a strike's span is in the old offsets"
    e["distilled"] = e["conv_len"] - 300  # 300 chars wait; you delete 100 more from the part already distilled
    text = open(e["archive"]).read()
    with open(e["archive"], "w") as f:
        f.write(text.replace("word " * 20, "", 1))
    archive.heal(e)
    assert e["conv_len"] - e["distilled"] == 300, ("nothing that waits is lost", e["conv_len"] - e["distilled"])


def test_tail_rule():
    d = tempfile.mkdtemp()
    agent_only = captured_entry(d, [rec("assistant", "short agent reply")], "a1")
    approval = captured_entry(d, [rec("user", "yes, do it")], "a2")
    long_ = captured_entry(d, [rec("user", "word " * 200)], "a3")
    tool_only = captured_entry(d, [rec("user", [{"type": "tool_result", "content": "ok"}])], "a4")
    assert archive.next_step(agent_only, final=True) == "advance", "a short agent-only tail stays in the archive only"
    assert archive.next_step(approval, final=True) == "call", "a short approval is a decision"
    assert archive.next_step(approval, final=False) == "none", "while idle, a short tail waits for more"
    assert archive.next_step(long_, final=False) == "call"
    assert archive.next_step(tool_only, final=True) == "advance", "R: lines are never sent to the model"
    archive.advance(agent_only)
    assert archive.next_step(agent_only, final=True) == "none" and agent_only["distilled"] == agent_only["conv_len"]
    assert "A: short agent reply" in open(agent_only["archive"]).read()


def test_read_new_lines_keeps_records_with_unicode_line_separators():
    line = json.dumps({"type": "user", "message": {"content": "a\u2028b\u0085c"}}, ensure_ascii=False)
    with tempfile.NamedTemporaryFile("wb", delete=False) as f:
        f.write((line + "\n" + '{"x":1}\n').encode())
    lines, off = transcripts.read_new_lines(f.name)
    assert len(lines) == 2 and json.loads(lines[0])["message"]["content"] == "a\u2028b\u0085c", lines
    os.unlink(f.name)


def test_copied_records_from_a_parent_session_are_skipped():
    d = tempfile.mkdtemp()
    lines = [
        rec("user", "PARENT-WORK " * 20, sessionId="parent-1", ts="2026-10-01T09:00:00Z"),
        rec("user", "CHILD-WORK " * 20, sessionId="child-22", ts="2026-11-03T10:00:00Z"),
    ]
    for sid in ("child-22", None):  # registered by its hook, or found from the file's own last records
        e = captured_entry(d, lines, sid)
        arc = open(e["archive"]).read()
        assert "CHILD-WORK" in arc and "PARENT-WORK" not in arc, arc
        assert e["sid"] == "child-22" and e["started"].startswith("2026-11-03")
        os.remove(e["archive"])


def test_records_from_an_excluded_folder_are_never_stored():
    d = tempfile.mkdtemp()
    tx = write_transcript(
        os.path.join(d, "x.jsonl"),
        [rec("user", "PUBLIC-WORK " * 20), rec("user", "SECRET-WORK " * 20, cwd="/repo/secret/sub")],
    )
    e = archive.new_entry("s1", "k")
    capture(e, tx, os.path.join(d, "p", "sessions"), excludes=["/repo/secret"])
    arc = open(e["archive"]).read()
    assert "PUBLIC-WORK" in arc and "SECRET-WORK" not in arc


def test_a_record_that_breaks_shrink_is_skipped_not_retried_forever():
    d = tempfile.mkdtemp()
    bad = rec("user", [{"type": "text", "text": 42}])
    lone = json.dumps(
        {
            "type": "user",
            "message": {"content": "half an emoji \ud83d here"},
            "sessionId": "s1",
            "cwd": "/repo",
            "timestamp": "2026-11-03T10:00:00Z",
        }
    )
    e = captured_entry(d, [bad, lone, rec("user", "GOOD-WORK " * 20)])
    arc = open(e["archive"]).read()
    assert (
        "GOOD-WORK" in arc
        and "half an emoji" in arc
        and e["cap_offset"] == os.path.getsize(os.path.join(d, "s1.jsonl"))
    )


def test_excluded_records_leave_no_metadata():
    d = tempfile.mkdtemp()
    tx = write_transcript(
        os.path.join(d, "x.jsonl"),
        [
            rec("user", "PUBLIC-WORK " * 20, gitBranch="main"),
            rec("user", "SECRET-WORK " * 20, cwd="/repo/secret/sub", gitBranch="alex/acquire-acme-confidential"),
        ],
    )
    e = archive.new_entry("s1", "k")
    capture(e, tx, os.path.join(d, "p", "sessions"), excludes=["/repo/secret"])
    arc = open(e["archive"]).read()
    assert e["branch"] == "main" and e["cwd"] == "/repo" and "acquire-acme" not in arc, (e["branch"], e["cwd"])


def test_a_deeply_nested_record_is_skipped():
    d = tempfile.mkdtemp()
    deep = json.dumps({"type": "user", "message": {"content": "x"}, "sessionId": "s1", "toolUseResult": None})
    deep = deep.replace("null", "[" * 3000 + "]" * 3000)
    e = captured_entry(d, [deep, rec("user", "AFTER-DEEP " * 20)])
    assert "AFTER-DEEP" in open(e["archive"]).read() and e["cap_offset"] == os.path.getsize(os.path.join(d, "s1.jsonl"))


def test_wait_for_final_ignores_an_earlier_message_that_ends_the_same_way():
    d = tempfile.mkdtemp()
    tx = write_transcript(
        os.path.join(d, "w.jsonl"),
        [
            rec("assistant", [{"type": "text", "text": "Done."}, {"type": "tool_use", "name": "Edit", "input": {}}]),
            rec("user", [{"type": "tool_result", "content": "ok"}]),
        ],
    )
    assert archive.wait_for_final(tx, "Both files updated. Done.", timeout=0.5) is False, (
        "the final message isn't written yet"
    )
    with open(tx, "a") as f:
        f.write(rec("assistant", [{"type": "text", "text": "Both files updated. Done."}]) + "\n")
    assert archive.wait_for_final(tx, "Both files updated. Done.", timeout=0.5) is True


def test_a_compacted_tail_waits_instead_of_being_skipped():
    d = tempfile.mkdtemp()
    agent_only = captured_entry(d, [rec("assistant", "short agent reply")], "a5")
    assert archive.next_step(agent_only, final=True, can_skip=False) == "none", "compaction alone never skips a tail"
    assert archive.next_step(agent_only, final=True, can_skip=True) == "advance"


def test_an_archive_name_never_leaves_sessions():
    d = tempfile.mkdtemp()
    e = captured_entry(d, [rec("user", "work " * 40, ts="../../../x")])
    assert os.path.dirname(e["archive"]) == os.path.join(d, "p", "sessions"), e["archive"]
    sd = os.path.join(d, "x", "y", "z", "sessions")  # deep enough that a bad name still lands inside d
    odd = dict(archive.new_entry("s9-0000", "k"), last_activity="../../../x")  # a state.v2.json edited by hand
    assert os.path.dirname(archive._archive_for_append(odd, sd)) == sd, odd["archive"]


def test_slash_commands_keep_what_was_typed():
    cmd = (
        "<command-message>fix-linear-ticket is running…</command-message>\n<command-name>/fix-linear-ticket"
        "</command-name>\n<command-args>PROJ-12, but do NOT touch the billing migration</command-args>"
    )
    out = transcripts.shrink(
        [
            rec("user", cmd),
            rec("user", "SKILL BODY with the args", isMeta=True),
            rec("user", "Caveat: the staging DB is shared with QA, so never truncate tables there."),
            rec("user", "<local-command-stdout>Total cost: $0.12</local-command-stdout>"),
        ]
    )
    assert "U: /fix-linear-ticket PROJ-12, but do NOT touch the billing migration" in out, out
    assert "never truncate tables there" in out, ("a prompt that starts with Caveat: is the user's own", out)
    assert "SKILL BODY" not in out and "Total cost" not in out, out


def test_a_timestamp_that_is_not_iso_never_dates_a_session():
    meta = transcripts.session_meta(
        [rec("user", "hi", ts="2026-11-06T10:00:00Z"), rec("assistant", "ok", ts="1762423200")]
    )
    assert meta["started"] == meta["ended"] == "2026-11-06T10:00:00Z", meta
    d = tempfile.mkdtemp()
    e = captured_entry(
        d, [rec("user", "work " * 200, ts="2026-11-06T10:00:00Z"), rec("assistant", "ok", ts="1762423200")]
    )
    mp = os.path.join(d, "memory.md")
    distill.commit(
        e, mp, {"ops": [{"op": "add", "type": "open", "text": "use flock"}], "session_line": "s", "segment": ""}, ""
    )
    assert "2026-11-06 · use flock" in open(mp).read(), "a commit never fails on a record's odd timestamp"


def test_each_subagent_final_report_is_kept_redacted_and_bounded():
    """The three ways a subagent's report reaches the parent transcript (shapes from real sessions): a hand-back
    message (a meta record), a background agent's notification with the report inline, and a foreground agent's
    tool result. Each is kept as one S: entry, redacted and cut, and the distill reads it; the launch stub is not."""
    pointer = 'This agent\'s report was delivered to you as a message from "a1" (its SubagentHandback call).'
    lines = [
        rec("assistant", [{"type": "tool_use", "id": "t1", "name": "Agent", "input": {"description": "Find the bug"}}]),
        rec(
            "user",
            [
                {
                    "type": "tool_result",
                    "tool_use_id": "t1",
                    "content": [{"type": "text", "text": "Async agent launched"}],
                }
            ],
            toolUseResult={"isAsync": True, "status": "async_launched", "agentId": "a1"},
        ),
        rec(
            "user",
            'Another Claude session sent a message:\n<agent-message from="a1">\n[Subagent hand-back] frame\n  '
            "handback: the race is in jobs.py:48",
            isMeta=True,
            origin={
                "kind": "peer",
                "from": "a1",
                "handback": True,
                "handbackReportText": f"handback: race in jobs.py:48 {FAKE_KEY}",
            },
        ),
        rec(
            "user",
            f'<task-notification>\n<task-id>a1</task-id>\n<status>completed</status>\n<summary>Agent "Find the bug" '
            f"finished</summary>\n<result>{pointer}\n</result>\n<usage>9</usage>\n</task-notification>",
            origin={"kind": "task-notification"},
        ),
        rec(
            "user",
            '<task-notification>\n<task-id>a2</task-id>\n<summary>Agent "Old style" completed</summary>\n<result>'
            "inline: the cache key ignores the locale\n" + "x" * 20000 + "</result>\n</task-notification>",
        ),
        rec(
            "user",
            [{"type": "tool_result", "tool_use_id": "t3", "content": [{"type": "text", "text": "  " + pointer}]}],
            toolUseResult={
                "status": "completed",
                "agentId": "a3",
                "handback": "send",
                "handbackReport": {"text": "sync: tests pass"},
            },
        ),
    ]
    out = transcripts.shrink(lines, archive.ARCHIVE_RESULT_CHARS)
    entries = [e for e in out.split("\n") if e[:1] != " "]
    assert "S: handback: race in jobs.py:48" in out and FAKE_KEY not in out, out
    assert 'S: Agent "Find the bug" finished' in out and pointer not in out, out
    assert 'S: Agent "Old style" completed\n  inline: the cache key ignores the locale' in out, out
    assert "S: sync: tests pass" in out, out
    assert 10000 < out.count("x") < transcripts.SUBAGENT_CHARS, "a long report is cut, not dropped"
    assert len([e for e in entries if e.startswith("S: ")]) == 4 and not any(e.startswith("U: ") for e in entries), out
    with tempfile.TemporaryDirectory() as d:
        e = captured_entry(d, lines)
        text, _, _, user = archive.pending_text(e)
        assert "S: handback: race in jobs.py:48" in text and "S: sync: tests pass" in text and not user, text


def test_simultaneous_threads_have_independent_text_cards_and_proof():
    from nellie import digest, disk, memory

    d = tempfile.mkdtemp()
    mp = os.path.join(d, "p", "memory.md")
    ids = ("01abcd88-08ac-7000-8000-111111111111", "01abcd88-3eac-7000-8000-222222222222")
    quote = "please explain in plain language"
    entries = []
    for sid, word in zip(ids, ("alpha", "beta")):
        e = captured_entry(d, [rec("user", f"{quote} {word}")], sid)
        entries.append(e)
        op = dict(op="add", type="rule", text="Explain in plain language.", kind="communication", quote=quote)
        distill.commit(e, mp, {"ops": [op], "session_line": word}, disk.read(mp), store=d)
    a, b = entries
    assert a["archive"] != b["archive"]
    assert "beta" not in disk.read(a["archive"]) and "alpha" not in disk.read(b["archive"])
    assert archive.heal(a) is None
    live = digest._session_lines({"sessions": digest.archive_sessions(os.path.dirname(mp))}, [a], 1794010000)
    assert "alpha · active" in live[0] and "beta" in live[1], live
    proof = memory.parse(disk.read(os.path.join(d, "rules.md")))["facts"][0]["text"]
    assert memory.rule_proof(proof)[2] == [archive.session_ref(x) for x in entries]
    # An old state pointer left over from a collision must not expose the other thread's text or status.
    a.update(archive=b["archive"], distilled=0)
    assert not archive.pending_text(a)[0] and not distill.prepare(a, mp)["prev"]
    archive.heal(a)
    assert not a["archive"] and not a["conv_len"]


def test_verified_legacy_file_resumes_without_reuse_by_its_neighbour():
    from nellie import disk

    d = tempfile.mkdtemp()
    sd = os.path.join(d, "sessions")
    os.makedirs(sd)
    a = archive.new_entry("12345678-abcdef", "k")
    b = archive.new_entry("12345678-feedbeef", "k")
    legacy = os.path.join(sd, "2026-10-04-12345678.md")
    old_head = "# Session 2026-10-04 09:30–11:00 UTC · branch main · " + a["sid"]
    disk.atomic_write(legacy, archive.archive_text(old_head, ["Status: previous"], "U: before\n"))
    for i, e in enumerate((b, a)):
        archive.capture_commit(e, f"U: after {i}", 10, {}, sd)
    assert a["archive"] == legacy and b["archive"] != legacy
    assert archive.pending_text(a)[0] == "U: after 1" and archive.pending_text(b)[0] == "U: after 0"
    assert open(legacy).readline().strip() == old_head
    unusual = archive.new_entry("../../outside/\n## Card", "k")
    archive.capture_commit(unusual, "U: weird", 10, {}, sd)
    assert os.path.dirname(unusual["archive"]) == sd and archive.pending_text(unusual)[0] == "U: weird"


def test_codex_cwd_and_session_ownership_follow_messages_across_captures():
    d = os.path.realpath(tempfile.mkdtemp())
    sd, log = os.path.join(d, "sessions"), os.path.join(d, "rollout.jsonl")
    entry = archive.new_entry("thread-a", "k")
    allowed, private = os.path.join(d, "repo"), os.path.join(d, "repo", "excluded")
    os.makedirs(private)
    alias = os.path.join(d, "alias")
    os.symlink(private, alias)

    def line(kind, **payload):
        return json.dumps(dict(type=kind, timestamp="2026-12-01T10:15:00Z", payload=payload))

    def user(text):
        return line("response_item", type="message", role="user", content=[{"text": text}])

    turns = [
        line("session_meta", id="parent", cwd=allowed),
        user("copied prompt"),
        line("session_meta", id="thread-a", cwd=allowed),
        user("before"),
        line("turn_context", cwd=alias, git={"branch": "hidden-branch"}),
        user("secret"),
        line("response_item", type="function_call_output", output="secret output"),
        line("turn_context", cwd=allowed),
        user("after"),
    ]
    assert transcripts.shrink(turns, sid="thread-a", excludes=[private]) == "U: before\nU: after"
    for record in turns:
        with open(log, "a") as f:
            f.write(record + "\n")
        capture(entry, log, sd, excludes=[private])
        assert "hidden-branch" not in str(entry) and alias not in str(entry)
    assert archive.split_archive(open(entry["archive"]).read())[2] == "U: before\nU: after\n"
