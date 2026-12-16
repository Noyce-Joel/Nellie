"""End-to-end setup, once a process: a temp HOME, fake `claude` scripts, helpers that run hook.sh and the package."""

import errno
import json
import os
import select
import stat
import subprocess
import tempfile
import textwrap
import time

# repo/tests/e2e/harness.py -> repo/nellie, the plugin folder
PLUGIN = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "nellie")
T = tempfile.mkdtemp(prefix="nellie-test.")
os.environ["NELLIE_INCLUDE_PATHS"] = T  # temp folders get no memory; the tests' own folder keeps it
HOME = os.path.join(T, "home")
REPO = os.path.join(T, "repo")
M = os.path.join(HOME, ".nellie")
os.makedirs(HOME)
OK = {
    "is_error": False,
    "structured_output": {
        "ops": [{"op": "add", "type": "open", "text": "ship the plugin"}],
        "session_line": "built the plugin",
        "segment": "Did: built it\nKeywords: plugin",
    },
    "usage": {"input_tokens": 5, "output_tokens": 7},
    "total_cost_usd": 0.001,
}


def fake_claude(name, body):
    p = os.path.join(T, name)
    with open(p, "w") as f:
        f.write("#!/bin/sh\ncat > /dev/null\n" + body)
    os.chmod(p, stat.S_IRWXU)
    return p


GOOD = fake_claude("claude-ok", "printf '%%s' '%s'\n" % json.dumps(OK))
BAD = fake_claude("claude-bad", "echo 'boom' >&2; exit 1\n")


def env(claude=GOOD, home=HOME, **opts):
    settings = os.path.join(home, ".claude", "settings.json")
    if not os.path.exists(settings):  # a new user's settings, unless a test says otherwise
        os.makedirs(os.path.dirname(settings), exist_ok=True)
        with open(settings, "w") as f:
            json.dump({}, f)
    e = {
        "HOME": home,
        "PATH": "/usr/bin:/bin",
        "NELLIE_CLAUDE_BIN": claude,
        "NELLIE_INCLUDE_PATHS": T,
    }  # T is a temp folder
    e.update({"CLAUDE_PLUGIN_OPTION_" + k.upper(): str(v) for k, v in opts.items()})
    return e


def transcript(name, sid, text, age_s=0, repo=REPO):
    p = os.path.join(T, name)
    with open(p, "w") as f:
        for role, t in (("user", text), ("assistant", "ok")):
            f.write(
                json.dumps(
                    {
                        "type": role,
                        "message": {"content": t},
                        "timestamp": "2026-11-06T10:00:00Z",
                        "cwd": repo,
                        "gitBranch": "main",
                        "sessionId": sid,
                    }
                )
                + "\n"
            )
    if age_s:
        os.utime(p, (time.time() - age_s, time.time() - age_s))
    return p


def settle(home, quiet=3):
    """Wait until no Nellie job of this HOME has its lock files open (jobs hold them while they work)."""
    files = [p for p in (os.path.join(home, ".nellie", f) for f in ("lock", "lock.state")) if os.path.exists(p)]
    calm = 0
    for _ in range(300):
        busy = (
            subprocess.run(["/usr/sbin/lsof", "-t"] + files, capture_output=True, text=True).stdout.split()
            if files
            else []
        )
        calm = 0 if busy else calm + 1
        if calm >= quiet:
            return
        time.sleep(0.1)


def run_hook(mode, ev, e, cwd=REPO, wait=True):
    """Run hook.sh as Claude Code would; wait for the detached job by watching the lock-holder finish."""
    status = os.path.join(e["HOME"], ".nellie", "status.json")
    if wait:
        settle(e["HOME"])  # earlier jobs first, so only this one can touch status.json
    before = os.path.getmtime(status) if os.path.exists(status) else 0
    out = subprocess.run(
        ["/bin/sh", os.path.join(PLUGIN, "hook.sh"), mode],
        input=json.dumps(ev),
        capture_output=True,
        text=True,
        cwd=cwd,
        env=e,
        timeout=10,
    )
    assert out.returncode == 0, out.stderr
    for _ in range(100 if wait else 0):
        if os.path.exists(status) and os.path.getmtime(status) > before:
            break
        time.sleep(0.1)
    if wait:
        settle(e["HOME"])
    return out.stdout


def sessions(home=HOME):
    return json.load(open(os.path.join(home, ".nellie", "state.v2.json")))["sessions"]


def nellie(cmd, stdin="", e=None, cwd=REPO):
    return subprocess.run(
        ["/usr/bin/python3", "-I", os.path.join(PLUGIN, "nellie"), *cmd.split()],
        input=stdin,
        capture_output=True,
        text=True,
        cwd=cwd,
        env=e or env(),
        timeout=10,
    ).stdout


