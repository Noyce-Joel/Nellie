"""What never reaches memory or the model: excluded folders, private text, redaction, child sessions."""

import json
import os
import stat
import sys
import time

from harness import (
    HOME,
    OK,
    PLUGIN,
    M,
    T,
    drive,
    env,
    fresh_home,
    hook_sh,
    recording_claude,
    run_hook,
    sessions,
    settle,
    stop_ev,
    transcript,
    wait_for,
)


def test_the_excerpt_is_redacted_again_before_the_call():
    """Text archived before a redaction rule caught it reaches the model redacted all the same."""
    claude, prompts = recording_claude("claude-reredact")
    out = drive(
        r"""
        r = repo("r")
        real = nellie.redact.redact
        nellie.redact.redact = lambda text, hits=None: text  # archived before today's rules
        t = transcript("t.jsonl", "s1", r, "use wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY for the bucket " * 20, age_s=7200)
        register(t, "s1", r, ended=True)
        nellie.redact.redact = real
        nellie.jobs.run_distills()
        print(json.dumps({"archived": "wJalrXUtnFEMI" in open(ses(t)["archive"]).read()}))
    """,
        claude,
    )
    sent = "".join(open(os.path.join(prompts, f)).read() for f in os.listdir(prompts))
    assert out["archived"] and sent and "wJalrXUtnFEMI" not in sent, ("redacted before the model", out)


def test_live_lines_skip_excluded_sessions_and_redact_branches():
    out = drive(r"""
        r = repo("r")
        sub = os.path.join(r, "client")
        os.makedirs(sub)
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        def tx(name, cwd, branch):
            p = os.path.join(W, name + ".jsonl")
            with open(p, "w") as f:
                f.write(json.dumps({"type": "user", "message": {"content": "WORK " * 100}, "timestamp": now, "cwd": cwd,
                                    "gitBranch": branch, "sessionId": name}) + "\n")
            return p
        a = tx("excl0001", sub, "main")
        pd = nellie.projects.project_dir(nellie.projects.repo_root(r))
        os.makedirs(pd, exist_ok=True)
        nellie.capture.capture_session(a, "excl0001", os.path.basename(pd), pd, (), root=nellie.projects.repo_root(r), start=os.path.realpath(sub))
        os.environ["CLAUDE_PLUGIN_OPTION_EXCLUDE_PATHS"] = sub  # excluded after it was archived
        b = tx("brch0001", r, "hotfix/AKIAIOSFODNN7EXAMPLE-rotate")
        register(b, "brch0001", r)
        ctx = inject(pd)["hookSpecificOutput"]["additionalContext"]
        print(json.dumps({"ctx": ctx, "header": open(ses(b)["archive"]).readline(), "state": open(nellie.config.STATE2).read()}))
    """)
    assert "excl0001" not in out["ctx"] and "brch0001" in out["ctx"], out["ctx"]
    assert "AKIAIOSFODNN7EXAMPLE" not in out["ctx"] + out["header"], (out["header"], out["ctx"])
    assert "AKIAIOSFODNN7EXAMPLE" not in out["state"] and "hotfix/[REDACTED]" in out["state"], "nor on disk"


def test_text_from_a_folder_excluded_later_is_never_sent():
    out = drive(r"""
        log = cfake([])
        r, own = repo("client"), repo("own")
        t = transcript("t.jsonl", "s", r, "CLIENT-WORK " * 200, age_s=3600)
        register(t, "s", r, ended=True)
        unfiled(r, "")
        register(transcript("o.jsonl", "so", own, "my own project work here " * 40, age_s=3600), "so", own, ended=True)
        os.environ["CLAUDE_PLUGIN_OPTION_EXCLUDE_PATHS"] = r  # excluded after its text was archived
        nellie.jobs.run_distills()
        print(json.dumps({"calls": sids(), "distilled": ses(t)["distilled"], "sent": nellie.disk.read(log)}))
    """)
    assert out["distilled"] == 0 and "s" not in out["calls"], out
    assert out["calls"] == ["so"], out
    assert "CLIENT-WORK" not in out["sent"], "only its text"


