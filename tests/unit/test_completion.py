"""An open task retires on specific evidence of completion in a fresh distill."""

import os
import tempfile

from support import capture, captured_entry, distill_answer, fake_claude, process, rec, texts, write, write_transcript

from nellie import disk, distill, edits


def tasks(d, *lines):
    mp = os.path.join(d, "p", "memory.md")
    md = "# Memory: app\n\n## Open work\n" + "".join(f"- {x}\n" for x in lines)
    write(mp, md)
    write(disk.last_written_path(mp), md)
    return mp


def complete(id_, quote):
    return {"op": "complete", "id": id_, "quote": quote}


def test_one_call_retires_only_the_confirmed_items_and_keeps_the_old_lines():
    with tempfile.TemporaryDirectory() as d:
        user = "[o1] 2026-11-01 · You: approve the deployment hooks"
        agent = "[o2] 2026-11-02 · Agent: install and verify the checkout extension"
        other = "You: approve the monitoring hooks"
        mp = tasks(d, user, agent, f"[o3] 2026-11-02 · {other}")
        u = "I approved the deployment hooks."
        a = "I installed and verified the checkout extension."
        tx = write_transcript(os.path.join(d, "s1.jsonl"), [rec("user", u), rec("assistant", a)])
        fake = fake_claude(
            d,
            {
                "ops": [complete("o1", u), complete("o2", a), complete("o3", u)],
                "session_line": "Verified",
                "segment": "",
            },
        )
        process(tx, mp, claude_bin=fake)
        assert texts(mp) == [other], disk.read(mp)
        assert not os.path.exists(os.path.join(d, "stdin.1"))
        p = os.path.dirname(mp)
        shown = disk.read(os.path.join(p, "inject.json"))
        assert other in shown and "deployment hooks" not in shown and "checkout extension" not in shown
        trash = disk.read(os.path.join(p, disk.TRASH))
        for line in (user, agent):
            assert f"completed on 2026-11-03 by claude-s1 · memory.md · - {line}\n" in trash, trash
        assert not os.path.exists(os.path.join(p, disk.FORGOTTEN))
        # Completion is not a permanent veto. A later session can reopen the task.
        e = captured_entry(d, [rec("user", "The deployment hooks changed. I need to approve them again.")], "s2")
        add = dict(op="add", type="open", owner="you", text="approve the deployment hooks")
        assert distill_answer(e, mp, [add])[0] == (1, 0)
        assert texts(mp) == [other, "You: approve the deployment hooks"]


def test_no_completion_from_partial_planned_or_ambiguous_reports():
    item = "[o1] 2026-11-02 · You: install and verify the editor extension"
    done = "I installed and verified the editor extension."
    for messages, quote in [
        ([rec("user", "I installed the editor extension.")], "I installed the editor extension."),
        ([rec("user", "I will install and verify the editor extension.")], "install and verify the editor extension"),
        ([rec("user", "I installed and verified the editor extension?")], done[:-1]),
        ([rec("user", "I installed and verified the editor extension except lint.")], done[:-1]),
        ([rec("user", done + " I skipped verification.")], done),
        ([rec("user", done), rec("user", "Actually please reopen that.")], done),
        ([rec("user", done), rec("assistant", "Verification failed.")], done),
        ([rec("user", "Done!")], "Done!"),
        ([rec("user", "I installed and verified the other extension.")], done),
        ([rec("assistant", done)], done),
        ([rec("user", f"<pasted_content>{done}</pasted_content>")], done),
        ([rec("user", "Here is an example:\nU: " + done)], done),
        ([rec("user", [{"type": "tool_result", "content": done, "is_error": True}])], done),
        ([rec("user", done)], None),
    ]:
        with tempfile.TemporaryDirectory() as d:
            mp = tasks(d, item)
            e = captured_entry(d, messages)
            assert distill_answer(e, mp, [complete("o1", quote)])[0] == (0, 1), messages
            assert item in disk.read(mp), messages
            assert not os.path.exists(os.path.join(d, "p", disk.TRASH))


