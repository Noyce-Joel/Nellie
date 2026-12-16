"""Both directions through real package and shell entry points. All homes, transcripts and model replies are fake."""

import datetime as dt
import json
import os
import re
from pathlib import Path

from harness import T, env, fresh_home, ledger_rows, nellie, run_hook, sessions, terminal, wait_for

USER = "Use the event ID as the retry key."
STEP = "Fix the timeout in src/retry.py and rerun test_retry."
OUT = {
    "ops": [
        {"op": "add", "type": "decision", "topic": "billing", "text": USER, "quote": USER},
        {"op": "add", "type": "open", "owner": "agent", "text": STEP, "quote": STEP},
    ],
    "session_line": "Investigated a timeout.",
    "segment": "Stopped: retry failed",
}


def _story(name, codex=False, prompt=USER, answer="I reproduced it.\nNext: " + STEP, investigate=False, **opts):
    home, repo = fresh_home("handoff-" + name)
    repo = os.path.realpath(repo)
    branch = Path(repo, ".git", "refs", "heads", "retry")
    branch.parent.mkdir(parents=True)
    branch.write_text("a" * 40 + "\n")
    Path(repo, ".git", "HEAD").write_text("ref: refs/heads/retry\n")
    src = Path(repo, "src", "retry.py")
    src.parent.mkdir()
    src.write_text("pass\n")
    model = Path(home, "fake-model")
    model.write_text(
        "#!/usr/bin/python3 -I\nimport sys, json\nsys.stdin.read()\n"
        f"reply = {OUT!r}\n"
        "if '-o' in sys.argv:\n"
        "    open(sys.argv[sys.argv.index('-o')+1], 'w').write(json.dumps(reply))\n"
        "    print(json.dumps(dict(type='turn.completed', usage={})))\n"
        "else:\n"
        "    print(json.dumps(dict(structured_output=reply, usage={})))\n"
    )
    model.chmod(0o700)
    e = dict(env(home=home, claude=str(model), **opts), NELLIE_CODEX_BIN=str(model))
    sid = "12345678-source-" + name
    stamp = dt.datetime.now(dt.timezone.utc).isoformat()
    prompt += " <private>do-not-print-me</private>"
    command = "cat src/retry.py" if investigate else "pytest test_retry.py"
    result = ("def retry():" if investigate else "1 failed, 2 passed in 0.12s.") + " TOOL-OUTPUT-LOCAL-ONLY"
    if codex:
        events = [
            ("session_meta", {"id": sid, "cwd": repo, "git": {"branch": "retry"}}),
            ("response_item", {"type": "message", "role": "user", "content": [{"text": prompt}]}),
            (
                "response_item",
                {
                    "type": "function_call",
                    "name": "exec_command",
                    "call_id": "x",
                    "arguments": json.dumps({"cmd": command}),
                },
            ),
            ("response_item", {"type": "function_call_output", "call_id": "x", "output": result}),
            ("response_item", {"type": "message", "role": "assistant", "content": [{"text": answer}]}),
        ]
        rows = [dict(timestamp=stamp, type=k, payload=v) for k, v in events]
    else:
        events = [
            ("user", prompt),
            (
                "assistant",
                [{"type": "tool_use", "id": "x", "name": "Bash", "input": {"command": command}}],
            ),
            ("user", [{"type": "tool_result", "tool_use_id": "x", "content": result}]),
            ("assistant", answer),
        ]
        rows = [
            dict(timestamp=stamp, cwd=repo, gitBranch="retry", sessionId=sid, type=k, message={"content": v})
            for k, v in events
        ]
    if answer is None:
        rows.pop()
    path = os.path.join(T, sid + ".jsonl")
    Path(path).write_text("".join(json.dumps(r) + "\n" for r in rows))
    ev = dict(session_id=sid, transcript_path=path, cwd=repo, hook_event_name="SessionEnd")
    run_hook("end", ev, e, cwd=repo, wait=False)
    assert wait_for(lambda: Path(home, ".nellie", "status.json").exists())
    return home, repo, e, sessions(home)[path], src, branch


