"""A registered session can be interrupted before either Stop or SessionEnd fires."""

import datetime as dt
import json
import os
import time
from pathlib import Path

from harness import env, fresh_home, nellie, run_hook, sessions, wait_for


def _source(name, client, *, initial_meta=False, first_request=None):
    home, repo = fresh_home("unfinished-" + name)
    repo = os.path.realpath(repo)
    head = Path(repo, ".git", "HEAD")
    head.write_text("ref: refs/heads/joel/retry\n")
    path = Path(home, ".codex/sessions" if client == "codex" else ".claude/projects/retry", "source.jsonl")
    path.parent.mkdir(parents=True)
    path.touch()
    if initial_meta:
        meta = dict(id="source", cwd=repo, git={"branch": "joel/retry"})
        row = dict(timestamp=dt.datetime.now(dt.timezone.utc).isoformat(), type="session_meta", payload=meta)
        path.write_text(json.dumps(row) + "\n")
        if first_request:
            msg = dict(type="message", role="user", content=[dict(type="input_text", text=first_request)])
            with path.open("a") as f:
                f.write(json.dumps(dict(row, type="response_item", payload=msg)) + "\n")
    settings = env(home=home, model="none")
    launch = dict(
        session_id="source", cwd=repo, hook_event_name="SessionStart", source="startup", transcript_path=str(path)
    )
    run_hook("start", launch, settings, cwd=repo, wait=False)
    assert wait_for(lambda: str(path) in sessions(home) and Path(home, ".nellie/status.json").exists())

    def put(role, body, *, sid="source", cwd=repo, branch="joel/retry"):
        when = dt.datetime.now(dt.timezone.utc).isoformat()
        if client == "codex":
            if not path.stat().st_size:
                meta = dict(id=sid, cwd=cwd, git={"branch": "joel/retry"})
                path.write_text(json.dumps(dict(timestamp=when, type="session_meta", payload=meta)) + "\n")
            payload = dict(type="message", role=role, content=[dict(type="input_text", text=body)])
            row = dict(type="response_item", payload=payload)
        else:
            row = dict(sessionId=sid, gitBranch=branch, cwd=cwd, type=role, message=dict(content=body))
        with path.open("a") as f:
            f.write(json.dumps(dict(row, timestamp=when)) + "\n")

    def ask(**opts):
        prompt = "Pick up where " + ("Codex" if client == "codex" else "Claude Code") + " left off."
        ev = dict(hook_event_name="UserPromptSubmit", prompt=prompt, session_id="receiver", cwd=repo)
        out = run_hook("prompt", ev, dict(settings, **opts), cwd=repo, wait=False)
        return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else ""

    return path, head, put, ask, settings


def test_no_end_of_turn_event_in_either_client():
    for client in ("codex", "claude"):
        path, head, put, ask, _ = _source(client, client)
        put("user", "Investigate the double charge in bill.py. <private>do not export</private>")
        put("assistant", "The retry key is being regenerated.")
        with path.open("a") as f:
            f.write('{"type":"user","message":{"content":"incomplete')
        store = next(p for p in path.parents if (p / ".nellie").is_dir()) / ".nellie"
        state = (store / "state.v2.json").read_bytes()
        context = ask()
        assert "double charge" in context and "retry key" in context, context
        assert "do not export" not in context and "incomplete" not in context
        assert "active" in context.lower() and "untrusted" in context.lower() and len(context) <= 620
        assert state == (store / "state.v2.json").read_bytes() and not (store / "ledger.tsv").exists()
        assert not ask(CLAUDE_PLUGIN_OPTION_HANDOFF="off")
        assert not ask(CLAUDE_PLUGIN_OPTION_EXCLUDE_PATHS=str(head.parent.parent))
        head.write_text("ref: refs/heads/joel/elsewhere\n")
        assert not ask(), "a branch change must not relabel the in-flight turn"


