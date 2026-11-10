"""The model call: `claude -p` on your Claude Code login or provider, or `codex exec` on Codex's."""

import datetime as dt
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile

from nellie import disk, transcripts


def find_claude():
    """The claude binary of the session that started this job, if it can run: CLAUDE_PID's executable (/proc on
    Linux, ps on macOS; never node, for an npm install), or the desktop's CLAUDE_CODE_EXECPATH. Never PATH's
    `claude`, which can be an old install."""
    pid = os.environ.get("CLAUDE_PID")
    if pid:
        try:
            p = (
                os.path.realpath(f"/proc/{pid}/exe")
                if os.path.isdir("/proc")
                else subprocess.run(
                    ["/bin/ps", "-o", "comm=", "-p", pid], capture_output=True, text=True, timeout=5
                ).stdout.strip()
            )
            if os.path.isabs(p) and os.access(p, os.X_OK) and "claude" in p.lower():
                return p
        except (OSError, subprocess.SubprocessError):
            pass
    p = os.environ.get("CLAUDE_CODE_EXECPATH")
    if p and os.access(p, os.X_OK):  # the desktop app moves it on every update; an old session's path can be gone
        return p
    return None


CHILD_PID, CALL_TIMEOUT_S = None, 90  # the running `claude -p`, for a job's deadline handler
DEFAULT_API, SAFE_PATH = "https://api.anthropic.com", "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
# How your own Claude Code reaches a model, and its telemetry opt-outs (env-vars, Bedrock, Vertex, Foundry, gateway
# and network docs); never the session's own plumbing. ANTHROPIC_API_KEY and ANTHROPIC_BASE_URL: provider_env.
FORWARD = re.compile(
    r"ANTHROPIC_(?!API_KEY$|BASE_URL$)\w+|(?:AWS|AZURE|GOOGLE|CLOUDSDK|VERTEX_REGION)_\w+|CLOUD_ML_REGION|"
    r"CLAUDE_CODE_(?:USE|SKIP)_(?:BEDROCK|VERTEX|FOUNDRY|ANTHROPIC_AWS|MANTLE)(?:_AUTH)?|"
    r"CLAUDE_CODE_(?:SKIP_AWS_CRED_CACHE|AWS_CHAIN_RESOLVE_TIMEOUT_MS|CLIENT_CERT|CLIENT_KEY|CLIENT_KEY_PASSPHRASE|"
    r"CERT_STORE|PROXY_RESOLVES_HOSTS|API_KEY_HELPER_TTL_MS|EXTRA_BODY|DISABLE_EXPERIMENTAL_BETAS|"
    r"DISABLE_NONESSENTIAL_TRAFFIC)|DISABLE_TELEMETRY|DISABLE_ERROR_REPORTING|CLAUDE_CONFIG_DIR|API_TIMEOUT_MS|"
    r"NODE_EXTRA_CA_CERTS|NODE_USE_SYSTEM_CA|NODE_TLS_REJECT_UNAUTHORIZED|(?i:https?_proxy|no_proxy)"
)
NO_LOGIN = re.compile(r"(?i)claude -p (?:error|exit \d+): not logged in")  # the CLI's own "Not logged in · Please…"
HELPERS = ("apiKeyHelper", "awsCredentialExport")  # never awsAuthRefresh/gcpAuthRefresh: they open a browser


def provider_env(s):
    """(env, retry): settings.json's `env` under this job's environment (the session's, which wins), allowlisted. A
    gateway gets its key at once; else ANTHROPIC_API_KEY waits for a retry with no Claude login, since claude -p
    would take it over the login you chose (and bill the API)."""
    e = s.get("env") if isinstance(s.get("env"), dict) else {}
    src = dict({k: v for k, v in e.items() if isinstance(v, str)}, **os.environ)
    out = {k: v for k, v in src.items() if FORWARD.fullmatch(k)}
    key = {"ANTHROPIC_API_KEY": src["ANTHROPIC_API_KEY"]} if src.get("ANTHROPIC_API_KEY") else {}
    if src.get("ANTHROPIC_BASE_URL", "").rstrip("/") not in ("", DEFAULT_API):
        return dict(out, ANTHROPIC_BASE_URL=src["ANTHROPIC_BASE_URL"], **key), {}
    return out, key


def child_env(keep, **extra):
    """A model call's environment: this one's names that `keep` passes, `extra`, PATH and NELLIE_CHILD. PATH: so a
    helper (aws, gcloud) or npm claude's node resolves."""
    return dict(
        {k: v for k, v in os.environ.items() if keep(k)},
        **extra,
        NELLIE_CHILD="1",
        PATH=SAFE_PATH + (":" + os.environ["PATH"] if os.environ.get("PATH") else ""),
    )


