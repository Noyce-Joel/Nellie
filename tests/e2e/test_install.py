"""What the install gives a session: hooks.json, finding claude, an API key, warnings without Python or the CLT."""

import json
import os
import stat
import subprocess

from harness import OK, PLUGIN, T, drive, env, fake_claude, fresh_home, ledger_rows, run_hook, sessions, transcript


def no_python_hook(name, xcode_select):
    """hook.sh on a machine where python3 can't run: every python3 path points nowhere, and xcode-select is
    `xcode_select` (a fake for a Mac without the developer tools, a missing path for Linux)."""
    p = os.path.join(T, name)
    with open(os.path.join(PLUGIN, "hook.sh")) as f, open(p, "w") as g:
        g.write(
            f.read().replace("/usr/bin/python3", T + "/none/python3").replace("/usr/bin/xcode-select", xcode_select)
        )
    return p


def test_hooks_json_registers_stop_and_never_blocks():
    cfg = json.load(open(os.path.join(PLUGIN, "hooks", "hooks.json")))["hooks"]
    assert set(cfg) == {"SessionStart", "Stop", "SessionEnd", "PreToolUse", "UserPromptSubmit"}, cfg
    gates = {g["matcher"]: g["hooks"][0]["if"] for g in cfg["PreToolUse"] if "allow" in g["hooks"][0]["command"]}
    assert gates == {"Read": "Read(~/.nellie/**)"}, ("the Read allow hook starts only for reads of memory", gates)
    # every Bash call: the gate rules first (sh only when there are none), then the read approval for ~/.nellie
    assert [g["hooks"][0].get("if") for g in cfg["PreToolUse"] if g["matcher"] == "Bash"] == [None]
    for event, groups in cfg.items():
        for h in (h for g in groups for h in g["hooks"]):
            assert h["command"].endswith("|| true") and h["timeout"] >= 5, (event, h)


def test_help_and_an_unknown_command_print_usage_not_a_traceback():
    for arg, rc in (("--help", 0), ("bogus", 2)):
        p = subprocess.run(
            ["/usr/bin/python3", "-I", os.path.join(PLUGIN, "nellie"), arg], capture_output=True, text=True, env=env()
        )
        assert (p.returncode, p.stdout.startswith("usage: nellie"), p.stderr) == (rc, True, ""), (arg, p)


def test_the_distiller_never_falls_back_to_claude_on_path():
    bindir = os.path.join(T, "path-bin")
    os.makedirs(bindir, exist_ok=True)
    trap = os.path.join(bindir, "claude")
    with open(trap, "w") as f:  # an old install on PATH must never be run
        f.write("#!/bin/sh\ncat > /dev/null\ntouch '%s.ran'\nprintf '%%s' '%s'\n" % (trap, json.dumps(OK)))
    os.chmod(trap, stat.S_IRWXU)
    out = drive(
        r"""
        r = repo("r")
        t = transcript("t.jsonl", "s", r, "WORK " * 200, age_s=3600)
        register(t, "s", r, ended=True)
        nellie.jobs.run_distills()
        print(json.dumps({"paused": paused(), "fails": ses(t)["fails"], "calls": ledger()}))
    """,
        claude="",
        path=bindir + ":/usr/bin:/bin",
    )
    assert not os.path.exists(trap + ".ran"), "PATH's claude was run"
    assert not out["paused"] and out["fails"] == 0 and out["calls"] == [], (
        "the text waits for a session's binary",
        out,
    )


def test_a_stale_claude_path_never_replaces_a_working_one():
    out = drive(r"""
        r = repo("r")
        os.environ["CLAUDE_CODE_EXECPATH"] = os.environ.pop("NELLIE_CLAUDE_BIN")  # a session of the current app
        t1 = transcript("t1.jsonl", "s1", r, "NEW-APP " * 200)
        register(t1, "s1", r, claude=nellie.llm.find_claude())
        os.environ["CLAUDE_CODE_EXECPATH"] = "/Applications/Old.app/claude"  # a session started before an update
        t2 = transcript("t2.jsonl", "s2", r, "OLD-APP " * 200, age_s=3600)
        register(t2, "s2", r, ended=True, claude=nellie.llm.find_claude())
        nellie.jobs.run_distills()
        print(json.dumps({"paused": paused(), "done": ses(t2)["distilled"] == ses(t2)["conv_len"] > 0}))
    """)
    assert not out["paused"] and out["done"], out