def test_a_session_started_in_an_excluded_folder_is_never_sent():
    home, repo = fresh_home(42)
    client, sent = os.path.join(repo, "client42"), os.path.join(T, "client42.sent")  # a folder inside a git repo
    os.makedirs(client)
    fake = os.path.join(T, "claude-client42")
    with open(fake, "w") as f:  # notes whether any prompt held the client's text
        f.write(
            '#!/bin/sh\nf=$(mktemp)\ncat > "$f"\ngrep -q CLIENT-SECRET "$f" && touch \'%s\'\nrm -f "$f"\n'
            "printf '%%s' '%s'\n" % (sent, json.dumps(OK))
        )
    os.chmod(fake, stat.S_IRWXU)
    t = os.path.join(T, "t42.jsonl")
    with open(t, "w") as f:  # it starts in the client's folder; the agent then works elsewhere
        for role, cwd, text in (("user", client, "CLIENT-SECRET " * 100), ("assistant", repo, "ok")):
            f.write(
                json.dumps(
                    {
                        "type": role,
                        "message": {"content": text},
                        "timestamp": "2026-11-06T10:00:00Z",
                        "cwd": cwd,
                        "gitBranch": "main",
                        "sessionId": "s42",
                    }
                )
                + "\n"
            )
    hook_sh("stop", stop_ev("s42", t, client), env(claude=fake, home=home), client)
    assert wait_for(lambda: t in sessions(home) and sessions(home)[t]["conv_len"] > 0)
    settle(home)
    os.utime(t, (time.time() - 3600, time.time() - 3600))  # quiet now, so due
    other = transcript("t42b.jsonl", "s42b", "here " * 10, repo=repo)
    run_hook(
        "start",
        {"session_id": "s42b", "transcript_path": other, "cwd": repo, "hook_event_name": "SessionStart"},
        env(claude=fake, home=home, exclude_paths=client),
        cwd=repo,
    )
    assert not os.path.exists(sent), "the client's text was sent after its folder was excluded"


def test_child_and_excluded_do_nothing():
    home, repo = fresh_home("-child")  # its own HOME, and a repo with memory a start would print
    m = os.path.join(home, ".nellie")
    t = transcript("child.jsonl", "child1", "child work " * 40, repo=repo)
    run_hook(
        "end",
        {"session_id": "child1", "transcript_path": t, "cwd": repo, "hook_event_name": "SessionEnd"},
        env(home=home),
        cwd=repo,
    )
    assert "ship the plugin" in run_hook("start", {"cwd": repo}, env(home=home), cwd=repo, wait=False)
    settle(home)
    n = len(os.listdir(m))
    e = env(home=home)
    e["NELLIE_CHILD"] = "1"
    assert run_hook("start", {"cwd": repo}, e, cwd=repo, wait=False) == ""
    ex = os.path.join(T, "secret")
    os.makedirs(ex)
    run_hook(
        "end",
        {"session_id": "x", "transcript_path": "/nonexistent", "cwd": ex, "hook_event_name": "SessionEnd"},
        env(home=home, exclude_paths=f"/elsewhere, {ex}"),
        cwd=ex,
    )
    key = os.path.realpath(ex).lstrip("/").replace("/", "-")
    assert not os.path.exists(os.path.join(m, "projects", key)) and len(os.listdir(m)) >= n


def test_private_never_stored_or_sent():
    """Text in <private>…</private> reaches neither ~/.nellie nor the model; the rest of the prompt does."""
    home, repo = fresh_home(56)
    claude, prompts = recording_claude("claude-private56")
    t = transcript("t56.jsonl", "s56", "KEEP-56 <private>nellie-check-123</private> work " * 40, repo=repo)
    run_hook(
        "end",
        {"session_id": "s56", "transcript_path": t, "cwd": repo, "hook_event_name": "SessionEnd"},
        env(claude=claude, home=home),
        cwd=repo,
    )
    sent = "".join(open(os.path.join(prompts, f)).read() for f in os.listdir(prompts))
    stored = "".join(
        open(os.path.join(d, f), errors="replace").read()
        for d, _, fs in os.walk(os.path.join(home, ".nellie"))
        for f in fs
    )
    assert "KEEP-56" in sent and "KEEP-56" in stored, "the rest is kept and distilled"
    assert "nellie-check-123" not in sent + stored, "never stored or sent"


