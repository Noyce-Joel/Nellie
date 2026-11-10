"""The model call: claude -p's environment, flags and timeout, and Codex from session log to call."""

import contextlib
import json
import os
import stat
import tempfile

from support import FAKE_KEY, capture, rec, write_transcript

from nellie import archive, distill, llm, transcripts


def test_call_claude_kills_the_whole_child_group_on_timeout():
    import subprocess as sp
    import time as _t

    d = tempfile.mkdtemp()
    fake = os.path.join(d, "claude")
    with open(fake, "w") as f:
        f.write("#!/bin/sh\ncat > /dev/null\nsleep 30 &\necho $! > '%s/grandchild'\nsleep 30\n" % d)
    os.chmod(fake, stat.S_IRWXU)
    t0 = _t.time()
    try:
        llm.call_claude("s", "u", {}, fake, timeout=1)
        raise AssertionError("should time out")
    except sp.TimeoutExpired:
        pass
    assert _t.time() - t0 < 5 and llm.CHILD_PID is None
    _t.sleep(0.2)
    gc = int(open(os.path.join(d, "grandchild")).read())
    try:
        os.kill(gc, 0)
        raise AssertionError("the model call's whole process group must be gone")
    except ProcessLookupError:
        pass


@contextlib.contextmanager
def clean_env(**kv):
    """This process inherits the desktop session's environment (its base URL, dozens of CLAUDE_CODE_* names): drop
    everything provider-ish, point HOME at an empty folder (no settings.json), set kv; all restored after."""
    saved = dict(os.environ)
    for k in list(os.environ):
        if llm.FORWARD.fullmatch(k) or k in ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_OAUTH_TOKEN"):
            del os.environ[k]
    os.environ.update(dict({"HOME": tempfile.mkdtemp()}, **kv))
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(saved)


def env_claude(d, no_login=False, error=None):
    """A fake `claude -p`: call n keeps its environment in d/env.n, its arguments in d/argv.n and a copy of its
    --settings file in d/settings.n, then answers OK or `error`. With no_login it answers as claude -p does with no
    credentials (exit 1), unless ANTHROPIC_API_KEY is set."""
    p, ok = os.path.join(d, "claude"), json.dumps({"is_error": False, "structured_output": {"ok": "yes"}})
    with open(p, "w") as f:
        f.write(
            "#!/bin/sh\nn=$(ls '%s' | grep -c '^env\\.')\nenv > '%s/env.'$n\nprintf '%%s\\n' \"$@\" > '%s/argv.'$n\n"
            'cat > /dev/null\nprev=\nfor a in "$@"; do [ "$prev" = --settings ] && cp "$a" \'%s/settings.\'$n; '
            "prev=$a; done\n" % (d, d, d, d)
        )
        if no_login:
            f.write(
                "[ -n \"$ANTHROPIC_API_KEY\" ] || { printf '%%s' '%s'; exit 1; }\n"
                % json.dumps({"is_error": True, "result": "Not logged in · Please run /login"})
            )
        f.write("printf '%%s' '%s'\n" % (json.dumps({"is_error": True, "result": error}) if error else ok))
    os.chmod(p, stat.S_IRWXU)
    return p


def child_env(d, n=0):
    """Call n's environment, without what /bin/sh adds."""
    e = dict(x.split("=", 1) for x in open(os.path.join(d, f"env.{n}")).read().splitlines())
    return {k: v for k, v in e.items() if k not in ("PWD", "SHLVL", "_", "OLDPWD")}


def child_argv(d, n=0):
    return open(os.path.join(d, f"argv.{n}")).read().split("\n")[:-1]


def spawns(d):
    return sum(f.startswith("env.") for f in os.listdir(d))