def test_a_process_that_is_not_claude_is_never_taken_for_it():
    out = drive(r"""
        os.environ["CLAUDE_PID"] = str(os.getpid())  # e.g. node, for an npm install
        os.environ.pop("CLAUDE_CODE_EXECPATH", None)
        print(json.dumps({"found": nellie.llm.find_claude()}))
    """)
    assert out["found"] is None, out


def test_start_warns_without_python():
    """Linux without /usr/bin/python3: SessionStart says why memory isn't updated; the other hooks stay silent."""
    home, repo = fresh_home(54)
    sh = no_python_hook("hook54.sh", T + "/none/xcode-select")
    outs = {
        m: subprocess.run(
            ["/bin/sh", sh, m],
            input=json.dumps({"cwd": repo}),
            capture_output=True,
            text=True,
            cwd=repo,
            env=env(home=home),
            timeout=10,
        )
        for m in ("start", "stop", "end", "allow")
    }
    assert all(o.returncode == 0 and o.stderr == "" for o in outs.values()), outs
    assert "Python 3.9" in json.loads(outs["start"].stdout)["systemMessage"], outs["start"].stdout
    assert outs["stop"].stdout == outs["end"].stdout == outs["allow"].stdout == "", outs
    assert os.listdir(os.path.join(home, ".nellie")) == [], "no job, no status.json, python3 never ran"


def test_start_warns_without_clt_keeps_digest():
    """A Mac without the developer tools: python3 would offer to install them after every turn, so it never runs.
    SessionStart prints one JSON object: the digest you had, if any, plus why memory isn't updated."""
    home, repo = fresh_home(55)
    sh = no_python_hook("hook55.sh", fake_claude("xcode-select55", "echo '%s'\n" % T))  # a developer dir, no python3
    pdir = os.path.join(home, ".nellie", "projects", os.path.realpath(repo).lstrip("/").replace("/", "-"))
    digest = {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": 'D55 100% "q" \\ %s\nend'}}
    for d in (None, digest, dict(digest, systemMessage="nellie: an earlier warning. Run nellie status.")):
        if d:
            os.makedirs(pdir, exist_ok=True)
            with open(os.path.join(pdir, "inject.json"), "w") as f:
                f.write(json.dumps(d))  # one line, systemMessage last, as warn() writes it
        out = subprocess.run(
            ["/bin/sh", sh, "start"],
            input="{}",
            capture_output=True,
            text=True,
            cwd=repo,
            env=env(home=home),
            timeout=10,
        )
        got = json.loads(out.stdout)
        assert out.returncode == 0 and "xcode-select --install" in got["systemMessage"], out
        assert got.get("hookSpecificOutput") == (d or {}).get("hookSpecificOutput"), got
    assert not os.path.exists(os.path.join(home, ".nellie", "nellie.log")), "python3 never ran"


def test_api_key_fallback_end_to_end():
    """No Claude login, ANTHROPIC_API_KEY in the environment: the distill takes the key on a second try, as one call."""
    home, repo = fresh_home(53)
    nologin = json.dumps({"is_error": True, "result": "Not logged in · Please run /login"})  # claude -p, exit 1
    claude = fake_claude(
        "claude-nologin53",
        "[ -n \"$ANTHROPIC_API_KEY\" ] || { printf '%%s' '%s'; exit 1; }\n"
        "printf '%%s' '%s'\n" % (nologin, json.dumps(OK)),
    )
    t = transcript("t53.jsonl", "s53", "distill this on the API key " * 40, repo=repo)
    run_hook(
        "end",
        {"session_id": "s53", "transcript_path": t, "cwd": repo, "hook_event_name": "SessionEnd"},
        dict(env(claude=claude, home=home), ANTHROPIC_API_KEY="test-not-real"),
        cwd=repo,
    )
    s, pdir = (
        sessions(home)[t],
        os.path.join(home, ".nellie", "projects", os.path.realpath(repo).lstrip("/").replace("/", "-")),
    )
    assert s["distilled"] == s["conv_len"] > 0 and not s.get("fails") and ledger_rows(home) == 1, (s, ledger_rows(home))
    assert "systemMessage" not in json.load(open(os.path.join(pdir, "inject.json"))), "no pause, no warning"