def test_exclude_paths_ignores_letter_case_where_the_disk_does():
    """On a disk that ignores case, exclude_paths typed in another case still keeps the folder out."""
    sys.path.insert(0, PLUGIN)
    import nellie.archive
    import nellie.capture
    import nellie.cli
    import nellie.config
    import nellie.disk
    import nellie.distill
    import nellie.github
    import nellie.inject
    import nellie.jobs
    import nellie.llm
    import nellie.memory
    import nellie.projects
    import nellie.redact
    import nellie.rules
    import nellie.schedule
    import nellie.transcripts  # noqa: E402

    assert nellie.transcripts.under("/Users/x/Code/Secret/a", ["/users/x/code/secret"]) == nellie.transcripts.CASELESS
    assert nellie.transcripts.under("/Users/x/Code/Secret", ["/Users/x/Code/Secret"]) and not nellie.transcripts.under(
        "/Users/x/Code/Secrets", ["/Users/x/Code/Secret"]
    )
    assert nellie.transcripts.under("/Users/x", ["/"]), "an exclude of / is everything"
    assert (
        nellie.transcripts._own({"cwd": "/Users/x/Code/Secret/a"}, None, ["/users/x/code/secret"])
        != nellie.transcripts.CASELESS
    ), "a turn made inside an excluded folder, by a session started above it"
    assert nellie.transcripts.under("/Users/x/caf\u00e9", ["/Users/x/cafe\u0301"]) == nellie.transcripts.CASELESS, (
        "either Unicode form of a name"
    )
    if not os.path.isdir(PLUGIN.swapcase()):
        return  # a case-sensitive disk: nothing more to check
    ex = os.path.join(T, "Private-Case")
    os.makedirs(ex)
    t = transcript("case.jsonl", "case1", "SECRET " * 100, repo=ex)
    run_hook(
        "end",
        {"session_id": "case1", "transcript_path": t, "cwd": ex, "hook_event_name": "SessionEnd"},
        env(exclude_paths=ex.lower()),
        cwd=ex,
        wait=False,
    )
    settle(HOME)
    assert not os.path.exists(os.path.join(M, "state.v2.json")) or t not in sessions(), "never registered"


def test_exclusion_blocks_top_up_weekly_processing_and_github_checks():
    out = drive(r"""
        log = cfake([])
        r = repo("shop")
        open(os.path.join(r, ".git", "config"), "w").write('[remote "origin"]\nurl = https://github.com/acme/shop.git\n')
        t = transcript("shop.jsonl", "thread", r, "old entry", age_s=3600)
        pd = register(t, "thread", r, ended=True)
        prior = ses(t)["cap_offset"]
        transcript("shop.jsonl", "thread", r, "new entry", age_s=3600)
        unfiled(r, "## Decisions\n- [d1] 2026-11-01 · private fact\n## Open work\n- [o2] 2026-11-01 · Agent: Check shop PR #99\n")
        gh = os.path.join(W, "gh")
        open(gh, "w").write("#!/bin/sh\necho called >> '" + gh + ".calls'\n")
        os.chmod(gh, 0o700)
        os.environ["NELLIE_GH_BIN"] = gh
        os.environ["CLAUDE_PLUGIN_OPTION_EXCLUDE_PATHS"] = r
        nellie.jobs.run_distills()
        assert ses(t)["cap_offset"] == prior and ses(t)["distilled"] == 0
        assert not os.path.exists(log) and not os.path.exists(gh + ".calls") and not sids()
        del os.environ["CLAUDE_PLUGIN_OPTION_EXCLUDE_PATHS"]
        nellie.jobs.run_distills()
        print(json.dumps({"gh": os.path.exists(gh + ".calls"), "calls": sids(), "sent": nellie.disk.read(log)}))
    """)
    assert out["gh"] and "private fact" in out["sent"] and "thread" in out["calls"], out


def test_exclusion_between_preparation_and_call_or_commit_is_respected():
    out = drive(r"""
        r = repo("moving")
        t = transcript("t.jsonl", "thread", r, "text waiting " * 80, age_s=3600)
        pd = register(t, "thread", r, ended=True)
        real = nellie.distill.prepare
        calls = []
        def exclude():
            with open(os.path.join(nellie.config.M, "options.json"), "w") as f:
                json.dump({"exclude_paths": [r]}, f)
        def prepare(*a, **kw):
            result = real(*a, **kw)
            exclude()
            return result
        def call(*a, **kw):
            calls.append("sent")
            exclude()
            return {"ops": [{"op":"add","type":"open","text":"never commit"}]}, {}
        nellie.distill.prepare, nellie.distill.call = prepare, call
        nellie.jobs.run_distills()
        assert not calls
        os.unlink(os.path.join(nellie.config.M, "options.json"))
        nellie.distill.prepare = real
        nellie.jobs.run_distills()
        print(json.dumps({"calls": calls, "distilled": ses(t)["distilled"], "file": os.path.exists(os.path.join(pd, "memory.md"))}))
    """)
    assert out == {"calls": ["sent"], "distilled": 0, "file": False}, out
