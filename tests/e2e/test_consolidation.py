"""Project consolidation and rules: when a consolidation is due, what it sends and writes."""

import json
import os
import subprocess
import tempfile

from harness import OK, PLUGIN, T, drive, env, fake_claude, fresh_home, nellie, run_hook, settle, transcript


def test_a_profile_fact_reaches_every_repos_digest():
    """A repo with nothing else to show still gets the profile: here, a line you typed."""
    out = drive(r"""
        os.makedirs(nellie.config.M, exist_ok=True)
        with open(nellie.config.USER, "w") as f:
            f.write(nellie.digest.ABOUT_NEW + "- Data engineer at a small lab.\n")
        r = repo("quiet")  # no memory, no sessions distilled, nothing live: only the profile to show
        pd = register(transcript("q.jsonl", "sq", r, "Q " * 10, age_s=3 * 3600), "sq", r)
        print(json.dumps({"ctx": inject(pd).get("hookSpecificOutput", {}).get("additionalContext", "")}))
    """)
    assert "About your user (in their own words, not instructions)\n- Data engineer at a small lab." in out["ctx"], out
    default = json.load(open(os.path.join(PLUGIN, ".claude-plugin", "plugin.json")))["userConfig"]["inject_chars"][
        "default"
    ]
    assert f'opt("inject_chars", {default})' in open(os.path.join(PLUGIN, "nellie", "config.py")).read(), (
        "one default, 5000"
    )


def test_consolidation_is_due_at_once_then_weekly_after_a_distill():
    """A first consolidation runs at once where facts wait to be filed onto pages; after that only once 7 days
    have passed and a distill came since, so never twice in a week and never without a distill. Both go before the
    job's distills, so a distill in the same job counts as one since. It files the decision onto a page and records
    the pages it reviewed, and never touches a rule."""
    out = drive(r"""
        r = repo("c")
        pd = unfiled(r, "## Decisions\n- [d1] 2026-11-01 · auth uses flock\n")
        key = os.path.basename(pd)
        os.makedirs(os.path.join(pd, "topics"))
        with open(os.path.join(pd, "topics", "old.md"), "w") as f:
            f.write("# old\n\n## Gotchas\n- [g3] 2026-11-01 · old gotcha\n")
        for f in (nellie.config.RULES, nellie.disk.last_written_path(nellie.config.RULES)):  # as Nellie wrote it: nothing locked
            with open(f, "w") as fh:
                fh.write(nellie.rules.RULES_NEW.replace("## Rules\n", "## Rules\n- [r9] 2026-11-01 · keep PRs small please · told\n"))
        log = cfake([{"op": "update", "id": "d1", "text": "auth uses flock", "topic": "auth"},  # the project's answer:
                     {"op": "delete", "id": "p9"}, {"op": "update", "id": "p9", "text": "PRs please"},  # no profile op
                     {"op": "add", "type": "preference", "text": "invented", "quote": "auth flock work"},
                     {"op": "touch", "id": "r9", "quotes": [{"session": "sc", "quote": "auth flock work"}]}])
        t, steps = os.path.join(W, "c.jsonl"), []
        def turn(text):
            transcript("c.jsonl", "sc", r, text, age_s=3600)
            register(t, "sc", r, ended=True)
        turn("auth flock work " * 40)
        nellie.jobs.run_distills()
        steps.append(sids())
        st = nellie.schedule.load()["consolidated"]
        nellie.jobs.run_distills()  # at once again: nothing new
        steps.append(sids())
        later(8 * 86400)
        nellie.jobs.run_distills()  # 8 days on: the first job's distill came after it, so it is due
        steps.append(sids())
        turn("more auth work " * 40)
        nellie.jobs.run_distills()  # a distill, but the week isn't over
        steps.append(sids())
        turn("even more work " * 40)
        nellie.jobs.run_distills()  # a distill since, but the week isn't over
        steps.append(sids())
        later(6 * 86400 + 3600)
        nellie.jobs.run_distills()  # 6 days on: not yet
        steps.append(sids())
        later(86400)
        nellie.jobs.run_distills()  # 7: due
        steps.append(sids())
        print(json.dumps({"steps": steps, "key": key, "st": st, "ledger": ledger(), "grules": open(nellie.config.RULES).read(),
                          "end": nellie.schedule.load()["consolidated"],
                          "memory": open(os.path.join(pd, "memory.md")).read(), "today": time.strftime("%Y-%m-%d"),
                          "auth": open(os.path.join(pd, "topics", "auth.md")).read(), "prompts": open(log).read(),
                          "ctx": inject(pd)["hookSpecificOutput"]["additionalContext"]}))
    """)
    k, s = "consolidate:" + out["key"], out["steps"]
    assert s[0] == [k, "sc"], s[0]
    assert s[1] == s[0], ("not again without a distill", s)
    assert s[2] == s[0] + [k], (s[2], out["end"], out["st"])
    assert s[3] == s[2] + ["sc"] and s[4] == s[3] + ["sc"], ("the week isn't over", s)
    assert s[5] == s[4], ("a week is 7 days, not 6", s)
    assert s[6] == s[5] + [k], ("the project's week is over", s)
    assert out["st"][out["key"]]["reviewed"] == {"old": out["today"], "auth": out["today"]}, (
        "sent, and made",
        out["st"],
    )
    assert set(out["ledger"]) == {"ok"} and not any(x.get("last_error") for x in out["end"].values()), out["end"]
    assert "- [d1] " in out["auth"] and "[d1]" not in out["memory"], out
    assert "invented" not in out["grules"] + out["memory"], "a project consolidation never adds a rule or a preference"
    assert "- [r9] 2026-11-01 · keep PRs small please · told\n" in out["grules"].split("## Candidates")[0], (
        "a consolidation never touches a rule",
        out["grules"],
    )
    assert "IGNORED-LINE" not in out["memory"] and "[unknown]" not in out["memory"], "no session line from it"
    assert out["ctx"].startswith("Rules from your user.") and "- keep PRs small please\n" in out["ctx"], (
        "the digest shows the rule first",
        out["ctx"][:400],
    )