def terminal(cmd, e, cwd, width=80, *, code=0):
    """Same entry point with stdout attached to a terminal. Keep stderr separate."""
    master, slave = os.openpty()
    with os.fdopen(master, "rb", buffering=0) as reader, os.fdopen(slave, "wb") as writer:
        with subprocess.Popen(
            ["/usr/bin/python3", "-I", os.path.join(PLUGIN, "nellie"), *cmd.split()],
            cwd=cwd,
            env=dict(e, COLUMNS=str(width)),
            stdout=writer,
        ) as child:
            writer.close()
            out = bytearray()
            while select.select([reader], [], [], 10)[0]:
                try:
                    data = reader.read(4096)
                except OSError as ex:
                    if ex.errno != errno.EIO:  # Linux PTYs signal EOF with EIO
                        raise
                    break
                if not data:
                    break
                out.extend(data)
            else:
                child.kill()
            assert child.wait(timeout=10) == code, out
            return out.decode().replace("\r\n", "\n")


def wait_for(pred, seconds=10):
    for _ in range(int(seconds * 10)):
        try:
            if pred():
                return True
        except (OSError, KeyError, ValueError, TypeError):  # TypeError: registered, its archive not made yet
            pass
        time.sleep(0.1)
    return False


def fresh_home(n):
    home, repo = os.path.join(T, f"home{n}"), os.path.join(T, f"repo{n}")
    os.makedirs(os.path.join(repo, ".git"))
    os.makedirs(home)
    return home, repo


def counting_claude(name, structured=None, result_error=None, bad_marker=None):
    """A fake claude that logs how many copies run at once to T/<name>.conc and sleeps a little."""
    out = (
        {"is_error": True, "result": result_error}
        if result_error
        else {
            "is_error": False,
            "structured_output": structured or OK["structured_output"],
            "usage": {},
            "total_cost_usd": 0,
        }
    )
    run = os.path.join(T, name + ".run")
    os.makedirs(run, exist_ok=True)
    bad = (
        (
            "if grep -q '%s' \"$f\"; then printf '%%s' '%s'; rm -f \"$f\" \"%s/$$\"; exit 0; fi\n"
            % (bad_marker, json.dumps({"is_error": True, "result": "structured output retries exhausted"}), run)
        )
        if bad_marker
        else ""
    )
    p = os.path.join(T, name)
    with open(p, "w") as f:
        f.write(
            "#!/bin/sh\nf=$(mktemp)\ncat > \"$f\"\ntouch '%s'/$$\nls '%s' | wc -l >> '%s.conc'\nsleep 0.5\n%s"
            "rm -f \"$f\" '%s'/$$\nprintf '%%s' '%s'\n" % (run, run, os.path.join(T, name), bad, run, json.dumps(out))
        )
    os.chmod(p, stat.S_IRWXU)
    return p


def stop_ev(sid, t, repo):
    return {
        "session_id": sid,
        "transcript_path": t,
        "cwd": repo,
        "hook_event_name": "Stop",
        "last_assistant_message": "ok",
    }


def hook_sh(mode, ev, e, cwd):
    subprocess.run(
        ["/bin/sh", os.path.join(PLUGIN, "hook.sh"), mode], input=json.dumps(ev), text=True, cwd=cwd, env=e, timeout=20
    )


def ledger_rows(home):
    p = os.path.join(home, ".nellie", "ledger.tsv")
    return open(p).read().count("\n") if os.path.exists(p) else 0