def call_claude(system, user, schema, claude_bin, model="haiku", effort="low", max_usd=0.05, timeout=None):
    """One isolated headless `claude -p` call (no tools, MCP, settings, hooks or transcript) that reaches the model
    the way your own Claude Code does: your login first, an API key only when there is none. Returns
    (structured_output, full result json)."""
    if not claude_bin:
        raise FileNotFoundError("no claude binary found (CLAUDE_PID, CLAUDE_CODE_EXECPATH or NELLIE_CLAUDE_BIN)")
    s = disk.user_settings()
    fwd, retry = provider_env(s)
    env = child_env(
        lambda k: k in ("HOME", "USER", "LOGNAME", "TMPDIR", "CLAUDE_CODE_OAUTH_TOKEN"),
        **fwd,
        CLAUDE_CODE_DISABLE_AUTO_MEMORY="1",
    )
    cmd = [
        claude_bin,
        "-p",
        "--model",
        model,
        "--effort",
        effort,
        "--tools",
        "",
        "--strict-mcp-config",
        "--setting-sources",
        "",
        "--no-session-persistence",
        "--system-prompt",
        system,
        "--json-schema",
        json.dumps(schema),
        "--output-format",
        "json",
        "--max-budget-usd",
        str(max_usd),
    ]
    helpers = {k: s[k] for k in HELPERS if isinstance(s.get(k), str) and s[k]}
    with tempfile.TemporaryDirectory(prefix="nellie-run.") as cwd:  # 0700
        if helpers:  # in a settings file of their own: --setting-sources "" leaves out every other setting
            with open(os.path.join(cwd, "settings.json"), "w", encoding="utf-8") as f:
                json.dump(helpers, f)
            cmd += ["--settings", os.path.join(cwd, "settings.json")]
        try:
            return _run(cmd, env, user, timeout or CALL_TIMEOUT_S, cwd)
        except RuntimeError as ex:
            if not retry or not NO_LOGIN.match(str(ex)):
                raise
        return _run(cmd, dict(env, **retry), user, timeout or CALL_TIMEOUT_S, cwd)  # no Claude login: the key


def _spawn(cmd, env, user, timeout, cwd, name):
    global CHILD_PID
    p = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=cwd,
        env=env,
        start_new_session=True,
    )  # its own group: a deadline kills all of it
    CHILD_PID = p.pid
    try:
        stdout, stderr = p.communicate(user, timeout=timeout)
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, signal.SIGKILL)
        p.communicate()
        raise subprocess.TimeoutExpired(name, timeout) from None  # not the argv: it holds the prompt
    finally:
        CHILD_PID = None
    return p, stdout, stderr


# What a Codex call may take from the job's environment: where its login is, and how it reaches the network. Never
# OPENAI_API_KEY: the call runs on the login Codex itself uses.
CODEX_FORWARD = re.compile(
    r"CODEX_HOME|CODEX_CA_CERTIFICATE|SSL_CERT_FILE|NODE_EXTRA_CA_CERTS|"
    r"(?i:https?_proxy|no_proxy|all_proxy)"
)
# Tools the call never uses; each one off is less of Codex's own prompt on every call (about 19k tokens -> 10k).
CODEX_OFF = (
    "hooks",
    "plugins",
    "apps",
    "multi_agent",
    "shell_tool",
    "unified_exec",
    "view_image",
    "image_generation",
    "browser_use",
    "computer_use",
    "goals",
    "sleep_tool",
    "tool_suggest",
    "skill_search",
)


def find_codex():
    """The codex binary for background calls: NELLIE_CODEX_BIN, else `codex` on the hook's PATH.
    ponytail: PATH can name another install than the session's; a Codex hook gets no pid or path of its own client."""
    p = os.environ.get("NELLIE_CODEX_BIN") or shutil.which("codex")
    return p if p and os.path.isabs(p) and os.access(p, os.X_OK) else None


def _strict(s):
    """`s` as Codex's --output-schema takes it: every object closed with every property required; a property that
    was optional may be null instead (call_codex drops the nulls again)."""
    if s.get("type") == "array":
        return dict(s, items=_strict(s["items"]))
    if s.get("type") != "object":
        return s
    props = {}
    for k, v in s.get("properties", {}).items():
        v = _strict(v)
        if k not in s.get("required", ()):
            v = dict(v, type=[v["type"], "null"], **({"enum": v["enum"] + [None]} if "enum" in v else {}))
        props[k] = v
    return dict(s, properties=props, required=list(props), additionalProperties=False)


