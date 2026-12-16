"""A registered session can be interrupted before either Stop or SessionEnd fires."""

import datetime as dt
import json
import os
from pathlib import Path

from harness import env, fresh_home, run_hook, sessions, wait_for


def _source(name, client):
    home, repo = fresh_home("unfinished-" + name)
    repo = os.path.realpath(repo)
    head = Path(repo, ".git", "HEAD")
    head.write_text("ref: refs/heads/joel/retry\n")
    path = Path(home, ".codex/sessions" if client == "codex" else ".claude/projects/retry", "source.jsonl")
    path.parent.mkdir(parents=True)
    path.touch()
    settings = env(home=home, model="none")
    launch = dict(
        session_id="source", cwd=repo, hook_event_name="SessionStart", source="startup", transcript_path=str(path)
    )
    run_hook("start", launch, settings, cwd=repo, wait=False)
    assert wait_for(lambda: str(path) in sessions(home) and Path(home, ".nellie/status.json").exists())

    def put(role, body, *, sid="source", cwd=repo):
        when = dt.datetime.now(dt.timezone.utc).isoformat()
        if client == "codex":
            if not path.stat().st_size:
                meta = dict(id=sid, cwd=cwd, git={"branch": "joel/retry"})
                path.write_text(json.dumps(dict(timestamp=when, type="session_meta", payload=meta)) + "\n")
            payload = dict(type="message", role=role, content=[dict(type="input_text", text=body)])
            row = dict(type="response_item", payload=payload)
        else:
            row = dict(sessionId=sid, gitBranch="joel/retry", cwd=cwd, type=role, message=dict(content=body))
        with path.open("a") as f:
            f.write(json.dumps(dict(row, timestamp=when)) + "\n")

    def ask(**opts):
        prompt = "Pick up where " + ("Codex" if client == "codex" else "Claude Code") + " left off."
        ev = dict(hook_event_name="UserPromptSubmit", prompt=prompt, session_id="receiver", cwd=repo)
        out = run_hook("prompt", ev, dict(settings, **opts), cwd=repo, wait=False)
        return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else ""

    return path, head, put, ask


def test_no_end_of_turn_event_in_either_client():
    for client in ("codex", "claude"):
        path, head, put, ask = _source(client, client)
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
        path, _, put, ask = _source("wrong-" + client, client)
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