DRIVE = r'''
import json, os, sys, time
sys.path.insert(0, sys.argv[1])
sys.dont_write_bytecode = True
import nellie.archive, nellie.capture, nellie.cli, nellie.config, nellie.disk, nellie.distill, nellie.github, nellie.inject, nellie.jobs, nellie.llm, nellie.memory, nellie.projects, nellie.redact, nellie.rules, nellie.schedule, nellie.transcripts
W = os.path.join(os.environ["HOME"], "work")
os.makedirs(W, exist_ok=True)


def repo(name):
    d = os.path.join(W, name)
    os.makedirs(os.path.join(d, ".git"), exist_ok=True)
    return d


def transcript(name, sid, r, text, age_s=0):
    """Append a user turn and the agent's "ok" to W/name."""
    p = os.path.join(W, name)
    with open(p, "a") as f:
        for role, t in (("user", text), ("assistant", "ok")):
            f.write(json.dumps({"type": role, "message": {"content": t}, "timestamp": "2026-11-06T10:00:00Z", "cwd": r,
                                "gitBranch": "main", "sessionId": sid}) + "\n")
    if age_s:
        os.utime(p, (time.time() - age_s, time.time() - age_s))
    return p


def register(t, sid, r, **kw):
    """What a hook does for transcript t, without the distill: register it, capture its new lines."""
    pd = nellie.projects.project_dir(nellie.projects.repo_root(r))
    os.makedirs(pd, exist_ok=True)
    nellie.capture.capture_session(t, sid, os.path.basename(pd), pd, (), root=nellie.projects.repo_root(r), **kw)
    return pd


def ses(t):
    return nellie.schedule.load()["sessions"][t]


def paused():
    return (nellie.schedule.load().get("pause_until") or 0) > time.time()


def ledger():
    return [l.rstrip("\n").split("\t")[-1] for l in open(nellie.config.LEDGER)] if os.path.exists(nellie.config.LEDGER) else []


def later(seconds):
    """As if `seconds` had passed: every stored pause and back-off ends that much sooner."""
    with nellie.schedule.lock():
        s = nellie.schedule.load()
        for d, k in [(s, "pause_until"), (s, "last_ok"), (s, "housekept")] + [(e, k) for e in s["sessions"].values()
                                                          for k in ("next_attempt", "first_fail_at")] + [
                (x, k) for x in s.get("consolidated", {}).values() for k in ("at", "since", "next")]:
            if d.get(k):
                d[k] -= seconds
        nellie.config.save(nellie.config.STATE2, s)


def cfake(cons, err=None):
    """A fake claude for this HOME: a distill gets no ops; a project consolidation (<consolidate/> in its prompt)
    gets `cons` as its ops, or fails with `err`. Each of those prompts is appended to the returned log; each answer
    has a session_line, which must be ignored."""
    p, log = os.path.join(W, "cfake"), os.path.join(W, "cfake.log")
    ok = {"is_error": False, "structured_output": {"ops": [], "session_line": "worked", "segment": "Did: x"}}
    co = {"is_error": True, "result": err} if err else dict(ok, structured_output={
        "ops": cons, "session_line": "IGNORED-LINE", "segment": ""})
    with open(p, "w") as f:
        f.write("#!/bin/sh\nf=$(mktemp)\ncat > \"$f\"\nif grep -q '<consolidate/>' \"$f\"; then "
                "cat \"$f\" >> '%s'; echo ===== >> '%s'; printf '%%s' '%s'; else printf '%%s' '%s'; fi\nrm -f \"$f\"\n"
                % (log, log, json.dumps(co), json.dumps(ok)))
    os.chmod(p, 0o700)
    os.environ["NELLIE_CLAUDE_BIN"] = p
    return log


def sids():
    """The ledger's session column: a consolidation's is consolidate:<key>."""
    return [l.split("\t")[1] for l in open(nellie.config.LEDGER)] if os.path.exists(nellie.config.LEDGER) else []


def unfiled(r, md):
    """A memory.md whose facts are not filed onto topic pages yet, for repo r; returns its project folder."""
    pd = nellie.projects.project_dir(nellie.projects.repo_root(r))
    os.makedirs(pd, exist_ok=True)
    with open(os.path.join(pd, "memory.md"), "w") as f:
        f.write("# Memory: r\n\n" + md)
    return pd


def inject(pd):
    p = os.path.join(pd, "inject.json")
    return json.load(open(p)) if os.path.exists(p) else {}


def age(p, days):
    os.utime(p, (time.time() - days * 86400,) * 2)


def housekeep():
    with nellie.schedule.lock():
        s = nellie.schedule.load()
        nellie.capture.housekeep(s, time.time())
        nellie.config.save(nellie.config.STATE2, s)
'''


DRIVES = []


def drive(body, claude=GOOD, path="/usr/bin:/bin", **opts):
    """Run `body` with Nellie imported in-process (the helpers above) in a fresh HOME; it prints its result as JSON."""
    home = os.path.join(T, f"drive{len(DRIVES)}")
    DRIVES.append(home)
    os.makedirs(home)
    script = os.path.join(home, "drive.py")
    with open(script, "w") as f:
        f.write(DRIVE + "\n" + textwrap.dedent(body))
    e = dict(env(claude=claude, home=home, **opts), PATH=path)
    r = subprocess.run(["/usr/bin/python3", "-I", script, PLUGIN], capture_output=True, text=True, env=e, timeout=300)
    assert r.returncode == 0 and r.stdout.strip(), r.stderr[-1500:]
    return json.loads(r.stdout.strip().splitlines()[-1])


def picky_claude(name, fail_on, error="structured output retries exhausted"):
    """A fake claude that answers OK, except for prompts holding any of `fail_on`."""
    p, fail = os.path.join(T, name), json.dumps({"is_error": True, "result": error})
    cond = " || ".join("grep -q '%s' \"$f\"" % m for m in fail_on)
    with open(p, "w") as f:
        f.write(
            "#!/bin/sh\nf=$(mktemp)\ncat > \"$f\"\nif %s; then rm -f \"$f\"; printf '%%s' '%s'; exit 0; fi\n"
            "rm -f \"$f\"\nprintf '%%s' '%s'\n" % (cond, fail, json.dumps(OK))
        )
    os.chmod(p, stat.S_IRWXU)
    return p


def recording_claude(name):
    """A fake claude that answers OK and keeps each prompt in T/<name>.prompts/<n>."""
    d = os.path.join(T, name + ".prompts")
    os.makedirs(d, exist_ok=True)
    p = os.path.join(T, name)
    with open(p, "w") as f:
        f.write(
            "#!/bin/sh\nn=$(ls '%s' | wc -l | tr -d ' ')\ncat > '%s'/$n\nprintf '%%s' '%s'\n" % (d, d, json.dumps(OK))
        )
    os.chmod(p, stat.S_IRWXU)
    return p, d