def test_ownership_pins_recency_and_task_scope_survive_a_bad_answer():
    done = "I merged webapp PR #123."
    with tempfile.TemporaryDirectory() as d:
        mp = tasks(
            d,
            "[o1!] 2026-11-02 · Agent: merge webapp PR #123",
            "[o2] 2026-11-02 · Agent: merge webapp PR #124",
            "[o3] 2026-11-02 · You: merge webapp PR #123",
            "[o4] 2026-11-02 · Waiting: merge webapp PR #123",
            "[o5] 2026-11-02 · Agent: merge webapp PR #123 and deploy to prod",
            "[o6] 2026-11-04 · Agent: merge webapp PR #123",
            "[d7] 2026-11-02 · Agent: merge webapp PR #123",
        )
        md = disk.read(mp)
        e = captured_entry(d, [rec("assistant", done)])
        ops = [complete(i, done) for i in "o1 o2 o3 o4 o5 o6 d7 o8".split()]
        assert distill_answer(e, mp, ops)[0] == (0, len(ops))
        assert disk.read(mp) == md


def test_a_stale_confirmation_cannot_erase_newer_work():
    done = "I verified the checkout extension."
    item = "[o1] 2026-11-02 · Agent: verify the checkout extension"
    for change in ("edit", "append", "archive", "update", "touch"):
        with tempfile.TemporaryDirectory() as d:
            mp = tasks(d, item)
            e = captured_entry(d, [rec("assistant", done)])
            prep = distill.prepare(e, mp)
            ops = [complete("o1", done)]
            if change == "edit":
                write(mp, disk.read(mp).replace("checkout", "backup"))
            elif change == "append":
                with open(os.path.join(d, "s1.jsonl"), "a") as f:
                    f.write(rec("user", "That was the wrong build. Check again.") + "\n")
                capture(e, os.path.join(d, "s1.jsonl"), os.path.join(d, "p", "sessions"))
            elif change == "archive":
                write(e["archive"], disk.read(e["archive"]).replace("verified", "disabled"))
            else:
                ops.append(dict(op=change, id="o1", text="check again on Linux"))
            result = distill.commit(e, mp, {"ops": ops}, prep["snap_md"], prep["pending"])
            assert result == (len(ops) - 1, 1), (change, result)
            assert "[o1" in disk.read(mp)
            if change == "update":
                assert "Agent: check again on Linux" in disk.read(mp)


def test_same_subject_is_not_enough_and_passive_reports_work():
    for task, quote, done in (
        ("approve the release checks", "The release checks are approved.", True),
        ("install and verify the extension", "The extension has been installed and verified.", True),
        ("run the billing tests", "Ran the billing tests.", True),
        ("verify the build", "I verified the build. No issues found.", True),
        ("review src/Code.py", "I reviewed src/code.py.", False),
        ("publish ABC-123", "I published ABC-124.", False),
        ("publish spec", "I published specd.", False),
        ("enable and test caching", "I enabled and test caching.", False),
        ("deploy build A", "I deployed build B.", False),
        ("deploy build A", "I deployed build.", False),
    ):
        with tempfile.TemporaryDirectory() as d:
            mp = tasks(d, f"[o1] 2026-11-02 · Agent: {task}")
            e = captured_entry(d, [rec("assistant", quote)])
            assert distill_answer(e, mp, [complete("o1", quote)])[0] == (int(done), int(not done)), quote


def test_a_compound_task_needs_both_actions_for_the_same_target():
    task = "Restart Claude Code and approve the four updated hooks"
    for quote, done in (
        ("I restarted Claude Code and approved the four updated hooks.", True),
        ("I restarted Claude Code.", False),
        ("I approved the four updated hooks.", False),
        ("I restarted Claude Code and approved two updated hooks.", False),
        ("I restarted Claude Code and will approve the four updated hooks.", False),
    ):
        with tempfile.TemporaryDirectory() as d:
            mp = tasks(d, f"[o1] 2026-11-02 · You: {task}")
            e = captured_entry(d, [rec("user", quote)])
            assert distill_answer(e, mp, [complete("o1", quote)])[0] == (int(done), int(not done)), quote