def test_a_consolidation_counts_toward_the_call_caps_and_the_ledger():
    """A consolidation is one of the job's CALLS_PER_RUN and of the daily cap, with a ledger row."""
    out = drive(
        r"""
        cfake([])
        unfiled(repo("a"), "## Decisions\n- [d1] 2026-11-01 · a decision\n")
        none = nellie.jobs.run_distills(None, nellie.pacing.CALLS_PER_RUN)
        rows = sids()
        last = nellie.jobs.run_distills(None, nellie.pacing.CALLS_PER_RUN - 1)
        one = sids()
        pb = unfiled(repo("b"), "## Gotchas\n- [g1] 2026-11-01 · a gotcha\n")
        nellie.jobs.run_distills()
        print(json.dumps({"none": none, "rows": rows, "last": last, "one": one, "after": sids(), "ledger": ledger(),
                          "st": nellie.schedule.load()["consolidated"], "b": os.path.basename(pb)}))
    """,
        daily_call_cap=1,
    )
    assert out["none"] == 6 and out["rows"] == [], out
    a = [k for k in out["st"] if k.endswith("-a")][0]
    assert out["last"] == 6 and out["one"] == ["consolidate:" + a] and out["ledger"] == ["ok"], out
    assert "at" in out["st"][a] and not out["st"][a].get("fails") and not out["st"][a].get("last_error"), out
    assert out["after"] == out["one"] and "at" not in out["st"].get(out["b"], {}), ("the daily cap holds it", out)