def test_call_env_default():
    """No provider in sight: the child gets the keys it always got, PATH starts with the fixed prefix, and every flag
    that keeps the call isolated is there."""
    d = tempfile.mkdtemp()
    with clean_env(CLAUDE_CODE_OAUTH_TOKEN="oauth-test", CLAUDE_CODE_SESSION_ID="x"):
        llm.call_claude("s", "u", {}, env_claude(d))
        want = {
            k: os.environ[k]
            for k in ("HOME", "USER", "LOGNAME", "TMPDIR", "CLAUDE_CODE_OAUTH_TOKEN")
            if k in os.environ
        }
    e, argv = child_env(d), child_argv(d)
    assert e.pop("PATH").startswith("/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"), "the fixed prefix first"
    assert e == dict(want, NELLIE_CHILD="1", CLAUDE_CODE_DISABLE_AUTO_MEMORY="1"), sorted(e)
    for flag in (
        ["--tools", ""],
        ["--strict-mcp-config"],
        ["--setting-sources", ""],
        ["--no-session-persistence"],
        ["--max-budget-usd", "0.05"],
    ):
        assert argv[argv.index(flag[0]) : argv.index(flag[0]) + len(flag)] == flag, (flag, argv)
    assert "--settings" not in argv and spawns(d) == 1, argv


def test_call_env_providers():
    """Bedrock, Vertex, Foundry, proxy, CA and telemetry opt-out settings reach the call; the session's own plumbing
    and other secrets don't."""
    d = tempfile.mkdtemp()
    fwd = {
        "CLAUDE_CODE_USE_BEDROCK": "1",
        "AWS_REGION": "us-east-1",
        "AWS_PROFILE": "p",
        "CLAUDE_CODE_USE_VERTEX": "1",
        "ANTHROPIC_VERTEX_PROJECT_ID": "v",
        "VERTEX_REGION_CLAUDE_HAIKU_4_5": "r",
        "CLAUDE_CODE_USE_FOUNDRY": "1",
        "ANTHROPIC_DEFAULT_HAIKU_MODEL": "h",
        "AZURE_TENANT_ID": "t",
        "HTTPS_PROXY": "http://proxy.test:8080",
        "https_proxy": "http://proxy.test:8080",
        "NO_PROXY": "localhost",
        "NODE_EXTRA_CA_CERTS": "/ca.pem",
        "NODE_USE_SYSTEM_CA": "1",
        "DISABLE_TELEMETRY": "1",
        "DISABLE_ERROR_REPORTING": "1",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "CLAUDE_CONFIG_DIR": tempfile.mkdtemp(),
    }
    with clean_env(CLAUDE_CODE_SESSION_ID="x", CLAUDE_CODE_MESSAGING_TOKEN="x", SOME_SECRET="x", **fwd):
        llm.call_claude("s", "u", {}, env_claude(d))
    e = child_env(d)
    assert all(e.get(k) == v for k, v in fwd.items()), sorted(e)
    assert not {"CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_MESSAGING_TOKEN", "SOME_SECRET"} & set(e), sorted(e)


def test_call_env_gateway():
    """A gateway (any base URL but Anthropic's) gets everything at once: the URL, its token, headers and the key."""
    d = tempfile.mkdtemp()
    gw = {
        "ANTHROPIC_BASE_URL": "https://llm.example.test",
        "ANTHROPIC_AUTH_TOKEN": "t",
        "ANTHROPIC_API_KEY": "k",
        "ANTHROPIC_CUSTOM_HEADERS": "X-Team: a",
    }
    with clean_env(**gw):
        llm.call_claude("s", "u", {}, env_claude(d, no_login=True))
    assert all(child_env(d).get(k) == v for k, v in gw.items()) and spawns(d) == 1, sorted(child_env(d))


def test_call_default_base_url_dropped():
    """The desktop app sets Anthropic's own URL in every session: that is no gateway, and the key waits."""
    d = tempfile.mkdtemp()
    with clean_env(ANTHROPIC_BASE_URL="https://api.anthropic.com/", ANTHROPIC_API_KEY="k"):
        llm.call_claude("s", "u", {}, env_claude(d))
    assert not {"ANTHROPIC_BASE_URL", "ANTHROPIC_API_KEY"} & set(child_env(d)) and spawns(d) == 1, sorted(child_env(d))