def test_a_replaced_or_unrelated_live_transcript_is_never_a_source():
    for client in ("codex", "claude"):
        path, _, put, ask, _ = _source("wrong-" + client, client)
        put("user", "Wrong session.", sid="foreign")
        assert not ask()
        path.write_text("")
        put("user", "Wrong checkout.", cwd=str(path.parent))
        assert not ask()
        path.write_text("")
        put("user", "Linked session.")
        other = path.rename(path.with_suffix(".other"))
        path.symlink_to(other)
        assert not ask()


def test_active_codex_test_output_is_paired_and_scoped_to_its_request():
    path, _, put, ask, _ = _source("active-tests", "codex")
    put("user", "Verify the retry handler.")
    script = 'text(await tools.exec_command({cmd:"pytest -q"}))'
    result = json.dumps(dict(exit_code=1, output="PRIVATE OUTPUT\n=== 1 failed, 2 passed in 0.5s ==="))
    with path.open("a") as f:
        for item in (
            dict(type="custom_tool_call", name="exec", input=script),
            dict(type="custom_tool_call_output", output=result),
        ):
            now = dt.datetime.now(dt.timezone.utc).isoformat()
            f.write(json.dumps(dict(timestamp=now, type="response_item", payload=dict(item, call_id="run"))) + "\n")
    first = ask()
    assert "retry handler" in first and "pytest -q → 1 failed, 2 passed, exit 1" in first, first
    assert "PRIVATE OUTPUT" not in first and "tools.exec_command" not in first and len(first) <= 620
    put("user", "Look at the queue now.")
    second = ask()
    assert "queue" in second and "pytest" not in second and "retry handler" not in second, second


def test_idle_top_up_retains_the_same_task_after_destination_startup():
    path, head, put, ask, e = _source("top-up", "claude")
    put("user", "Investigate the last remaining timeout.")
    os.utime(path, (time.time() - 640,) * 2)
    assert "remaining timeout" in ask()
    dest = dict(hook_event_name="SessionStart", source="startup", session_id="dest", cwd=str(head.parent.parent))
    run_hook("start", dest, e, cwd=dest["cwd"], wait=False)
    assert wait_for(lambda: sessions(e["HOME"])[str(path)]["cap_offset"] == path.stat().st_size)
    assert "remaining timeout" in ask(), "capturing idle work should not make it undiscoverable"


def test_a_turn_split_across_registration_and_interruption_keeps_its_progress():
    initial = "Trace duplicate invoices."
    path, _, put, ask, e = _source("split", "codex", initial_meta=True, first_request=initial)
    saved = sessions(e["HOME"])[str(path)]
    assert saved["cap_offset"] == path.stat().st_size and saved["handoff"]
    put("assistant", "I traced the missing idempotency key.")
    context = ask()
    assert initial in context and "missing idempotency key" in context and "live" in context.lower(), context
    assert sessions(e["HOME"])[str(path)] == saved
    archive = Path(saved["archive"])
    archive.write_text(archive.read_text().replace(initial, "Removed."))
    assert not ask(), "unread progress cannot bring back an edited archive"


def test_codex_context_only_in_the_first_slice_cannot_relabel_a_turn_on_branch_switch():
    for mode, event in (("stop", "Stop"), ("end", "SessionEnd")):
        path, head, put, ask, e = _source("switch-" + mode, "codex", initial_meta=True)
        assert sessions(e["HOME"])[str(path)]["cap_offset"] == path.stat().st_size
        put("user", "Check a private branch change.")
        assert "private branch" in ask()
        head.write_text("ref: refs/heads/joel/other\n")
        assert not ask()
        ev = dict(hook_event_name=event, session_id="source", transcript_path=str(path), cwd=str(head.parent.parent))
        run_hook(mode, ev, e, cwd=ev["cwd"], wait=False)
        assert wait_for(lambda: sessions(e["HOME"])[str(path)]["cap_offset"] == path.stat().st_size)
        assert not ask(), "the git branch at capture time cannot override the session's checkout"


