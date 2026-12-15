"""The SessionStart digest: live lines, warnings, hand edits that stick, PR and commit state."""

import json
import os
import subprocess
import time

from harness import (
    OK,
    PLUGIN,
    counting_claude,
    drive,
    env,
    fake_claude,
    fresh_home,
    nellie,
    run_hook,
    sessions,
    settle,
    transcript,
)


def test_a_capture_puts_a_live_line_in_the_digest():
    """A session's new text is in its repo's digest as soon as it is captured, as a live line without its
    prompts; once distilled, the line is its summary. A session that just ended is live while its text waits: after
    /clear, the next session's digest is printed before that text is distilled."""
    out = drive(r"""
        r = repo("r")
        t = os.path.join(W, "live.jsonl")
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        with open(t, "w") as f:
            for role, text in (("user", "PROMPT-TEXT " * 60), ("assistant", "ok")):
                f.write(json.dumps({"type": role, "message": {"content": text}, "timestamp": now, "cwd": r,
                                    "gitBranch": "main", "sessionId": "live-1"}) + "\n")
        for sid, ended, idle in (("ended-1", True, 0), ("idle-3h", False, 3 * 3600)):  # live while it waits; not live
            tx = os.path.join(W, sid + ".jsonl")
            with open(tx, "w") as f:
                f.write(json.dumps({"type": "user", "message": {"content": "OTHER " * 100}, "timestamp": now, "cwd": r,
                                    "gitBranch": "main", "sessionId": sid}) + "\n")
            os.utime(tx, (time.time() - idle,) * 2)
            register(tx, sid, r, ended=ended)
        pd = register(t, "live-1", r)
        before = inject(pd).get("hookSpecificOutput", {}).get("additionalContext", "")
        os.utime(t, (time.time() - 3600, time.time() - 3600))  # idle, so due; active in the last 2 h, so live
        nellie.jobs.run_distills()
        print(json.dumps({"before": before, "after": inject(pd)["hookSpecificOutput"]["additionalContext"]}))
    """)
    live = [x for x in out["before"].splitlines() if "[live-1]" in x]
    assert len(live) == 1 and "active" in live[0] and "chars since its last summary" in live[0], out["before"]
    assert out["before"].count("since its last summary") == 2 and "[ended-1]: active" in out["before"], (
        "a session that just ended is live while its text waits; a long-idle one isn't",
        out["before"],
    )
    assert "PROMPT-TEXT" not in out["before"], "never prompt text"
    assert "[live-1]: built the plugin" in out["after"] and "since its last summary" not in out["after"], out["after"]


def test_sync_capture_leaves_rendering_to_the_job_or_the_next_start():
    """An immediate restart gets the live line even if the host deletes the transcript and the job never runs."""
    home, repo = fresh_home("immediate")
    e = env(home=home)
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    for sid in ("cold", "warm"):
        t = os.path.join(home, sid + ".jsonl")
        with open(t, "w") as f:
            f.write(
                json.dumps(dict(type="user", message=dict(content="TAIL-TEXT"), timestamp=now, cwd=repo, sessionId=sid))
                + "\n"
            )
        event = dict(session_id=sid, transcript_path=t, cwd=repo, hook_event_name="SessionEnd")
        nellie("capture --sync", json.dumps(event), e, cwd=repo)
        entry = sessions(home)[t]
        assert entry["ended"] and entry["cap_offset"] == os.path.getsize(t) and entry["conv_len"] > entry["distilled"]
        assert open(entry["archive"]).read().count("TAIL-TEXT") == 1
        assert os.path.exists(os.path.join(home, ".nellie", "pending.stamp"))
        os.remove(t)
        project = os.path.join(home, ".nellie", "projects", entry["key"])
        if sid == "cold":
            assert not any(
                os.path.exists(os.path.join(project, x)) for x in ("inject.json", "recall.tsv", "recall.json")
            )
        else:
            assert "[warm]" not in open(os.path.join(project, "inject.json")).read()
        output = run_hook("start", {"hook_event_name": "SessionStart", "cwd": repo}, e, cwd=repo)
        ctx = json.loads(output)["hookSpecificOutput"]["additionalContext"]
        assert f"[{sid}]: active" in ctx and os.path.basename(entry["archive"]) in ctx and "TAIL-TEXT" not in ctx, ctx
        assert not os.path.exists(os.path.join(project, ".needs-render"))
        assert os.path.exists(os.path.join(project, "recall.tsv"))