def test_call_login_first_then_key():
    """With ANTHROPIC_API_KEY set, the Claude login goes first (claude -p would take the key: API billing); the key
    goes only when there is no login, in the same logical call."""
    d = tempfile.mkdtemp()
    with clean_env(ANTHROPIC_API_KEY="k"):
        out, _ = llm.call_claude("s", "u", {}, env_claude(d, no_login=True))
    assert out == {"ok": "yes"} and spawns(d) == 2, spawns(d)
    assert "ANTHROPIC_API_KEY" not in child_env(d, 0) and child_env(d, 1)["ANTHROPIC_API_KEY"] == "k"


def test_call_no_retry_other_auth_errors():
    """An expired token, a rejected key or a failing apiKeyHelper is no missing login, and with no key there is
    nothing to retry with: one call each, and it raises (the job pauses)."""
    for err, key, no_login in (
        ('API Error: 401 {"message":"OAuth token has expired"}', "k", False),
        ("Invalid API key · Please run /login", "k", False),
        (None, None, True),
        ("apiKeyHelper failed: you are not logged in to your vault", "k", False),
    ):
        d = tempfile.mkdtemp()
        with clean_env(**({"ANTHROPIC_API_KEY": key} if key else {})):
            try:
                llm.call_claude("s", "u", {}, env_claude(d, no_login, err))
                raise AssertionError("must raise")
            except RuntimeError as ex:
                assert (err or "Not logged in")[:12] in str(ex), str(ex)
        assert spawns(d) == 1, (err, spawns(d))


def test_call_settings_env_and_helpers():
    """settings.json's env reaches the call, filtered, under the session's own; apiKeyHelper and awsCredentialExport
    go in a --settings file of their own (never awsAuthRefresh, which opens a browser, or hooks), gone afterwards."""
    d, cfg = tempfile.mkdtemp(), tempfile.mkdtemp()
    with open(os.path.join(cfg, "settings.json"), "w") as f:
        json.dump(
            {
                "env": {"CLAUDE_CODE_USE_VERTEX": "1", "CLOUD_ML_REGION": "us-east5", "FOO": "bar"},
                "apiKeyHelper": "echo k",
                "awsCredentialExport": "echo c",
                "awsAuthRefresh": "aws sso login",
                "hooks": {"Stop": []},
            },
            f,
        )
    with clean_env(CLAUDE_CONFIG_DIR=cfg, CLOUD_ML_REGION="europe-west1"):
        llm.call_claude("s", "u", {}, env_claude(d))
    e, argv = child_env(d), child_argv(d)
    assert e["CLAUDE_CODE_USE_VERTEX"] == "1" and e["CLOUD_ML_REGION"] == "europe-west1" and "FOO" not in e, sorted(e)
    assert json.load(open(os.path.join(d, "settings.0"))) == {"apiKeyHelper": "echo k", "awsCredentialExport": "echo c"}
    assert not os.path.exists(argv[argv.index("--settings") + 1]), "the settings file goes with the call"


def crec(type_, payload, ts="2026-11-10T15:00:00.000Z"):
    return json.dumps({"timestamp": ts, "ordinal": 0, "type": type_, "payload": payload})


def cmsg(role, *texts, ts="2026-11-10T15:00:01.000Z"):
    kind = "output_text" if role == "assistant" else "input_text"
    return crec(
        "response_item", {"type": "message", "role": role, "content": [{"type": kind, "text": t} for t in texts]}, ts
    )