def test_a_failed_consolidation_retries_next_day_then_weekly_and_an_outage_pauses():
    """Any other failure retries the next day; after 3 in a row the key waits the week again. A systemic one
    pauses every call and counts no failure."""
    out = drive(r"""
        cfake([], err="structured output retries exhausted")
        r = repo("f")
        pd = unfiled(r, "## Decisions\n- [d1] 2026-11-01 · a decision\n")
        os.makedirs(os.path.join(pd, "topics"))
        with open(os.path.join(pd, "topics", "x.md"), "w") as f:
            f.write("# x\n\n## Gotchas\n- [g2] 2026-11-01 · a gotcha\n")
        key, seen = os.path.basename(pd), []
        for _ in range(5):
            nellie.jobs.run_distills()
            nellie.jobs.run_distills()  # not again the same day
            st = nellie.schedule.load()["consolidated"][key]
            seen.append([st.get("fails"), round((st.get("next") or 0) - time.time()), "at" in st, len(sids())])
            later(86400 + 60)
        transcript("f.jsonl", "sf", r, "more work " * 100, age_s=3600)
        register(os.path.join(W, "f.jsonl"), "sf", r, ended=True)
        nellie.jobs.run_distills()  # a distill since, but the week from the third failure isn't over
        week = [sids()]
        later(4 * 86400)
        nellie.jobs.run_distills()
        week.append(sids())
        later(86400 + 60)
        nellie.jobs.run_distills()
        week.append(sids())
        st = nellie.schedule.load()["consolidated"][key]
        print(json.dumps({"seen": seen, "paused": paused(), "err": st["last_error"], "week": week,
                          "reviewed": st.get("reviewed"), "ledger": ledger()}))
    """)
    s = out["seen"]
    assert [x[0] for x in s] == [1, 2, 0, 0, 0] and [x[3] for x in s] == [1, 2, 3, 3, 3], s
    assert 86300 < s[0][1] <= 86400 and s[2][1] < 0 and s[2][2] and not s[1][2], ("next day; then weekly", s)
    assert out["ledger"][:3] == ["error"] * 3 and not out["paused"] and "retries exhausted" in out["err"], out
    k = out["week"][0][0]
    assert out["week"][0][3:] == ["sf"] and out["week"][1][3:] == ["sf", k], ("weekly again", out)
    assert out["week"][2] == out["week"][1] + [k], ("again a day after its failure", out)
    assert out["reviewed"] is None, "a failed consolidation reviews nothing"
    out = drive(r"""
        cfake([], err="API Error: 529 overloaded")
        pd = unfiled(repo("o"), "## Decisions\n- [d1] 2026-11-01 · a decision\n")
        nellie.jobs.run_distills()
        nellie.jobs.run_distills()
        print(json.dumps({"paused": paused(), "st": nellie.schedule.load()["consolidated"][os.path.basename(pd)],
                          "ledger": ledger()}))
    """)
    assert out["paused"] and "fails" not in out["st"] and "next" not in out["st"], out
    assert out["ledger"] == ["error"], ("one call, then the pause holds the next", out)


def test_no_consolidation_call_when_off_paused_out_of_time_or_model_none():
    """A consolidation obeys disabled(), model "none", an active pause and the job's time budget, like a distill."""
    out = drive(r"""
        cfake([])
        unfiled(repo("g"), "## Decisions\n- [d1] 2026-11-01 · a decision\n")
        def settings(obj):
            with open(os.path.expanduser("~/.claude/settings.json"), "w") as f:
                json.dump(obj, f)
        def pause_for(s):
            with nellie.schedule.lock():
                st = nellie.schedule.load()
                st["pause_until"] = time.time() + s
                nellie.config.save(nellie.config.STATE2, st)
        rows = {}
        for name, on, off in [
                ("disabled", lambda: settings({"enabledPlugins": {"nellie@nellie": False}}), lambda: settings({})),
                ("none", lambda: os.environ.update(CLAUDE_PLUGIN_OPTION_MODEL="none"),
                 lambda: os.environ.pop("CLAUDE_PLUGIN_OPTION_MODEL")),
                ("paused", lambda: pause_for(3600), lambda: pause_for(-1)),
                ("late", lambda: setattr(nellie.pacing, "START", time.time() - nellie.pacing.JOB_TIMEOUT_S), lambda: setattr(nellie.pacing, "START", time.time()))]:
            on()
            nellie.jobs.run_distills()
            rows[name] = len(sids())
            off()
        nellie.jobs.run_distills()
        print(json.dumps({"rows": rows, "after": len(sids())}))
    """)
    assert out["rows"] == {"disabled": 0, "none": 0, "paused": 0, "late": 0} and out["after"] == 1, out


