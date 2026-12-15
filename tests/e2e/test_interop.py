"""Integration of deferred rendering, full thread identity and the current checkout's handoff."""

import datetime as dt
import json
import os
from pathlib import Path

from harness import env, fresh_home, ledger_rows, nellie, run_hook, sessions


def test_an_immediate_switch_uses_the_right_pending_turn_and_rechecks_exclusions():
    home, root = fresh_home("switch")
    root = os.path.realpath(root)
    Path(root, ".git", "HEAD").write_text("ref: refs/heads/retry\n")
    target = Path(root, "handler.py")
    target.write_text("pass\n")
    e = env(home=home, daily_call_cap=0)
    now = dt.datetime.now(dt.timezone.utc)
    archives = []
    for n, case in enumerate(("duplicate", "timeout")):
        sid = f"0193faf5-000{n}-7aa1-85e6-f893d036dc2f"
        path = Path(home, f"{sid}.jsonl")
        stamp = (now - dt.timedelta(minutes=2 - n)).isoformat()
        rows = [
            ("session_meta", dict(id=sid, cwd=root, git={"branch": "retry"})),
            ("response_item", dict(type="message", role="user", content=[{"text": "Investigate handler.py."}])),
            (
                "response_item",
                dict(
                    type="message", role="assistant", content=[{"text": f"Next: Rerun the {case} test for handler.py."}]
                ),
            ),
        ]
        path.write_text("".join(json.dumps(dict(timestamp=stamp, type=t, payload=p)) + "\n" for t, p in rows))
        ev = dict(hook_event_name="SessionEnd", cwd=root, session_id=sid, transcript_path=str(path))
        nellie("capture --sync", json.dumps(ev), e=e, cwd=root)
        archives.append(Path(sessions(home)[str(path)]["archive"]))
        path.unlink()  # the host can remove the transcript as soon as the synchronous hook returns
    assert archives[0] != archives[1]
    assert "duplicate" not in archives[1].read_text()
    target.write_text("print('updated')\n")
    start = dict(hook_event_name="SessionStart", cwd=root, session_id="claude-next", source="startup")
    output = run_hook("start", start, e, cwd=root)
    ctx = json.loads(output)["hookSpecificOutput"]["additionalContext"]
    assert "Resume · retry · Codex" in ctx and "timeout test" in ctx and "duplicate test" not in ctx, ctx
    # Hiding the selected thread's redundant card must leave the other thread's live pointer visible.
    recent = ctx.split("Recent sessions")[-1]
    assert archives[0].name in recent and archives[1].name not in recent, ctx
    assert "handler.py touched" in ctx and "Summary pending" in ctx, ctx
    assert "timeout test" in nellie("why", e=e, cwd=root)
    assert "timeout test" not in (archives[1].parent.parent / "inject.json").read_text()
    Path(home, ".nellie", "options.json").write_text(json.dumps({"exclude_paths": [root]}))
    assert not run_hook("start", start, e, cwd=root, wait=False)
    assert "timeout test" not in nellie("why", e=e, cwd=root)
    assert ledger_rows(home) == 0