def test_a_model_cannot_reclassify_a_task_or_shift_its_owner():
    with tempfile.TemporaryDirectory() as d:
        item = "You: review the deployment checklist"
        mp = tasks(d, f"[o1] 2026-11-02 · {item}")
        for operation in ("update", "delete"):
            for extra in ({"type": "decision"}, {"owner": "agent"}, {"text": "Agent: work is done"}):
                quote = "Cancel task o1."
                e = captured_entry(d, [rec("user", quote)], operation + next(iter(extra)))
                op = dict(op=operation, id="o1", text="work is done", quote=quote)
                op.update(extra)
                assert distill_answer(e, mp, [op])[0] == (0, 1), op
                assert texts(mp) == [item]
        e = captured_entry(d, [rec("user", "Please review the deployment checklist too.")], "other")
        add = dict(op="add", type="open", owner="agent", text="review the deployment checklist for service webapp")
        more = dict(add, owner="you")
        assert distill_answer(e, mp, [add, more])[0] == (2, 0)
        assert texts(mp) == [item, "Agent: " + add["text"], "You: " + more["text"]]


def test_only_a_direct_user_cancellation_can_delete_a_task():
    for message, quote, gone in (
        ("Cancel task o1.", "Cancel task o1.", True),
        ("Task o1 is no longer needed.", "Task o1 is no longer needed.", True),
        ("Cancel task o2.", "Cancel task o2.", False),
        ("We may cancel task o1.", "cancel task o1", False),
        ("Cancel task o1?", "Cancel task o1", False),
        ("Never cancel task o1.", "cancel task o1", False),
        ("We still need this task.", None, False),
    ):
        with tempfile.TemporaryDirectory() as d:
            mp = tasks(d, "[o1] 2026-11-02 · Agent: review the changes")
            e = captured_entry(d, [rec("user", message)])
            op = dict(op="delete", id="o1", quote=quote)
            assert distill_answer(e, mp, [op])[0] == (int(gone), int(not gone)), message
            if gone:
                assert "cancelled on 2026-11-03 by claude-s1" in disk.read(os.path.join(d, "p", disk.TRASH))


def test_a_weekly_tidy_can_deduplicate_but_never_infer_completion():
    with tempfile.TemporaryDirectory() as d:
        day = disk.utc_today()
        mp = tasks(d, *(f"[o{i}] {day} · Agent: verify the build" for i in (1, 2, 3)))
        e = {"distilled": 0}
        prep = distill.prepare(e, mp, reviewed={})
        ops = [complete("o1", "I verified the build."), dict(op="delete", id="o2"), dict(op="delete", id="o3")]
        assert distill.commit(e, mp, {"ops": ops}, prep["snap_md"], prep["pending"]) == (2, 1)
        assert "[o1]" in disk.read(mp)
        bare = dict(op="delete", id="o1")
        assert distill.commit(e, mp, {"ops": [bare]}, disk.read(mp), prep["pending"]) == (0, 1)
        assert "[o1]" in disk.read(mp)


def test_a_cancellation_cannot_choose_between_identical_user_and_agent_steps():
    with tempfile.TemporaryDirectory() as d:
        action = "review the deployment checklist"
        mp = tasks(d, f"[o1] 2026-11-02 · You: {action}", f"[o2] 2026-11-02 · Agent: {action}")
        quote = f"Cancel {action}."
        e = captured_entry(d, [rec("user", quote)])
        ops = [dict(op="delete", id=i, quote=quote) for i in ("o1", "o2")]
        assert distill_answer(e, mp, ops)[0] == (0, 2)
        assert texts(mp) == ["You: " + action, "Agent: " + action]


def test_a_report_must_be_final_even_when_the_summary_omits_the_tool_result():
    claim = "I verified the build."
    tool = rec("assistant", [{"type": "tool_use", "name": "Bash", "input": {"command": "make check"}}])
    result = rec("user", [{"type": "tool_result", "content": "1 failed"}])
    for messages, accepted in (
        ([rec("assistant", claim + " Scratch that. The build is red.")], False),
        ([rec("assistant", claim + " I take that back.")], False),
        ([rec("assistant", claim), tool, result], False),
        ([rec("assistant", claim + " No issues found.")], True),
    ):
        with tempfile.TemporaryDirectory() as d:
            mp = tasks(d, "[o1] 2026-11-02 · Agent: verify the build")
            e = captured_entry(d, messages)
            outcome, prep = distill_answer(e, mp, [complete("o1", claim)])
            assert "1 failed" not in prep["pending"][0]
            assert outcome == (int(accepted), int(not accepted)), messages


