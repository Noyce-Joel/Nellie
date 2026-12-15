"""Codex sessions: capture, distill through codex, failures, and the Codex manifest."""

import json
import os
import stat
import subprocess
import time

from harness import BAD, OK, PLUGIN, T, env, fresh_home, run_hook, sessions, transcript, wait_for


def codex_log(name, sid, text, repo):
    """A Codex session log, as `transcript` is a Claude Code one: setup records, one prompt, one answer."""

    def msg(role, t):
        return (
            "response_item",
            {
                "type": "message",
                "role": role,
                "content": [{"type": "output_text" if role == "assistant" else "input_text", "text": t}],
            },
        )

    p = os.path.join(T, name)
    with open(p, "w") as f:
        for type_, payload in (
            ("session_meta", {"id": sid, "cwd": repo, "git": {"branch": "main"}}),
            msg("developer", "You are Codex."),
            msg("user", "<environment_context>\n  <cwd>%s</cwd>\n</environment_context>" % repo),
            msg("user", text),
            msg("assistant", "ok"),
        ):
            f.write(
                json.dumps({"timestamp": "2026-11-10T15:00:00.000Z", "ordinal": 0, "type": type_, "payload": payload})
                + "\n"
            )
    return p


def fake_codex(name, turn_failed=None):
    """Stand-in for `codex exec`: appends its argv to <name>.calls, answers OK's memory edit where -o says."""
    p = os.path.join(T, name)
    with open(p, "w") as f:
        f.write(
            "#!/usr/bin/python3 -I\nimport json, sys\na = sys.argv\nsys.stdin.read()\n"
            "open(%r, 'a').write(json.dumps(a) + '\\n')\n" % (p + ".calls")
        )
        if turn_failed:
            f.write("print(json.dumps({'type': 'turn.failed', 'error': {'message': %r}}))\nsys.exit(1)\n" % turn_failed)
        else:
            f.write("open(a[a.index('-o') + 1], 'w').write(%r)\n" % json.dumps(OK["structured_output"]))
            f.write("print(json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 9, 'output_tokens': 7}}))\n")
    os.chmod(p, stat.S_IRWXU)
    return p


def test_a_codex_session_is_captured_distilled_through_codex_and_injected():
    """The same hooks, run by Codex: its session log is archived, distilled by `codex exec` (never claude) with the
    model in ~/.nellie/options.json, and the next Codex session gets the digest. A Claude Code session in the same
    repo still goes through claude, into the same memory."""
    home, repo = fresh_home("codex1")
    codex = fake_codex("codex-ok")
    e = dict(env(claude=BAD, home=home), NELLIE_CODEX_BIN=codex)  # BAD: a claude call would fail the distill
    os.makedirs(os.path.join(home, ".nellie"))
    with open(os.path.join(home, ".nellie", "options.json"), "w") as f:
        json.dump({"codex_model": "gpt-test-model"}, f)
    log = codex_log("rollout-2026-11-10T15-00-00-cx1.jsonl", "cx1", "build the Nellie plugin for Codex " * 30, repo)
    ev = {
        "session_id": "cx1",
        "transcript_path": log,
        "cwd": repo,
        "model": "gpt-6-astra",
        "permission_mode": "default",
    }
    assert run_hook("start", dict(ev, hook_event_name="SessionStart", source="startup"), e, cwd=repo) == "", (
        "no memory yet"
    )
    out = subprocess.run(
        ["/bin/sh", os.path.join(PLUGIN, "hook.sh"), "stop"],
        capture_output=True,
        text=True,
        cwd=repo,
        env=e,
        timeout=10,
        input=json.dumps(dict(ev, hook_event_name="Stop", last_assistant_message="ok")),
    )
    assert out.returncode == 0 and out.stdout == "", "Codex takes only JSON or nothing from a Stop hook"
    assert wait_for(lambda: sessions(home)[log]["cap_offset"] == os.path.getsize(log)), "captured"
    s = sessions(home)[log]
    arch = open(s["archive"]).read()
    assert s["client"] == "codex" and "U: build the Nellie plugin for Codex" in arch and "\nA: ok\n" in arch
    assert "environment_context" not in arch and "You are Codex" not in arch and s["distilled"] == 0
    run_hook("end", dict(ev, hook_event_name="SessionEnd", reason="other"), e, cwd=repo)
    s, st = sessions(home)[log], json.load(open(os.path.join(home, ".nellie", "state.v2.json")))
    pdir = os.path.join(home, ".nellie", "projects", s["key"])
    assert s["ended"] and s["distilled"] == s["conv_len"] > 0 and not s["last_error"], s
    assert "ship the plugin" in open(os.path.join(pdir, "memory.md")).read() and st["codex_bin"] == codex
    calls = [json.loads(x) for x in open(codex + ".calls")]
    assert len(calls) == 1 and calls[0][1] == "exec" and calls[0][calls[0].index("-m") + 1] == "gpt-test-model", calls
    row = open(os.path.join(home, ".nellie", "ledger.tsv")).read().rstrip("\n").split("\t")
    assert len(row) == 12 and row[1] == "cx1" and row[3] == "9" and row[7] == "0" and row[-1] == "ok", row

    # the next Codex session in this repo starts with the digest, as hookSpecificOutput.additionalContext
    log2 = codex_log("rollout-2026-11-10T16-00-00-cx2.jsonl", "cx2", "carry on", repo)
    out = run_hook(
        "start",
        {
            "session_id": "cx2",
            "transcript_path": log2,
            "cwd": repo,
            "hook_event_name": "SessionStart",
            "source": "startup",
        },
        e,
        cwd=repo,
    )
    hso = json.loads(out)["hookSpecificOutput"]
    assert hso["hookEventName"] == "SessionStart" and "ship the plugin" in hso["additionalContext"], out

    # a Claude Code session here: through claude, not codex; no client tag; the one memory
    t = transcript("t-mixed.jsonl", "cl1", "now from Claude Code " * 40, repo=repo)
    run_hook(
        "end",
        {"session_id": "cl1", "transcript_path": t, "cwd": repo, "hook_event_name": "SessionEnd"},
        dict(env(home=home), NELLIE_CODEX_BIN=fake_codex("codex-unused", "must not be called")),
        cwd=repo,
    )
    s = sessions(home)[t]
    assert "client" not in s and s["distilled"] == s["conv_len"] > 0 and not s["last_error"], s
    assert not os.path.exists(os.path.join(T, "codex-unused.calls")) and len(open(codex + ".calls").readlines()) == 1, (
        "cx1's distill, through the client that started it"
    )
    assert open(os.path.join(home, ".nellie", "ledger.tsv")).read().count("\n") == 2