def test_deferred_render_publishes_a_warning_for_unreadable_memory():
    out = drive(r"""
        import signal
        r = repo("r")
        pd = register(transcript("t.jsonl", "s", r, "TURN"), "s", r, ended=True, defer_render=True)
        marker = nellie.inject.render_marker(pd)
        assert os.path.isfile(marker)
        with open(os.path.join(pd, "memory.md"), "wb") as f:
            f.write(b"\xff")
        os.chdir(r)
        nellie.cli.render()
        signal.alarm(0)
        print(json.dumps({"warning": inject(pd)["systemMessage"], "pending": os.path.exists(marker)}))
    """)
    assert "can't be read" in out["warning"] and not out["pending"], out


def test_retry_rewrites_the_digest():
    home, repo = fresh_home(41)
    limit = counting_claude("claude-limit41", result_error=f"Claude AI usage limit reached|{int(time.time()) + 7200}")
    t = transcript("t41.jsonl", "s41", "LIMITED " * 200, repo=repo)
    run_hook(
        "end",
        {"session_id": "s41", "transcript_path": t, "cwd": repo, "hook_event_name": "SessionEnd"},
        env(claude=limit, home=home),
        cwd=repo,
    )
    inject = os.path.join(
        home, ".nellie", "projects", os.path.realpath(repo).lstrip("/").replace("/", "-"), "inject.json"
    )
    assert "paused" in json.load(open(inject))["systemMessage"]
    nellie("retry", e=env(home=home), cwd=repo)
    assert "paused" not in (json.load(open(inject)).get("systemMessage", "") if os.path.exists(inject) else ""), (
        "the next SessionStart isn't told calls are paused"
    )


def test_topic_pages_through_the_jobs():
    """The job sends the matching page, so an op on its fact applies, and the digest lists the page."""
    fake = fake_claude(
        "claude-topics",
        "printf '%%s' '%s'\n"
        % json.dumps(
            dict(
                OK,
                structured_output={
                    "ops": [
                        {"op": "update", "id": "d1", "text": "auth uses flock, not pid files", "topic": "auth"},
                        {"op": "add", "type": "gotcha", "text": "auth tokens expire hourly", "topic": "auth"},
                    ],
                    "session_line": "auth work",
                    "segment": "Did: auth lock\nKeywords: flock, lockfile",
                },
            )
        ),
    )
    out = drive(
        r"""
        r = repo("t")
        pd = nellie.projects.project_dir(nellie.projects.repo_root(r))
        os.makedirs(os.path.join(pd, "topics"))
        with open(os.path.join(pd, "topics", "auth.md"), "w") as f:
            f.write("# auth\n\n## Decisions\n- [d1] 2026-11-01 · auth uses a pid file lock\n")
        register(transcript("t.jsonl", "st", r, "the auth lock uses flock " * 40, age_s=3600), "st", r, ended=True)
        nellie.jobs.run_distills()
        print(json.dumps({"page": open(os.path.join(pd, "topics", "auth.md")).read(), "ledger": ledger(),
                          "files": sorted(os.listdir(pd)), "ctx": inject(pd)["hookSpecificOutput"]["additionalContext"]}))
    """,
        fake,
    )
    assert "- [d1] 2026-11-06 · auth uses flock, not pid files\n" in out["page"], out
    assert "## Gotchas\n- [g2] 2026-11-06 · auth tokens expire hourly\n" in out["page"], out
    assert "cards.tsv" not in out["files"] and "index.md" not in out["files"], ("nothing reads them", out["files"])
    assert "Topics (topics/<slug>.md)\n- auth (2)" in out["ctx"] and out["ledger"] == ["ok"], out["ctx"]


def test_a_capture_that_fails_says_so_in_the_digest():
    out = drive(r"""
        r = repo("r")
        pd = register(transcript("t1.jsonl", "s1", r, "FIRST " * 200), "s1", r)
        sd = os.path.join(pd, "sessions")
        os.chmod(sd, 0o500)  # a new archive can't be written there
        t2 = transcript("t2.jsonl", "s2", r, "SECOND " * 200)
        try:
            register(t2, "s2", r)
            raised = False
        except PermissionError:
            raised = True
        bad = inject(pd).get("systemMessage", "")
        os.chmod(sd, 0o700)
        register(t2, "s2", r)  # fixed: the next capture saves the turn and the warning goes
        print(json.dumps({"raised": raised, "bad": bad, "good": inject(pd).get("systemMessage", ""),
                          "saved": ses(t2)["conv_len"] > 0}))
    """)
    assert out["raised"] and "turns aren't saved" in out["bad"] and "PermissionError" in out["bad"], out
    assert out["saved"] and "aren't saved" not in out["good"], out