def _start(repo, env, codex=False):
    event = dict(
        cwd=repo,
        source="startup",
        session_id="new-thread",
        hook_event_name="SessionStart",
        model="gpt-test" if codex else "claude-test",
    )
    raw = run_hook("start", event, env, cwd=repo, wait=False)
    return json.loads(raw)["hookSpecificOutput"]["additionalContext"] if raw else ""


def test_both_clients_receive_a_checked_handoff_and_can_see_why():
    for codex in (False, True):
        home, repo, e, entry, src, branch = _story(str(codex), codex=codex)
        assert ledger_rows(home) == 1, entry
        src.write_text("# edited but not committed\n")
        branch.write_text("b" * 40 + "\n")
        ctx = _start(repo, e, codex=not codex)
        block = ctx.split("\n\n")[0]
        assert block.startswith("Resume · retry · " + ("Codex" if codex else "Claude Code")), (entry, ctx)
        assert USER in block and STEP in block and "1 failed, 2 passed" in block, (block, entry)
        assert "HEAD at capture aaaaaaaa" in block and "HEAD → bbbbbbbb" in block and "src/retry.py touched" in block, (
            block
        )
        assert "do-not-print-me" not in ctx and "TOOL-OUTPUT-LOCAL-ONLY" not in ctx
        assert len(block) <= 620 and len(ctx) <= 5000 and ledger_rows(home) == 1
        assert block in nellie("show", e=e, cwd=repo)
        ref = re.search("nellie why (h[a-f0-9]+)", block)[1]
        why = nellie("why " + ref, e=e, cwd=repo)
        assert os.path.basename(entry["archive"]) in why and "topics/billing.md [d" in why, why
        fact_id = re.search(r"Decision note \[(d\d+)\]", block)[1]
        assert why == nellie("why " + fact_id, e=e, cwd=repo)
        assert "TOOL-OUTPUT-LOCAL-ONLY" in why and "do-not-print-me" not in why
        raw = Path(entry["archive"]).read_text().splitlines()
        for number, role in re.findall(r"  L(\d+) ([UATR]):", why):
            assert raw[int(number) - 1].startswith(role + ": "), why
        assert "Dismissed" in nellie("why " + ref + " --dismiss", e=e, cwd=repo)
        assert "Resume ·" not in _start(repo, e)
        assert USER in Path(entry["archive"]).read_text()


def test_edited_or_removed_evidence_cannot_revive_a_handoff():
    _, repo, e, entry, _, _ = _story("correct")
    page = Path(entry["archive"]).parent.parent / "topics" / "billing.md"
    page.write_text(page.read_text().replace(USER, "Use a nonce instead."))
    ctx = _start(repo, e)
    assert "Pinned edit" in ctx and "Use a nonce instead." in ctx and USER not in ctx, ctx
    page.write_text("# billing\n\n## Decisions\n")
    assert "Resume ·" not in _start(repo, e)
    _, repo, e, entry, _, _ = _story("erase")
    path = Path(entry["archive"])
    path.write_text(path.read_text().replace(USER, "X" * len(USER)))
    assert "Resume ·" not in _start(repo, e)
    path.unlink()
    assert "Resume ·" not in _start(repo, e)


def test_terminal_why_groups_linked_facts_and_verified_archive_lines():
    _, repo, e, entry, src, _ = _story("terminal", codex=True)
    e["NO_COLOR"] = "1"
    src.write_text("# changed\n")
    fact = entry["handoff"]["decision"]["id"]
    text = terminal("why " + fact, e, repo)
    assert text.index("Handoff") < text.index(USER) < text.index(STEP) < text.index("Evidence"), text
    assert "1 failed, 2 passed" in text and "src/retry.py touched" in text, text
    assert "topics/billing.md" in text and f"[{fact}]" in text and "do-not-print-me" not in text, text
    assert "TOOL-OUTPUT-LOCAL-ONLY" in text and "TOOL-OUTPUT-LOCAL-ONLY" not in terminal("show", e, repo)
    lines = Path(entry["archive"]).read_text().splitlines()
    for role in ("User", "Agent", "Tool", "Result"):
        match = re.search(rf"L(\d+)\s+{role}\b", text)
        assert match and lines[int(match[1]) - 1].startswith(role[0] + ": "), text
    assert terminal("why --plain", e, repo) == nellie("why", e=e, cwd=repo)
    assert "Dismissed" in terminal("why --dismiss", e, repo)
    assert "No current handoff" in terminal("why", e, repo)