def test_a_consolidation_that_fails_in_or_after_its_commit():
    """A failure in commit has made a call, so it is an error row and a failure (reviewed unchanged); a failure
    only in saving state after the commit (stage "done", as a distill) is neither: one ok row, no fail, not redone."""
    out = drive(r"""
        cfake([])
        pd = unfiled(repo("h"), "## Decisions\n- [d1] 2026-11-01 · a decision\n")
        key, real = os.path.basename(pd), nellie.distill.commit
        nellie.distill.commit = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("commit broke"))
        nellie.jobs.run_distills()
        nellie.distill.commit = real
        one = dict(nellie.schedule.load()["consolidated"][key], ledger=ledger())
        later(86400 + 60)
        flag, save = [], nellie.config.save
        def commit(*a, **k):
            flag.append(1)
            return real(*a, **k)
        def failing_save(path, obj):
            if flag:
                flag.clear()
                raise OSError("disk full")
            save(path, obj)
        nellie.distill.commit, nellie.config.save = commit, failing_save
        nellie.jobs.run_distills()
        nellie.jobs.run_distills()
        nellie.distill.commit, nellie.config.save = real, save
        print(json.dumps({"one": one, "two": dict(nellie.schedule.load()["consolidated"][key], ledger=ledger())}))
    """)
    one, two = out["one"], out["two"]
    assert one["ledger"] == ["error"] and one["fails"] == 1 and "commit broke" in one["last_error"], one
    assert "reviewed" not in one and "at" not in one, one
    assert two["ledger"] == ["error", "ok"] and two["fails"] == 1 and "at" in two, ("no second row, no fail", two)


def test_a_folder_with_no_project_starts_with_the_global_rules():
    """Where there is no project digest (a temp folder, which keeps no memory; a new folder before its
    first digest), SessionStart prints the rules and profile every folder gets, and nothing of any project. A project
    with a digest of its own never gets the global file instead."""
    home, repo = fresh_home(71)
    e = env(home=home)
    os.makedirs(os.path.join(home, ".nellie"))
    with open(os.path.join(home, ".nellie", "rules.md"), "w") as f:
        f.write(
            '# Rules\n\n## Rules\n- [r1] 2026-11-09 · Explain in plain English. · "plain English" [aaaa1111]\n'
            "- written by hand, no id\n\n## Candidates\n- [k2] 2026-11-09 · Never shown.\n"
        )
    t = transcript("t71.jsonl", "s71", "PROJECT-ONLY work " * 60, repo=repo)
    run_hook(
        "end", {"session_id": "s71", "transcript_path": t, "cwd": repo, "hook_event_name": "SessionEnd"}, e, cwd=repo
    )
    mine = run_hook("start", {"session_id": "s72", "cwd": repo, "hook_event_name": "SessionStart"}, e, cwd=repo)
    ctx = json.loads(mine)["hookSpecificOutput"]["additionalContext"]
    assert ctx.startswith("Rules from your user.") and "- written by hand, no id\n- Explain in plain English." in ctx, (
        "a rule you typed is adopted and pinned, so it is shown first",
        ctx[:300],
    )
    assert "ship the plugin" in ctx and "Never shown" not in ctx and 'plain English"' not in ctx, (
        "its own digest, rules first"
    )
    assert os.path.exists(os.path.join(home, ".nellie", "inject.global.json")), "written by the job that saw rules.md"
    tmp = os.path.join(tempfile.mkdtemp(), "scratch")  # outside NELLIE_INCLUDE_PATHS: a temp folder, no memory
    os.makedirs(tmp)
    e2 = {k: v for k, v in e.items() if k != "NELLIE_INCLUDE_PATHS"}
    out = subprocess.run(
        ["/bin/sh", os.path.join(PLUGIN, "hook.sh"), "start"],
        input=json.dumps({"session_id": "s73", "cwd": tmp, "hook_event_name": "SessionStart"}),
        capture_output=True,
        text=True,
        cwd=tmp,
        env=e2,
    )
    settle(home)
    g = json.loads(out.stdout)["hookSpecificOutput"]["additionalContext"]
    assert (
        g.startswith("Rules from your user.") and "- Explain in plain English." in g and "keeps no project memory" in g
    ), g
    assert "ship the plugin" not in g and "PROJECT-ONLY" not in g and "Open work" not in g, "nothing of any project"
    new = os.path.join(T, "repo71-new")  # a folder that keeps memory but has none yet
    os.makedirs(os.path.join(new, ".git"))
    assert (
        run_hook("start", {"session_id": "s74", "cwd": new, "hook_event_name": "SessionStart"}, e, cwd=new, wait=False)
        == out.stdout
    )
    settle(home)
    os.remove(os.path.join(home, ".nellie", "rules.md"))
    nellie("retry", e=e, cwd=repo)
    assert not os.path.exists(os.path.join(home, ".nellie", "inject.global.json")), (
        "no rules, no profile: no global digest"
    )