def test_the_digest_rechecks_pr_and_commit_state():
    """Fix 1: a digest line naming a PR that merged or closed, or an "unpushed" commit now on a remote, says so; the
    answer is cached in gh.json; at most 3 gh/git runs a render, none in SessionEnd's --sync capture."""
    out = drive(r"""
        import io, signal
        def gitrepo(top, name, url):
            d = os.path.join(W, top, name)
            os.makedirs(os.path.join(d, ".git"), exist_ok=True)
            open(os.path.join(d, ".git", "config"), "w").write(f'[core]\n\tbare = false\n[remote "origin"]\n\turl = {url}\n')
            return d
        mf, log = os.path.join(W, "mf"), os.path.join(W, "bin.log")
        lp = gitrepo("mf", "webapp", "git@github.com:acme/webapp.git")
        gitrepo("mf", "machine-learning", "https://github.com/acme/machine-learning")
        la, ea = gitrepo("ed", "learning-app", "git@github.com:acme/learning-app"), gitrepo("ed", "electron-app", "x")
        for name, body in (("gh", 'case "$3" in 1|20) printf \'{"state":"MERGED","mergedAt":"2026-11-10T09:00:00Z"}\';; '
                           '2) printf \'{"state":"CLOSED","closedAt":"2026-11-10T09:00:00Z"}\';; 3|5) printf \'{"state":"OPEN"}\';; '
                           '9) echo "GraphQL: Could not resolve to a PullRequest with the number of 9." >&2; exit 1;; '
                           '*) echo boom >&2; exit 1;; esac'), ("git", 'echo "  origin/main"')):
            p = os.path.join(W, name)
            open(p, "w").write(f'#!/bin/sh\necho "{name} $*" >> {log}\n{body}\n')
            os.chmod(p, 0o700)
            os.environ["NELLIE_" + name.upper() + "_BIN"] = p
        calls = lambda: open(log).read().splitlines() if os.path.exists(log) else []
        r = {}
        s = nellie.github.pr_status(mf, {}, 3)
        r["refs"] = [s("webapp #1 then ML PR #2, and #3"), s("webapp PR #5"), s("fixed #4")]  # 4th: over the cap
        r["first"] = calls()
        s = nellie.github.pr_status(mf, {}, 3)
        r["cached"] = [s("webapp #1"), s("ML #3"), s("fixed #4"), len(calls())]  # bare #4: no repo, no "PR"
        cache = json.load(open(nellie.config.GH))
        cache["acme/machine-learning#3"][2] -= 1801
        open(nellie.config.GH, "w").write(json.dumps(cache))
        s = nellie.github.pr_status(mf, {}, 3)
        r["stale"] = [s("ML #3"), s("webapp PR #9"), len(calls())]
        s = nellie.github.pr_status(mf, {}, 3)
        r["gone"] = [s("webapp PR #9"), s("webapp #8, webapp #20"), len(calls()), "acme/webapp#8" in open(nellie.config.GH).read()]
        r["nospawn"] = [nellie.github.pr_status(mf, {})("webapp #1 and #21"), len(calls())]
        r["push"] = [nellie.github.pr_status(mf, {}, 3)("committed abc1234 on main, unpushed"), calls()[-1]]
        five = {str(i): {"last_cwd": la if i else ea} for i in range(6)}
        r["dflt"] = [nellie.github.pr_status(os.path.join(W, "ed"), five, 3)("PR #20 opened"),
                     nellie.github.pr_status(mf, {"a": {"last_cwd": lp}, "b": {"last_cwd": os.path.join(mf, "machine-learning")}}, 3)("PR #22"),
                     nellie.github.pr_status(mf, {}, 3)("PR #20 (webapp, alex/x) open")]
        os.environ["NELLIE_GH_BIN"] = "/nonexistent"
        r["nogh"] = [nellie.github.pr_status(mf, {}, 3)("webapp #23"), nellie.github.pr_status(mf, {}, 3)("webapp #1")]
        os.environ["NELLIE_GH_BIN"] = os.path.join(W, "gh")
        pd = unfiled(lp, "## Open work\n- [o1] 2026-11-06 · webapp PR #1 opened, not merged\n")
        t = transcript("lp.jsonl", "lp-1", lp, "hello " * 50)
        n = len(calls())
        sys.stdin = io.StringIO(json.dumps({"session_id": "lp-1", "transcript_path": t, "cwd": lp, "hook_event_name": "SessionEnd"}))
        nellie.cli.capture_cmd(sync=True)
        signal.alarm(0)
        r["sync"] = [len(calls()) - n, not inject(pd)]
        os.chdir(lp)
        nellie.cli.render()
        signal.alarm(0)
        r["render"] = [len(calls()) - n, "#1 merged 2026-11-10" in inject(pd)["hookSpecificOutput"]["additionalContext"]]
        print(json.dumps(r))
    """)
    assert out["refs"] == [" (#1 merged 2026-11-10) (#2 closed unmerged)", "", ""], out["refs"]
    assert [x.split()[3:6] for x in out["first"]] == [
        ["1", "-R", "acme/webapp"],
        ["2", "-R", "acme/machine-learning"],
        ["3", "-R", "acme/machine-learning"],
    ], out["first"]
    assert out["cached"] == [" (#1 merged 2026-11-10)", "", "", 3], (
        "a cache hit, and OPEN fresh: no run",
        out["cached"],
    )
    assert out["stale"] == ["", "", 5] and out["gone"][:3] == ["", "", 6], ("OPEN rechecked; not-found cached", out)
    assert out["gone"][3] is False and out["nospawn"] == [" (#1 merged 2026-11-10)", 6], (
        "a failure caches nothing",
        out,
    )
    assert out["push"][0] == " (abc1234 pushed)" and out["push"][1].endswith("branch -r --contains abc1234"), out[
        "push"
    ]
    assert out["dflt"] == [" (#20 merged 2026-11-10)", "", " (#20 merged 2026-11-10)"] and out["nogh"] == [
        "",
        " (#1 merged 2026-11-10)",
    ], out
    assert out["sync"] == [0, True], ("no run or render in --sync capture", out["sync"])
    assert out["render"] == [0, True], ("the deferred render still uses the cached annotation", out["render"])