def test_before_distillation_and_on_a_different_branch():
    home, repo, e, entry, _, _ = _story("wait", daily_call_cap=0)
    assert ledger_rows(home) == 0 and entry["distilled"] == 0
    ctx = _start(repo, e)
    assert "Summary pending" in ctx and "Agent report" in ctx and STEP in ctx, ctx
    assert USER not in ctx and "1 failed, 2 passed" in ctx
    assert "Resume ·" not in nellie("show", e=dict(e, CLAUDE_PLUGIN_OPTION_HANDOFF="off"), cwd=repo)
    assert "Resume ·" not in nellie("why", e=dict(e, CLAUDE_PLUGIN_OPTION_EXCLUDE_PATHS=repo), cwd=repo)
    Path(repo, ".git", "HEAD").write_text("ref: refs/heads/unrelated\n")
    assert "Resume ·" not in _start(repo, e)


def test_work_in_progress_is_local_to_this_branch_and_checkout():
    _, repo, e, _, _, _ = _story("elsewhere")
    Path(repo, ".git", "HEAD").write_text("ref: refs/heads/another\n")
    ctx = _start(repo, e)
    assert USER in ctx and STEP not in ctx and "Investigated a timeout" not in ctx and "Resume ·" not in ctx, ctx
    # Same common repo, same branch name, a different physical worktree.
    other = Path(repo).parent / "other-worktree"
    gd = Path(repo, ".git", "worktrees", "other")
    gd.mkdir(parents=True)
    (gd / "commondir").write_text("../..\n")
    (gd / "HEAD").write_text("ref: refs/heads/retry\n")
    other.mkdir()
    (other / ".git").write_text(f"gitdir: {gd}\n")
    ctx = _start(str(other), e)
    assert USER in ctx and STEP not in ctx and "Resume ·" not in ctx, ctx


def test_archive_only_mode_and_path_exclusion():
    home, repo, e, entry, src, _ = _story("archive-only", model="none")
    ctx = _start(repo, e)
    assert "Archive only" in ctx and "Summary pending" not in ctx and os.path.basename(entry["archive"]) in ctx, ctx
    assert "Resume ·" not in nellie("why", e=dict(e, CLAUDE_PLUGIN_OPTION_EXCLUDE_PATHS=str(src.parent)), cwd=repo)
    assert ledger_rows(home) == 0


def test_unlabelled_work_after_a_summary_and_an_interrupted_archive_only_request():
    request = "Fix the webhook timeout in src/retry.py."
    report = "I still need to patch src/retry.py and rerun test_retry."
    answer = "I checked the handler. " * 40 + report
    for codex in (False, True):
        home, repo, e, entry, _, _ = _story(
            "interrupted-" + str(codex),
            codex=codex,
            prompt=request,
            answer=None if codex else answer,
            investigate=True,
            model="none" if codex else "haiku",
        )
        block = _start(repo, e, codex=not codex).split("\n\n")[0]
        assert block.startswith("Resume ·") and len(block) <= 620, block
        assert "TOOL-OUTPUT-LOCAL-ONLY" not in block and "do-not-print-me" not in block and STEP not in block
        why = nellie("why", e=e, cwd=repo)
        assert "do-not-print-me" not in why and os.path.basename(entry["archive"]) in why
        excerpts = why[len(block) :]
        if codex:
            assert "Archive only" in block and request in block and "No final reply" in block, block
            assert re.search(r"L\d+ U: Fix the webhook", excerpts) and re.search(r"L\d+ T: exec_command", excerpts)
        else:
            assert "open" not in entry["handoff"] and entry["distilled"] == entry["conv_len"]
            assert report in block and re.search(r"L\d+ A: ", excerpts) and report in excerpts
        assert "Dismissed" in nellie("why --dismiss", e=e, cwd=repo)
        assert "Resume ·" not in _start(repo, e)
        assert ledger_rows(home) == (0 if codex else 1)