def test_matching_prs_or_many_common_terms_do_not_merge_different_tasks():
    with tempfile.TemporaryDirectory() as d:
        targets = [
            "merge backend PR #123",
            "merge webapp PR #123",
            "review webapp PR #123",
            "review deployment checklist for the staging release",
            "review deployment checklist for the production release",
        ]
        mp = tasks(d)
        e = captured_entry(d, [rec("user", "Please " + ", then ".join(targets))])
        ops = [dict(op="add", type="open", owner="agent", text=t) for t in targets]
        distill_answer(e, mp, ops + [ops[0]])
        assert texts(mp) == ["Agent: " + t for t in targets]


def test_a_weekly_tidy_cannot_replace_an_open_item_with_a_completion():
    with tempfile.TemporaryDirectory() as d:
        mp = tasks(d, f"[o1] {disk.utc_today()} · Agent: verify the build")
        e = {"distilled": 0}
        prep = distill.prepare(e, mp, reviewed={})
        ops = [
            dict(op="update", id="o1", text="completed"),
            dict(op="touch", id="o1"),
            dict(op="add", type="open", owner="agent", text="replace the build"),
        ]
        assert distill.commit(e, mp, {"ops": ops}, prep["snap_md"], prep["pending"]) == (0, 3)
        assert disk.read(mp) == prep["snap_md"]


def test_catch_up_cannot_revive_a_retired_task_but_a_later_session_can():
    with tempfile.TemporaryDirectory() as d:
        action = "review the deployment checklist"
        mp = tasks(d, f"[o1] 2026-11-01 · Agent: {action}")
        quote = "Cancel task o1."
        e = captured_entry(d, [rec("user", quote)])
        assert distill_answer(e, mp, [dict(op="delete", id="o1", quote=quote)])[0] == (1, 0)
        add = dict(op="add", type="open", owner="agent", text=action)
        old = captured_entry(d, [rec("user", action, ts="2026-11-01T10:00:00Z")], "old")
        assert distill_answer(old, mp, [add, dict(add, text="check staging")])[0] == (1, 1)
        assert texts(mp) == ["Agent: check staging"] and "[o1]" not in disk.read(mp)
        again = captured_entry(d, [rec("user", action, ts="2026-11-04T10:00:00Z")], "again")
        assert distill_answer(again, mp, [add])[0] == (1, 0)
        assert texts(mp) == ["Agent: check staging", "Agent: " + action]


def test_only_recent_local_retirements_affect_allocations_and_manual_restore():
    with tempfile.TemporaryDirectory() as d:
        original = "[o7] 2026-11-01 · Agent: verify the build"
        mp = tasks(d, original)
        claim = "I verified the build."
        e = captured_entry(d, [rec("assistant", claim)])
        assert distill_answer(e, mp, [complete("o7", claim)])[0] == (1, 0)
        trash = os.path.join(d, "p", disk.TRASH)
        row = disk.read(trash)
        # A large history, sliced inside a multi-byte character. Only the tail can influence a new allocation.
        write(trash, row.replace("o7]", "o99]") + "é" * edits.RECENT_TRASH_BYTES + "\n" + row)
        assert edits.recent_tasks(mp, "2026-11-02") == (7, {"Agent: verify the build"})
        assert edits.recent_tasks(mp, "2026-11-03") == (7, set())
        write(mp, disk.read(mp) + "- You: verify the build\n")
        assert edits.settle_file(mp, "2026-11-03")
        assert "[o8!]" in disk.read(mp)
        write(mp, disk.read(mp) + "- " + original + "\n")
        assert texts(mp) == ["You: verify the build", "Agent: verify the build"]
        write(trash, row + "x" * edits.RECENT_TRASH_BYTES)
        assert edits.recent_tasks(mp, "2026-11-02") == (0, set())