def test_a_job_checks_open_work_against_github_and_writes_the_overview():
    """End to end: a job asks GitHub about the PRs open work names (REF_RUNS runs at most, a render none) and an
    open line whose PRs all merged 3 days ago goes. The one overview line is the model's What line, asked with the
    README's start and never again; code writes no Test, Repo or Docs line."""
    out = drive(r"""
        import datetime, io, signal
        r = repo("site")
        open(os.path.join(r, ".git", "config"), "w").write('[remote "origin"]\n\turl = git@github.com:acme/site.git\n')
        os.makedirs(os.path.join(r, ".git", "refs", "remotes", "origin"))
        open(os.path.join(r, ".git", "refs", "remotes", "origin", "HEAD"), "w").write("ref: refs/remotes/origin/main\n")
        open(os.path.join(r, "README.md"), "w").write("# site\n\nMarketing site for a bakery. Run `npm run test:all` to test.\n")
        open(os.path.join(r, "CLAUDE.md"), "w").write("# rules\n")
        open(os.path.join(r, "package.json"), "w").write(json.dumps({"scripts": {"test": "vitest", "build": "next build"}}))
        day = lambda n: (datetime.datetime.utcnow() - datetime.timedelta(days=n)).strftime("%Y-%m-%d")
        gh, log, sent = os.path.join(W, "gh"), os.path.join(W, "gh.log"), os.path.join(W, "sent")
        open(gh, "w").write('#!/bin/sh\necho "$*" >> %s\ncase "$3" in 11|12) printf \'{"state":"MERGED","mergedAt":"%sT09:00:00Z"}\';; '
                            '*) printf \'{"state":"OPEN"}\';; esac\n' % (log, day(4)))
        fake = os.path.join(W, "claude")
        open(fake, "w").write("#!/bin/sh\ncat >> %s\nprintf '%%s' '%s'\n" % (sent, json.dumps({"is_error": False, "structured_output": {
            "ops": [{"op": "add", "type": "overview", "text": "A bakery marketing site in Next.js."}], "session_line": "s", "segment": ""}})))
        for x in (gh, fake):
            os.chmod(x, 0o700)
        os.environ.update(NELLIE_GH_BIN=gh, NELLIE_GIT_BIN="", NELLIE_CLAUDE_BIN=fake)
        pd = unfiled(r, "## Open work\n- [o1] %s · You: merge PR #11 and PR #12\n- [o2] %s · You: review PR #13\n- [o3] %s · Agent: "
                    "rebase PR #11 onto main\n- [o4] %s · You: look at %s\n" % (day(9), day(9), day(1), day(9), " ".join(f"PR #{i}" for i in range(20, 32))))
        t = os.path.join(W, "t.jsonl")
        with open(t, "w") as f:
            f.write(json.dumps({"type": "user", "message": {"content": "tidy the menu page " * 40}, "timestamp": "2026-11-06T10:00:00Z",
                                "cwd": r, "gitBranch": "main", "sessionId": "s1"}) + "\n")
            for cmd in ("pnpm test", "pnpm test", "git status"):
                f.write(json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": cmd}}]},
                                    "timestamp": "2026-11-06T10:00:01Z", "cwd": r, "gitBranch": "main", "sessionId": "s1"}) + "\n")
        ev = {"session_id": "s1", "transcript_path": t, "cwd": r, "hook_event_name": "SessionEnd"}
        sys.stdin = io.StringIO(json.dumps(ev))
        nellie.jobs.hook()
        signal.alarm(0)
        calls = open(log).read().splitlines()
        with nellie.schedule.lock():
            st = nellie.schedule.load()
            nellie.inject.warn(pd, r, {}, st)
        sys.stdin = io.StringIO(json.dumps(dict(ev, hook_event_name="SessionStart")))
        nellie.jobs.hook()
        signal.alarm(0)
        print(json.dumps({"md": open(os.path.join(pd, "memory.md")).read(), "calls": calls, "after": len(open(log).read().splitlines()),
                          "sent": open(sent).read(), "ctx": inject(pd)["hookSpecificOutput"]["additionalContext"]}))
    """)
    md, ctx = out["md"], out["ctx"]
    assert "[o1]" not in md and "[o2]" in md and "[o3]" in md and "[o4]" in md, (
        "both PRs merged 4 days ago, untouched since: o1 goes",
        md,
    )
    assert len(out["calls"]) == 10 and out["calls"][0].startswith("pr view 11 -R acme/site"), (
        "REF_RUNS runs a job",
        out["calls"],
    )
    assert out["after"] == 15, (
        "a render makes no run; the next job asks only about the 5 PRs not yet seen",
        out["after"],
    )
    assert (
        "<repo_facts>\nfolder: site\nfiles: package.json\npackage.json scripts: test, build\nREADME.md starts:\n# site"
        in out["sent"]
    )
    assert out["sent"].count("<repo_facts>") == 1 and "(#11 merged" in out["sent"], (
        "asked once; the distill sees GitHub's answer"
    )
    line = "What: A bakery marketing site in Next.js."
    assert f" · {line}\n" in md and f"- {line}" in ctx, (line, md, ctx)
    assert "Test:" not in md and "Repo:" not in md and "Docs:" not in md and "test:all" not in md, md
    assert (
        ctx.index("\n\nOpen work for you, the agent\n- Agent: rebase PR #11")
        < ctx.index("\n\nProject\n- What:")
        < ctx.index("\n\nThe user's to-dos: 2 open")
    ) and "(#11 merged" in ctx, ctx