def test_codex_failures_pause_or_wait_like_claudes():
    """Codex's usage limit pauses every call with no strike; a Codex session with no codex binary waits on its own,
    and Claude Code's sessions are not paused for it."""
    home, repo = fresh_home("codex2")
    limit = fake_codex("codex-limit", "You've hit your usage limit. Upgrade to Pro or try again at 9:41 PM.")
    log = codex_log("rollout-2026-11-10T17-00-00-cx3.jsonl", "cx3", "work that must wait " * 40, repo)
    ev = {"session_id": "cx3", "transcript_path": log, "cwd": repo, "hook_event_name": "SessionEnd"}
    run_hook("end", ev, dict(env(home=home), NELLIE_CODEX_BIN=limit), cwd=repo)
    st = json.load(open(os.path.join(home, ".nellie", "state.v2.json")))
    s = st["sessions"][log]
    assert st["pause_until"] > time.time() and not s.get("fails") and s["distilled"] == 0, (st.get("pause_until"), s)
    assert "usage limit" in s["last_error"] and "work that must wait" in open(s["archive"]).read()
    msg = json.load(open(os.path.join(home, ".nellie", "projects", s["key"], "inject.json")))["systemMessage"]
    assert "model calls paused until" in msg and "turns are still saved" in msg, msg

    home, repo = fresh_home("codex3")
    log = codex_log("rollout-2026-11-10T18-00-00-cx4.jsonl", "cx4", "no codex anywhere " * 40, repo)
    run_hook(
        "end", dict(ev, session_id="cx4", transcript_path=log, cwd=repo), env(home=home), cwd=repo
    )  # PATH: no codex
    st = json.load(open(os.path.join(home, ".nellie", "state.v2.json")))
    s = st["sessions"][log]
    assert "no codex binary" in s["last_error"] and not st.get("pause_until") and s["next_attempt"] > time.time(), s
    assert s["distilled"] == 0 and open(os.path.join(home, ".nellie", "ledger.tsv")).read() == "", "no call was made"
    t = transcript("t-after-codex.jsonl", "cl2", "Claude Code still distills " * 40, repo=repo)
    run_hook(
        "end",
        {"session_id": "cl2", "transcript_path": t, "cwd": repo, "hook_event_name": "SessionEnd"},
        env(home=home),
        cwd=repo,
    )
    s = sessions(home)[t]
    assert s["distilled"] == s["conv_len"] > 0, s


def test_codex_manifest_and_hooks_file():
    """Codex's manifest names its own hooks file: the four events hook.sh serves there, none that can block a turn
    (`|| true`), no PreToolUse (Codex's sandbox allows reads), SessionEnd within Codex's 3 s limit."""
    m = json.load(open(os.path.join(PLUGIN, ".codex-plugin", "plugin.json")))
    assert (
        m["name"] == "nellie"
        and m["version"] == json.load(open(os.path.join(PLUGIN, ".claude-plugin", "plugin.json")))["version"]
    )
    hooks = json.load(open(os.path.join(PLUGIN, m["hooks"])))["hooks"]
    assert sorted(hooks) == ["SessionEnd", "SessionStart", "Stop", "UserPromptSubmit"], sorted(hooks)
    for event, mode in (
        ("SessionStart", "start"),
        ("Stop", "stop"),
        ("SessionEnd", "end"),
        ("UserPromptSubmit", "prompt"),
    ):
        (h,) = hooks[event][0]["hooks"]
        assert h["command"] == '/bin/sh "${PLUGIN_ROOT}/hook.sh" %s || true' % mode and h["timeout"] <= (
            3 if mode == "end" else 5
        ), h


def test_empty_first_read_and_parallel_codex_threads():
    home, repo = fresh_home("codex-prefix")
    ids = ("01abcd88-08ac-7000-8000-111111111111", "01abcd88-3eac-7000-8000-222222222222")
    entries = []
    for sid, word in zip(ids, ("alpha", "beta")):
        name = "rollout-" + sid + ".jsonl"
        log = os.path.join(T, name)
        open(log, "w").close()
        ev = {"session_id": sid, "transcript_path": log, "cwd": repo}
        e = env(home=home, model="none")
        run_hook("start", dict(ev, hook_event_name="SessionStart"), e, cwd=repo)
        assert sessions(home)[log]["cap_offset"] == 0
        codex_log(name, sid, word, repo)
        run_hook("end", dict(ev, hook_event_name="SessionEnd"), e, cwd=repo)
        entries.append(sessions(home)[log])
    a, b = entries
    assert a["client"] == b["client"] == "codex" and a["archive"] != b["archive"]
    assert "alpha" in open(a["archive"]).read() and "beta" not in open(a["archive"]).read()
    assert "beta" in open(b["archive"]).read() and "alpha" not in open(b["archive"]).read()