def codex_log(d, extra=()):
    """A Codex session log as codex-cli 0.167 writes it: setup records, one prompt, two tool calls, the answer."""
    lines = [
        crec(
            "session_meta",
            {
                "id": "cx1",
                "session_id": "cx1",
                "cwd": "/repo",
                "git": {"branch": "alex/codex"},
                "base_instructions": {"text": "You are Codex " * 50},
                "cli_version": "0.167.0",
            },
        ),
        crec("event_msg", {"type": "task_started", "turn_id": "t1"}),
        cmsg("developer", "<permissions instructions>read only</permissions instructions>"),
        cmsg(
            "user",
            "# AGENTS.md instructions\n\n<INSTRUCTIONS>\nnever push\n</INSTRUCTIONS>",
            "<environment_context>\n  <cwd>/repo</cwd>\n</environment_context>",
        ),
        crec("turn_context", {"cwd": "/repo/sub", "model": "gpt-6-astra"}),
        cmsg("user", "use SQLite for the cache, my key is " + FAKE_KEY),
        crec("response_item", {"type": "reasoning", "encrypted_content": "gAAAA", "summary": []}),
        crec(
            "response_item",
            {
                "type": "custom_tool_call",
                "name": "exec",
                "call_id": "c1",
                "input": 'text(await tools.exec_command({cmd:"ls cache"}))',
            },
        ),
        crec(
            "response_item",
            {
                "type": "custom_tool_call_output",
                "call_id": "c1",
                "output": [
                    {"type": "input_text", "text": "Script completed\nOutput:\n"},
                    {"type": "input_text", "text": "cache.py"},
                ],
            },
        ),
        crec(
            "response_item",
            {"type": "function_call", "name": "spawn_agent", "call_id": "c2", "arguments": '{"task_name":"docs"}'},
        ),
        crec(
            "response_item", {"type": "function_call_output", "call_id": "c2", "output": '{"task_name":"/root/docs"}'}
        ),
        crec("compacted", {"message": "", "replacement_history": [{"type": "message", "role": "user"}]}),
        crec("response_item", {"type": "message", "role": "assistant", "content": "not a list"}),  # malformed: dropped
        cmsg("assistant", "Switched cache.py to sqlite3.", ts="2026-11-10T15:00:09.000Z"),
        crec("event_msg", {"type": "task_complete", "last_agent_message": "Switched cache.py to sqlite3."}),
        *extra,
    ]
    return write_transcript(os.path.join(d, "rollout-2026-11-10T15-00-00-cx1.jsonl"), lines)


def test_a_codex_session_log_is_archived_like_a_transcript():
    """Prompts, the agent's messages, tool calls and outputs come out as the same U:/A:/T:/R: entries, redacted;
    Codex's setup text, developer messages, reasoning, events and compaction markers don't; cwd and branch are found."""
    d = tempfile.mkdtemp()
    log = codex_log(d)
    assert (
        transcripts.client_of(log) == "codex"
        and transcripts.client_of(write_transcript(os.path.join(d, "t.jsonl"), [rec("user", "hi")])) == "claude"
    )
    assert transcripts.client_of(os.path.join(d, "missing")) == "claude"
    entry = archive.new_entry("cx1", "k")
    assert capture(entry, log, os.path.join(d, "sessions"))
    conv = archive.split_archive(open(entry["archive"]).read())[2]
    assert conv == (
        "U: use SQLite for the cache, my key is [REDACTED]\n"
        'T: exec text(await tools.exec_command({cmd:"ls cache"}))\n'
        "R: Script completed Output: cache.py\n"
        'T: spawn_agent {"task_name":"docs"}\n'
        'R: {"task_name":"/root/docs"}\n'
        "A: Switched cache.py to sqlite3.\n"
    ), conv
    assert entry["cwd"] == entry["last_cwd"] == "/repo/sub" and entry["branch"] == "alex/codex", entry
    assert entry["started"] == "2026-11-10T15:00:00.000Z" and entry["last_activity"] == "2026-11-10T15:00:09.000Z"
    assert "branch alex/codex · cx1" in open(entry["archive"]).readline()
    assert (
        archive.pending_text(entry)[0].count("\n") == 3 and "R: " not in archive.pending_text(entry)[0]
    )  # the model sees no output
    # the final message is in the log: a Stop capture need not wait; one that isn't there yet is waited for
    assert archive.wait_for_final(log, "Switched cache.py to sqlite3.", timeout=0.5) is True
    assert archive.wait_for_final(log, "A later answer.", timeout=0.3) is False
    # a prompt that only looks like a tagged block's start is yours, and kept
    codex_log(d, [cmsg("user", "<div> is the wrong tag here")])
    capture(entry, log, os.path.join(d, "sessions"))
    assert "U: <div> is the wrong tag here" in open(entry["archive"]).read()


