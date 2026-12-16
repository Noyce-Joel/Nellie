"""A failed test in a Codex rollout is enough to resume. No model or agent summary."""

import datetime as dt
import json
import os
from pathlib import Path

from harness import T, env, fresh_home, nellie, run_hook, sessions, wait_for


def test_codex_exec_output_is_traceable_to_the_unmodified_redacted_archive():
    home, repo = fresh_home("exec")
    repo = os.path.realpath(repo)
    Path(repo, ".git", "HEAD").write_text("ref: refs/heads/retry\n")
    e = env(home=home, model="none")
    log = Path(T, "rollout-exec.jsonl")
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    sid = "custom-exec"
    call = 'const r = await tools.exec_command({cmd: "npm test"}); text(r.output)'
    result = [
        {"type": "input_text", "text": "Script completed\nWall time: 0.2 seconds\nOutput:\n"},
        {"type": "input_text", "text": "LOCAL-LOG <private>hide me</private>\nTests: 1 failed, 3 passed"},
    ]
    pytest = 'text(await tools.exec_command({cmd:"pytest test_x.py"}))\n'
    envelope = [
        {"type": "input_text", "text": "Script completed\nWall time 0.1 seconds\nOutput:\n"},
        {
            "type": "input_text",
            "text": '{"chunk_id":"a02ac3","wall_time_seconds":0.000009791,"exit_code":1,'
            '"original_token_count":10,"output":"1 failed, 2 passed\\n"}',
        },
    ]
    events = [
        ("session_meta", dict(id=sid, cwd=repo, git={"branch": "retry"})),
        ("response_item", dict(type="message", role="user", content=[{"type": "input_text", "text": "Verify."}])),
        ("response_item", dict(type="custom_tool_call", name="exec", call_id="run-python", input=pytest)),
        ("response_item", dict(type="custom_tool_call", name="exec", call_id="run-tests", input=call)),
        ("response_item", dict(type="custom_tool_call_output", call_id="run-tests", output=result)),
        ("response_item", dict(type="custom_tool_call_output", call_id="run-python", output=envelope)),
    ]
    log.write_text("".join(json.dumps(dict(timestamp=now, type=k, payload=v)) + "\n" for k, v in events))
    end = dict(hook_event_name="SessionEnd", session_id=sid, transcript_path=str(log), cwd=repo)
    run_hook("end", end, e, cwd=repo, wait=False)
    assert wait_for(lambda: sessions(home)[str(log)]["ended"])
    entry = sessions(home)[str(log)]
    archived = Path(entry["archive"]).read_text()
    assert "T: exec " + call in archived and "T: exec " + pytest in archived
    assert (
        "R: Script completed Wall time: 0.2 seconds Output: LOCAL-LOG [private] Tests: 1 failed, 3 passed" in archived
    )
    assert "hide me" not in archived and "run-tests" not in json.dumps(entry["handoff"])
    start = dict(hook_event_name="SessionStart", session_id="claude", source="startup", cwd=repo)
    output = run_hook("start", start, e, cwd=repo, wait=False)
    context = json.loads(output)["hookSpecificOutput"]["additionalContext"]
    assert "Test output [T/R] · npm test → 1 failed, 3 passed" in context, context
    assert "Test output [T/R] · pytest test_x.py → 1 failed, 2 passed, exit 1" in context, context
    assert "LOCAL-LOG" not in context and "tools.exec_command" not in context
    event = dict(start, hook_event_name="UserPromptSubmit", prompt="Pick up where Codex left off")
    out = run_hook("prompt", event, e, cwd=repo, wait=False)
    pickup = json.loads(out)["hookSpecificOutput"]["additionalContext"]
    assert "Verify." in pickup and "npm test → 1 failed, 3 passed" in pickup, pickup
    assert "LOCAL-LOG" not in pickup and "tools.exec_command" not in pickup and "hide me" not in pickup
    assert len(pickup) <= 620
    why = nellie("why", e=e, cwd=repo)
    assert "T: exec " + call in why and "LOCAL-LOG [private]" in why and "hide me" not in why, why
    assert "T: exec " + pytest.strip() in why and "a02ac3" in why and "a02ac3" not in context, why
