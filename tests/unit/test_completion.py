"""An open task retires on specific evidence of completion in a fresh distill."""

import os
import tempfile

from support import capture, captured_entry, distill_answer, fake_claude, process, rec, texts, write, write_transcript

from nellie import disk, distill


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
            assert f"completed by claude-s1 · memory.md · - {line}\n" in trash, trash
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
                assert "cancelled by claude-s1" in disk.read(os.path.join(d, "p", disk.TRASH))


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