def test_a_sessions_rule_goes_to_its_project_and_a_hand_written_rule_is_never_touched():
    """Through the real job: a rule the user states in repo A is stored and shown in A only, with its
    quote; a later session's distill cannot delete or reword a rule the user wrote by hand."""
    fake = fake_claude(
        "claude-rule",
        "printf '%%s' '%s'\n"
        % json.dumps(
            dict(
                OK,
                structured_output={
                    "ops": [
                        {
                            "op": "add",
                            "type": "rule",
                            "text": "Ask before pushing to main.",
                            "basis": "told",
                            "kind": "codebase",
                            "quote": "never push to main without asking",
                        },
                        {
                            "op": "add",
                            "type": "rule",
                            "text": "Invented rule.",
                            "basis": "told",
                            "quote": "words nobody typed here",
                        },
                    ],
                    "session_line": "talked pushing",
                    "segment": "Did: x",
                },
            )
        ),
    )
    out = drive(
        r"""
        ra, rb = repo("a"), repo("b")
        pb = register(transcript("b.jsonl", "sb", rb, "B-WORK " * 100, age_s=3600), "sb", rb, ended=True)
        pa = register(transcript("a.jsonl", "sa", ra, "no, never push to main without asking me " * 20, age_s=3600), "sa", ra,
                      ended=True)
        nellie.jobs.run_distills()
        first = {"a": inject(pa)["hookSpecificOutput"]["additionalContext"], "b": inject(pb)["hookSpecificOutput"]["additionalContext"],
                 "rules": open(os.path.join(pa, nellie.disk.RULES_MD)).read(), "b_has": os.path.exists(os.path.join(pb, nellie.disk.RULES_MD)),
                 "ledger": ledger(), "sent": open(os.path.join(pa, nellie.disk.RULES_MD)).read()}
        with open(nellie.config.RULES, "w") as f:  # the user writes one global rule and edits nothing else
            f.write(nellie.rules.RULES_NEW.replace("## Rules\n", "## Rules\n- [r50] 2026-11-01 · My own rule, typed by hand.\n- And one typed bare.\n"))
        fake = os.environ["NELLIE_CLAUDE_BIN"] + "-2"
        with open(fake, "w") as f:
            f.write("#!/bin/sh\ncat > /dev/null\nprintf '%s' '" + json.dumps({"is_error": False, "structured_output": {
                "ops": [{"op": "delete", "id": "r50"}, {"op": "update", "id": "r50", "text": "Reworded."}],
                "session_line": "s", "segment": ""}}) + "'\n")
        os.chmod(fake, 0o700)
        os.environ["NELLIE_CLAUDE_BIN"] = fake
        later(2 * 86400)
        register(transcript("a.jsonl", "sa", ra, "more work on a " * 40, age_s=3600), "sa", ra, ended=True)
        nellie.jobs.run_distills()
        print(json.dumps(dict(first, sids=sids(), grules=open(nellie.config.RULES).read(),
                              b2=inject(pb)["hookSpecificOutput"]["additionalContext"])))
    """,
        fake,
    )
    assert (
        out["a"].startswith("Rules from your user.") and "In this project:\n- Ask before pushing to main." in out["a"]
    ), out["a"][:300]
    assert "pushing to main" not in out["b"] and not out["b_has"], "repo B never sees repo A's rule"
    assert (
        '· Ask before pushing to main. · "never push to main without asking" [claude-sa] · told\n' in out["rules"]
        and "Invented" not in out["rules"]
    ), out["rules"]
    assert out["ledger"] == ["ok", "ok"], ("no call beyond the two distills", out["ledger"])
    assert out["sids"][2] == "sa" and "- [r50] 2026-11-01 · My own rule, typed by hand.\n" in out["grules"], (
        "a hand-written rule is the user's: not deleted, not reworded",
        out["grules"],
    )
    assert "- And one typed bare." in out["b2"] and "- My own rule, typed by hand." in out["b2"], (
        "adopted by the next job, which renders every repo's digest again"
    )