def test_a_hand_edit_sticks_and_shows_at_the_next_session_start():
    """ "Edits stick", through hook.sh as a client runs it: a line you edit is pinned, one you type is adopted, one
    you delete stays gone, and the very next SessionStart prints a digest that says so, with no job in between."""
    import fcntl

    home, repo = fresh_home(91)
    e = env(home=home)
    m = os.path.join(home, ".nellie")
    pdir = os.path.join(m, "projects", os.path.realpath(repo).lstrip("/").replace("/", "-"))
    mp, inj, start = (
        os.path.join(pdir, "memory.md"),
        os.path.join(pdir, "inject.json"),
        {"cwd": repo, "hook_event_name": "SessionStart"},
    )
    t = transcript("t91.jsonl", "s91", "build the Nellie plugin " * 40, repo=repo)
    run_hook(
        "end", {"session_id": "s91", "transcript_path": t, "cwd": repo, "hook_event_name": "SessionEnd"}, e, cwd=repo
    )
    md, was = open(mp).read(), open(inj).read()
    assert "- [o1] " in md and "ship the plugin" in md and "ship the plugin" in was
    assert run_hook("start", start, e, cwd=repo) == was, "nothing edited: the digest as it is, byte for byte"
    code = os.path.getmtime(os.path.join(PLUGIN, "nellie", "digest.py"))
    open(inj, "w").write(was.replace("Before your first edit", "OLD WORDING"))  # an older Nellie wrote this one
    for d, _, fs in os.walk(m):  # every memory file older still: only the code is newer than the digest
        for x in fs:
            os.utime(os.path.join(d, x), (code - 120, code - 120))
    os.utime(inj, (code - 60, code - 60))
    assert "OLD WORDING" not in run_hook("start", start, e, cwd=repo), "a newer Nellie renders its own wording"
    settle(home)
    with open(mp, "w") as f:  # you edit Nellie's line and type one of your own
        f.write(
            md.replace("ship the plugin", "Ship the plugin.").replace(
                "## Open work\n", "## Open work\n- You: call the client\n"
            )
        )
    rules = open(os.path.join(m, "rules.md")).read()
    with open(os.path.join(m, "rules.md"), "w") as f:  # and a rule for every project, under "## Rules"
        f.write(rules.replace("## Rules\n", "## Rules\n- Never push to main without asking.\n"))
    ctx = json.loads(run_hook("start", start, e, cwd=repo, wait=False))["hookSpecificOutput"]["additionalContext"]
    assert (
        "Ship the plugin." in ctx and "You: call the client" in ctx and "- Never push to main without asking." in ctx
    ), ctx
    settle(home)
    now = open(mp).read()
    assert (
        "- [o1!] " in now and "· Ship the plugin.\n" in now and "- [o2!] " in now and "· You: call the client\n" in now
    ), now
    assert "- [r1!] " in open(os.path.join(m, "rules.md")).read()
    with open(mp, "w") as f:  # you delete the line: gone from the next start, and no later session brings it back
        f.write("".join(x for x in now.splitlines(True) if "Ship the plugin" not in x))
    ctx = json.loads(run_hook("start", start, e, cwd=repo, wait=False))["hookSpecificOutput"]["additionalContext"]
    assert "hip the plugin" not in ctx and "You: call the client" in ctx, ctx
    settle(home)
    assert "· Ship the plugin.\n" in open(os.path.join(pdir, "forgotten.md")).read()
    t2 = transcript("t91b.jsonl", "s91b", "more work on the Nellie plugin " * 40, repo=repo)
    run_hook(
        "end", {"session_id": "s91b", "transcript_path": t2, "cwd": repo, "hook_event_name": "SessionEnd"}, e, cwd=repo
    )
    assert "hip the plugin" not in open(mp).read() and "hip the plugin" not in open(inj).read(), (
        "the model said it again: refused"
    )
    assert "nellie: tomb: ship the plugin <- Ship the plugin." in open(os.path.join(m, "nellie.log")).read()
    assert "forgotten.md" not in open(inj).read() and "- [o2!] " in open(mp).read(), (
        "the tombstones are never shown; your line stays"
    )
    # a render that can't finish in 2 s (the state lock is held): the digest as it is, and the hook still returns
    settle(home)
    was = open(inj).read()
    with open(mp, "a") as f:
        f.write("- You: one more typed line\n")
    with open(os.path.join(m, "lock.state"), "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        t0 = time.time()
        out = subprocess.run(
            ["/bin/sh", os.path.join(PLUGIN, "hook.sh"), "start"],
            input=json.dumps(start),
            capture_output=True,
            text=True,
            cwd=repo,
            env=e,
            timeout=10,
        ).stdout
        took = time.time() - t0
    assert out == was and 1.5 < took < 5, (took, out[:200])
    settle(home)
    assert (
        "· You: one more typed line\n" in open(mp).read() and "\n- You: one more typed line" not in open(mp).read()
    ), "the job that followed adopted it: every job settles your edits first"