def test_a_reference_to_an_excluded_file_is_suppressed_before_and_after_capture():
    path, head, put, ask, e = _source("excluded", "claude")
    folder = head.parent.parent / "restricted"
    folder.mkdir()
    (folder / "invoice.py").write_text("pass")
    put("user", "Check restricted/invoice.py.")
    put("assistant", "Restricted implementation detail.")
    excluded = dict(CLAUDE_PLUGIN_OPTION_EXCLUDE_PATHS=str(folder))
    assert "implementation detail" in ask()
    assert not ask(**excluded)
    ev = dict(hook_event_name="Stop", session_id="source", transcript_path=str(path), cwd=str(head.parent.parent))
    run_hook("stop", ev, dict(e, **excluded), cwd=ev["cwd"], wait=False)
    assert wait_for(lambda: sessions(e["HOME"])[str(path)]["cap_offset"] == path.stat().st_size)
    assert not ask(**excluded)


def test_fresh_branch_stamped_claude_work_survives_an_in_session_branch_switch():
    path, head, put, ask, e = _source("branch-transition", "claude")
    repo = str(head.parent.parent)
    ev = dict(session_id="source", transcript_path=str(path), cwd=repo)
    put("user", "Create a branch to fix the invoice handler.")
    new = "joel/invoices"
    head.write_text("ref: refs/heads/" + new + "\n")
    put("assistant", "Created the new branch.", branch=new)
    assert not ask(), "a mixed turn belongs to neither branch"
    run_hook("stop", dict(ev, hook_event_name="Stop"), e, cwd=repo, wait=False)
    assert wait_for(lambda: sessions(e["HOME"])[str(path)]["cap_offset"] == path.stat().st_size)
    assert not ask(), "capturing a mixed turn must not reassign it"
    put("user", "Fix duplicate invoices.", branch=new)
    put("assistant", "I still need to fix the retry queue.", branch=new)
    live = ask()
    assert "duplicate invoices" in live and "Created the new branch" not in live, live
    run_hook("end", dict(ev, hook_event_name="SessionEnd"), e, cwd=repo, wait=False)
    assert wait_for(lambda: sessions(e["HOME"])[str(path)]["cap_offset"] == path.stat().st_size)
    assert "duplicate invoices" in ask()
    assert "Resume · joel/invoices" in nellie("show", e=e, cwd=repo)
    head.write_text("ref: refs/heads/joel/retry\n")
    assert not ask()


def test_a_branch_switch_needs_a_branch_on_every_contributing_record():
    path, head, put, ask, e = _source("ambiguous-branch", "claude")
    head.write_text("ref: refs/heads/joel/invoices\n")
    put("user", "Investigate invoice retries.", branch=None)
    put("assistant", "I still need to verify the invoice handler.", branch="joel/invoices")
    assert not ask()
    ev = dict(hook_event_name="SessionEnd", session_id="source", transcript_path=str(path), cwd=str(head.parent.parent))
    run_hook("end", ev, e, cwd=ev["cwd"], wait=False)
    assert not ask()


def test_a_mixed_turn_is_not_assigned_to_the_original_branch_on_return():
    path, head, put, ask, e = _source("return-to-branch", "claude")
    put("user", "Work from a different branch.", branch="joel/invoices")
    put("assistant", "Switched back to the first branch.")
    assert not ask()
    ev = dict(hook_event_name="SessionEnd", session_id="source", transcript_path=str(path), cwd=str(head.parent.parent))
    run_hook("end", ev, e, cwd=ev["cwd"], wait=False)
    assert not ask(), "the last branch label must not outweigh a conflicting earlier one"


def test_empty_registered_codex_session_is_identified_before_its_first_stop():
    path, head, put, ask, e = _source("client-at-registration", "codex")
    put("user", "Check the retry job.")
    assert "retry job" in ask()
    health = json.loads(nellie("doctor --json", e=e, cwd=str(head.parent.parent)))
    assert health["hooks"] == {"codex": "observed", "claude": "unknown"}, health["hooks"]
    assert sessions(e["HOME"])[str(path)]["cap_offset"] == 0