def fake_codex(d, structured, events=(), code=0):
    """Stand-in for `codex exec`: saves its argv, environment, stdin and the files it was pointed at to d/call.json,
    writes `structured` where -o says, prints `events` as --json lines."""
    p = os.path.join(d, "codex")
    with open(p, "w") as f:
        f.write(
            "#!/usr/bin/python3 -I\nimport json, os, sys\na = sys.argv\n"
            "ins = json.loads(next(x for x in a if x.startswith('model_instructions_file=')).split('=', 1)[1])\n"
            "json.dump({'argv': a, 'env': dict(os.environ), 'stdin': sys.stdin.read(), 'cwd': os.getcwd(),\n"
            "           'system': open(ins).read(), 'schema': json.load(open(a[a.index('--output-schema') + 1]))},\n"
            "          open(%r, 'w'))\n" % os.path.join(d, "call.json")
        )
        if structured is not None:
            f.write("open(a[a.index('-o') + 1], 'w').write(%r)\n" % json.dumps(structured))
        f.write("print(%r)\nsys.exit(%d)\n" % ("\n".join(json.dumps(e) for e in events), code))
    os.chmod(p, stat.S_IRWXU)
    return p


DONE = {"type": "turn.completed", "usage": {"input_tokens": 100, "cached_input_tokens": 60, "output_tokens": 7}}


def test_call_codex_is_isolated_and_returns_what_call_claude_does():
    d = tempfile.mkdtemp()
    answer = {
        "segment": "Did: x",
        "session_line": "did x",
        "ops": [{"op": "add", "id": None, "type": "decision", "text": "use SQLite", "quote": None, "topic": "cache"}],
    }
    fake = fake_codex(
        d, answer, [{"type": "thread.started"}, {"type": "error", "message": "Reconnecting... 1/5"}, DONE]
    )
    with clean_env(CODEX_HOME="/x/codex", OPENAI_API_KEY="sk-not-forwarded", HTTPS_PROXY="http://p:1", CLAUDE_PID="1"):
        out, res = llm.call_codex("SYSTEM TEXT", "USER TEXT", distill.SCHEMA, fake, "gpt-6-luna")
    assert out["ops"] == [{"op": "add", "type": "decision", "text": "use SQLite", "topic": "cache"}], (
        "nulls are dropped"
    )
    assert res == {"usage": {"input_tokens": 40, "cache_read_input_tokens": 60, "output_tokens": 7}}, res
    call = json.load(open(os.path.join(d, "call.json")))
    a, e = call["argv"], call["env"]
    assert a[1] == "exec" and a[-1] == "-" and call["stdin"] == "USER TEXT" and call["system"] == "SYSTEM TEXT"
    for flag in (
        "--ephemeral",
        "--ignore-user-config",
        "--skip-git-repo-check",
        "--json",
        "features.hooks=false",
        "features.plugins=false",
        "project_doc_max_bytes=0",
        'model_reasoning_effort="low"',
    ):
        assert flag in a, flag
    assert a[a.index("-s") + 1] == "read-only" and a[a.index("-m") + 1] == "gpt-6-luna"
    assert "--dangerously-bypass-hook-trust" not in a and "--disable" not in a
    assert e["NELLIE_CHILD"] == "1" and e["CODEX_HOME"] == "/x/codex" and e["HTTPS_PROXY"] == "http://p:1"
    assert "OPENAI_API_KEY" not in e and not [k for k in e if k.startswith("CLAUDE")], sorted(e)
    assert not os.path.exists(call["cwd"]), "its folder (prompt, schema, answer) goes with the call"

    def closed(s):  # what Codex's structured output demands of every object
        if s.get("type") == "object":
            assert s["additionalProperties"] is False and set(s["required"]) == set(s["properties"]), s
            for v in s["properties"].values():
                closed(v)
        elif s.get("type") == "array":
            closed(s["items"])

    closed(call["schema"])
    op = call["schema"]["properties"]["ops"]["items"]["properties"]
    assert op["op"]["type"] == "string" and op["type"] == {
        "type": ["string", "null"],
        "enum": ["open", "decision", "gotcha", "rule", None],
    }
    assert "additionalProperties" not in distill.SCHEMA, "the schema claude -p gets is unchanged"