def _no_nulls(o):
    if isinstance(o, dict):
        return {k: _no_nulls(v) for k, v in o.items() if v is not None}
    return [_no_nulls(v) for v in o] if isinstance(o, list) else o


def call_codex(system, user, schema, codex_bin, model="gpt-6-luna", effort="low", timeout=None):
    """One isolated headless `codex exec` call on the login your own Codex uses (ChatGPT, or the key you gave
    `codex login`): no session file, config.toml, hooks, plugins, tools or AGENTS.md, a read-only sandbox, and `system`
    in place of Codex's own instructions. Returns (structured output, {"usage": tokens}); Codex reports no cost."""
    if not codex_bin:
        raise FileNotFoundError("no codex binary found (NELLIE_CODEX_BIN or PATH)")
    env = child_env(lambda k: k in ("HOME", "USER", "LOGNAME", "TMPDIR") or CODEX_FORWARD.fullmatch(k))
    with tempfile.TemporaryDirectory(prefix="nellie-run.") as cwd:  # 0700
        sys_f, schema_f, last = (os.path.join(cwd, n) for n in ("system.md", "schema.json", "last.json"))
        for path, text in ((sys_f, system), (schema_f, json.dumps(_strict(schema)))):
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
        cmd = [
            codex_bin,
            "exec",
            "--ephemeral",
            "--skip-git-repo-check",
            "--ignore-user-config",
            "-s",
            "read-only",
            "-m",
            model,
            "-c",
            f"model_reasoning_effort={json.dumps(effort)}",
            "-c",
            "project_doc_max_bytes=0",
            "-c",
            'web_search="disabled"',
            "-c",
            "model_instructions_file=" + json.dumps(sys_f),
        ]
        for feature in CODEX_OFF:  # -c, not --disable: a name a later Codex drops is a warning, not an error
            cmd += ["-c", f"features.{feature}=false"]
        p, stdout, stderr = _spawn(
            cmd + ["--output-schema", schema_f, "-o", last, "--json", "-"],
            env,
            user,
            timeout or CALL_TIMEOUT_S,
            cwd,
            "codex exec",
        )
        events = [r for r in transcripts.records(stdout.split("\n")) if isinstance(r.get("type"), str)]
        failed = [r for r in events if r["type"] == "turn.failed"]  # an "error" event alone can be a retry that worked
        if p.returncode or failed:
            said = [
                (r.get("error") if isinstance(r.get("error"), dict) else r).get("message")
                for r in events
                if r["type"] in ("error", "turn.failed")
            ]
            raise RuntimeError(f"codex exec exit {p.returncode}: {str(said[-1] if said else stderr or stdout)[:300]}")
        out = disk.load(last, None)
    if not isinstance(out, dict):  # its prose says nothing about the service: never systemic
        raise RuntimeError("codex exec answered without structured output")
    u = next(
        (
            r.get("usage")
            for r in reversed(events)
            if r["type"] == "turn.completed" and isinstance(r.get("usage"), dict)
        ),
        {},
    )
    cached = u.get("cached_input_tokens", 0)
    return _no_nulls(out), {
        "usage": {
            "input_tokens": u.get("input_tokens", 0) - cached,
            "cache_read_input_tokens": cached,
            "output_tokens": u.get("output_tokens", 0),
        }
    }


def _run(cmd, env, user, timeout, cwd):
    p, stdout, stderr = _spawn(cmd, env, user, timeout, cwd, "claude -p")
    try:
        res = json.loads(stdout)
    except ValueError:
        raise RuntimeError(f"claude -p exit {p.returncode}: {(stderr or stdout)[:300]}") from None
    if res.get("is_error"):
        raise RuntimeError(f"claude -p error: {str(res.get('result'))[:300]}")
    if not isinstance(res.get("structured_output"), dict):  # its prose says nothing about the service: never systemic
        raise RuntimeError("claude -p answered without structured output")
    return res["structured_output"], res


def log_call(ledger_path, entry, res, prep, applied, rejected, outcome="ok"):
    u = res.get("usage") or {}
    row = [
        dt.datetime.utcnow().isoformat(timespec="seconds"),
        entry.get("sid") or "",
        0,
        u.get("input_tokens", 0),
        u.get("cache_creation_input_tokens", 0),
        u.get("cache_read_input_tokens", 0),
        u.get("output_tokens", 0),
        res.get("total_cost_usd", 0),
        len(prep["pending"][0]),
        applied,
        rejected,
        outcome,
    ]
    with open(ledger_path, "a") as f:
        f.write("\t".join(map(str, row)) + "\n")