def test_call_codex_failures():
    """A failed turn raises with Codex's own message (the pause rules read it); so does an answer with no JSON, and a
    missing binary; a hung call is killed."""
    import subprocess as sp

    for events, code, structured, want in (
        (
            [
                {"type": "error", "message": "Reconnecting... 5/5"},
                {"type": "turn.failed", "error": {"message": "unexpected status 401 Unauthorized: Missing bearer"}},
            ],
            1,
            None,
            "exit 1: unexpected status 401",
        ),
        ([{"type": "turn.failed", "error": {"message": "You've hit your usage limit."}}], 1, None, "usage limit"),
        ([], 2, None, "codex exec exit 2"),
        ([DONE], 0, None, "without structured output"),
        ([DONE], 0, ["not", "an", "object"], "without structured output"),
    ):
        d = tempfile.mkdtemp()
        try:
            llm.call_codex("s", "u", distill.SCHEMA, fake_codex(d, structured, events, code))
            raise AssertionError("must raise")
        except RuntimeError as ex:
            assert want in str(ex), str(ex)
    try:
        llm.call_codex("s", "u", distill.SCHEMA, None)
        raise AssertionError("must raise")
    except FileNotFoundError:
        pass
    d = tempfile.mkdtemp()
    slow = os.path.join(d, "codex")
    with open(slow, "w") as f:
        f.write("#!/bin/sh\nsleep 30\n")
    os.chmod(slow, stat.S_IRWXU)
    try:
        llm.call_codex("s", "u", distill.SCHEMA, slow, timeout=1)
        raise AssertionError("should time out")
    except sp.TimeoutExpired as ex:
        assert ex.cmd == "codex exec" and llm.CHILD_PID is None


def test_a_codex_session_is_distilled_through_codex():
    """call() routes on the snapshot's client: the same prompt and system text, Codex's binary and model."""
    d = tempfile.mkdtemp()
    entry = archive.new_entry("cx1", "k")
    capture(entry, codex_log(d), os.path.join(d, "sessions"))
    mp = os.path.join(d, "memory.md")
    prep = dict(distill.prepare(entry, mp, "/repo"), client="codex")
    fake = fake_codex(
        d,
        {
            "ops": [{"op": "add", "type": "open", "text": "use SQLite for the cache"}],
            "session_line": "moved the cache to SQLite",
            "segment": "Did: sqlite",
        },
        [DONE],
    )
    out, res = distill.call(prep, fake, "gpt-6-luna")
    call = json.load(open(os.path.join(d, "call.json")))
    assert call["system"] == distill.SYSTEM_PROMPT and "U: use SQLite for the cache" in call["stdin"]
    assert FAKE_KEY not in call["stdin"] and 'branch="alex/codex"' in call["stdin"]
    assert distill.commit(entry, mp, out, prep["snap_md"], prep["pending"], "/repo", prep["pages"])[0] == 1
    assert "use SQLite for the cache" in open(mp).read() and entry["distilled"] == entry["conv_len"]
    llm.log_call(os.path.join(d, "ledger.tsv"), entry, res, prep, 1, 0)
    row = open(os.path.join(d, "ledger.tsv")).read().split("\t")
    assert row[3:8] == ["40", "0", "60", "7", "0"], row  # tokens; Codex reports no cost
