"""Options, daily and per-job call caps, and housekeeping of archives, state, the ledger and the log."""

import json
import os
import stat

from harness import OK, T, drive, env, fresh_home, ledger_rows, nellie, run_hook, sessions, transcript


def switching_claude(name, change):
    """A fake claude that answers OK, keeps each call's arguments in T/<name>.args, and in its first call changes
    ~/.claude/settings.json with `change` (Python on `s`), as you might while a job runs."""
    log, py, p = (os.path.join(T, name + x) for x in (".args", ".py", ""))
    with open(py, "w") as f:
        f.write(
            "import json, os\np = os.path.expanduser('~/.claude/settings.json')\ns = json.load(open(p))\n"
            f"{change}\njson.dump(s, open(p, 'w'))\n"
        )
    with open(p, "w") as f:
        f.write(
            "#!/bin/sh\necho \"$*\" >> '%s'\ncat > /dev/null\n[ -e '%s.once' ] || { : > '%s.once'; "
            "/usr/bin/python3 -I '%s'; }\nprintf '%%s' '%s'\n" % (log, log, log, py, json.dumps(OK))
        )
    os.chmod(p, stat.S_IRWXU)
    return p, log


def test_model_none_makes_no_calls():
    home, repo = fresh_home(22)
    t = transcript("t22.jsonl", "s22", "QUIET " * 5000, repo=repo)
    run_hook(
        "end",
        {"session_id": "s22", "transcript_path": t, "cwd": repo, "hook_event_name": "SessionEnd"},
        env(home=home, model="none"),
        cwd=repo,
    )
    e = sessions(home)[t]
    assert ledger_rows(home) == 0 and e["distilled"] == e["conv_len"] > 0 and "QUIET" in open(e["archive"]).read()


def test_the_archive_byte_cap_spares_live_and_waiting_sessions():
    """Oldest first across all repos; a file with text still waiting stays until the total is over twice the
    cap, and a live session's archive is never deleted."""
    out = drive(
        r"""
        r = repo("r")
        sd = os.path.join(nellie.projects.project_dir(nellie.projects.repo_root(r)), "sessions")
        def blob(name, days, kb=400):
            p = os.path.join(sd, name)
            with open(p, "w") as f:
                f.write("# Session\n\n## Card\n\n## Conversation\n" + "x" * kb * 1024)
            age(p, days)
            return name
        tl = transcript("live.jsonl", "live0001", r, "LIVE-WORK " * 100)
        register(tl, "live0001", r)
        tw = transcript("wait.jsonl", "wait0001", r, "WAIT-WORK " * 100, age_s=3 * 86400)
        register(tw, "wait0001", r, ended=True)
        age(ses(tl)["archive"], 30)  # the oldest two: a live session's and one whose text still waits
        age(ses(tw)["archive"], 20)
        olds = [blob(f"2026-10-0{i}-old0000{i}.md", 10 - i) for i in range(4)]  # 1.6 MB against a 1 MB cap
        housekeep()
        first = sorted(os.listdir(sd))
        os.symlink(os.path.join(sd, "gone.md"), os.path.join(sd, "2026-01-01-dangling.md"))  # never stops the rest
        more = [blob(f"2026-10-1{i}-new0000{i}.md", 6 - i) for i in range(4)]  # over twice the cap with them...
        housekeep()
        second = sorted(os.listdir(sd))  # ...but not once the finished files go: the waiting one stays
        with open(ses(tw)["archive"], "a") as f:  # the waiting file alone is now over twice the cap
            f.write("w" * (2500 << 10))
        housekeep()
        print(json.dumps({"first": first, "second": second, "third": sorted(os.listdir(sd)), "olds": olds,
                          "more": more, "live": os.path.basename(ses(tl)["archive"]),
                          "wait": os.path.basename(ses(tw)["archive"])}))
    """,
        archive_mb=1,
    )
    assert out["live"] in out["first"] and out["wait"] in out["first"], ("under twice the cap both stay", out)
    assert out["olds"][:2] == [x for x in out["olds"] if x not in out["first"]], ("oldest first, down to the cap", out)
    assert out["wait"] in out["second"] and not set(out["olds"] + out["more"][:2]) & set(out["second"]), (
        "finished files go first, down to the cap; a waiting one only if that isn't enough",
        out,
    )
    assert out["live"] in out["third"] and out["wait"] not in out["third"], ("over twice it, only live stays", out)


def test_the_age_cap_and_state_pruning_touch_only_what_they_should():
    out = drive(r"""
        r = repo("r")
        sd = os.path.join(nellie.projects.project_dir(nellie.projects.repo_root(r)), "sessions")
        tl = transcript("live.jsonl", "live0001", r, "LIVE-WORK " * 100)
        register(tl, "live0001", r)
        tw = transcript("wait.jsonl", "wait0001", r, "WAIT-WORK " * 100, age_s=3 * 86400)
        register(tw, "wait0001", r, ended=True)
        td = transcript("done.jsonl", "done0001", r, "DONE-WORK " * 100, age_s=3 * 86400)
        register(td, "done0001", r, ended=True)
        ti = transcript("idle.jsonl", "idle0001", r, "IDLE-WORK " * 100, age_s=2 * 86400)
        register(ti, "idle0001", r)  # never ended, as desktop sessions rarely are, but quiet for 2 days: not live
        with nellie.schedule.lock():  # done0001 and idle0001 are distilled; wait0001 still waits
            s = nellie.schedule.load()
            for t in (td, ti):
                s["sessions"][t]["distilled"] = s["sessions"][t]["conv_len"]
            nellie.config.save(nellie.config.STATE2, s)
        age(ses(tl)["archive"], 200)  # older than archive_days (180, set below), but its session is live
        age(ses(tw)["archive"], 200)
        age(ses(ti)["archive"], 200)
        tk = transcript("skip.jsonl", "skip0001", r, "SKIP-WORK " * 100, age_s=3 * 86400)
        register(tk, "skip0001", r, ended=True)
        with nellie.schedule.lock():  # distilled, but one of its spans was skipped
            s = nellie.schedule.load()
            e = s["sessions"][tk]
            e.update(distilled=e["conv_len"], skipped=[[0, 10, "boom"]])
            nellie.config.save(nellie.config.STATE2, s)
        os.remove(td)  # the app deleted these transcripts
        os.remove(tw)
        os.remove(tk)
        done, skip = os.path.basename(ses(td)["archive"]), os.path.basename(ses(tk)["archive"])
        housekeep()
        by_size = sorted(os.listdir(sd))  # archive_days 0, the default: age alone deletes nothing
        os.environ["CLAUDE_PLUGIN_OPTION_ARCHIVE_DAYS"] = "180"
        housekeep()
        print(json.dumps({"by_size": by_size, "files": sorted(os.listdir(sd)), "live": os.path.basename(ses(tl)["archive"]), "done": done,
                          "skip": skip,
                          "states": sorted(os.path.basename(p) for p in nellie.schedule.load()["sessions"])}))
    """)
    assert len(out["by_size"]) == 5, ("by default no archive goes for its age, only past the size cap", out)
    assert out["live"] in out["files"], ("a live session's archive is never deleted, however old", out)
    assert sorted(out["files"]) == sorted([out["live"], out["done"], out["skip"]]), ("the old waiting file goes", out)
    assert out["states"] == ["idle.jsonl", "live.jsonl", "skip.jsonl", "wait.jsonl"], (
        "pruned: transcript gone and nothing waiting (a kept transcript would be captured again from its start); "
        "a skip's note lasts as long as its text",
        out,
    )


def test_housekeeping_trims_the_ledger_and_the_log():
    out = drive(r"""
        os.environ["CLAUDE_PLUGIN_OPTION_ARCHIVE_DAYS"] = "180"  # tombstones and trash rows age out only when it is set
        new = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())
        os.makedirs(nellie.config.M)
        with open(nellie.config.LEDGER, "w") as f:
            f.write("2000-01-01T00:00:00\told\n" * 3 + new + "\tnew\n")
        with open(nellie.config.LOG, "wb") as f:
            f.write(b"old line\n" * 200000 + b"tail line\n" * 10)  # 1.9 MB
        tombs = [os.path.join(nellie.config.M, nellie.disk.FORGOTTEN), os.path.join(nellie.config.M, "projects", "k", nellie.disk.FORGOTTEN)]
        os.makedirs(os.path.dirname(tombs[1]))
        for fp in tombs:  # lines you deleted, one of them longer ago than an archive is kept
            with open(fp, "w") as f:
                f.write(nellie.edits.FORGOTTEN_NEW + "- 2020-01-01 · an old deleted line\n- " + new[:10] + " · a line deleted today\n")
        bin_ = os.path.join(nellie.config.M, "projects", "k", nellie.disk.TRASH)
        with open(bin_, "w") as f:
            f.write(nellie.edits.TRASH_NEW + "- 2020-01-01 · cap · memory.md · - [o1] 2019-12-01 · old\n- " + new[:10] + " · cap · memory.md · - [o2] 2026-01-01 · new\n")
        housekeep()
        print(json.dumps({"ledger": open(nellie.config.LEDGER).read(), "log": os.path.getsize(nellie.config.LOG),
                          "tail": open(nellie.config.LOG).read()[-30:], "head": open(nellie.config.LOG).read()[:9],
                          "tombs": [open(fp).read() for fp in tombs], "trash": open(bin_).read()}))
    """)
    assert (
        all(
            t.startswith("# Lines you deleted")
            and "an old deleted line" not in t
            and t.endswith(" · a line deleted today\n")
            for t in out["tombs"]
        )
        and len(out["tombs"]) == 2
    ), ("a tombstone lasts archive_days", out["tombs"])
    assert (
        out["trash"].startswith("# Lines Nellie took out") and "[o1]" not in out["trash"] and "[o2]" in out["trash"]
    ), (
        "a trash line lasts archive_days, as its source text in the archive does",
        out["trash"],
    )
    assert out["ledger"].count("\n") == 1 and out["ledger"].endswith("\tnew\n"), ("90 days of rows", out)
    assert 1 << 19 < out["log"] <= 1 << 20 and out["tail"].endswith("tail line\n"), ("the last 1 MB", out)
    assert out["head"] == "old line\n", ("cut at a line", out)


def test_housekeeping_runs_at_most_once_an_hour():
    out = drive(r"""
        os.environ["CLAUDE_PLUGIN_OPTION_ARCHIVE_DAYS"] = "180"  # an age cap, so stale archives are due
        r = repo("r")
        sd = os.path.join(nellie.projects.project_dir(nellie.projects.repo_root(r)), "sessions")
        os.makedirs(sd)
        def stale(name):
            p = os.path.join(sd, name)
            open(p, "w").close()
            age(p, 200)
            return p
        a = stale("2026-01-01-aaaaaaaa.md")
        os.symlink(os.path.join(sd, "missing.md"), os.path.join(sd, "2026-01-01-link.md"))  # it can't be stat'ed
        nellie.jobs.run_distills()
        b = stale("2026-01-02-bbbbbbbb.md")
        nellie.jobs.run_distills()
        within = os.path.exists(b)
        later(3600)
        nellie.jobs.run_distills()
        print(json.dumps({"a": os.path.exists(a), "within": within, "b": os.path.exists(b)}))
    """)
    assert not out["a"] and out["within"] and not out["b"], out


def test_turning_nellie_off_stops_its_jobs_at_once():
    """A session keeps the hooks it loaded, so each job checks settings.json itself."""
    home, repo = fresh_home(50)
    e, settings = env(home=home), os.path.join(home, ".claude", "settings.json")
    with open(settings, "w") as f:
        json.dump({"enabledPlugins": {"nellie@nellie-dev": True, "nellie@nellie": False}}, f)
    t = transcript("t50.jsonl", "s50", "OFF-WORK " * 100, repo=repo)
    ev = {"session_id": "s50", "transcript_path": t, "cwd": repo, "last_assistant_message": ""}
    for cmd, name in (("capture", "Stop"), ("capture --sync", "SessionEnd"), ("hook", "SessionStart")):
        nellie(cmd, json.dumps(dict(ev, hook_event_name=name)), e, cwd=repo)
    off = os.listdir(os.path.join(home, ".nellie")) if os.path.exists(os.path.join(home, ".nellie")) else []
    allowed = nellie(
        "allow",
        json.dumps({"tool_name": "Read", "tool_input": {"file_path": os.path.join(home, ".nellie", "x.md")}}),
        e,
        cwd=repo,
    )
    with open(settings, "w") as f:
        json.dump({"enabledPlugins": {"nellie@nellie-dev": False, "nellie@nellie": True}}, f)
    nellie("capture", json.dumps(dict(ev, hook_event_name="Stop")), e, cwd=repo)
    assert "state.v2.json" not in off and not any(x.startswith("projects") for x in off), off
    assert allowed == "", ("off: the allow hook approves nothing", allowed)
    assert sessions(home)[t]["conv_len"] > 0, "on (another install's stale entry is off): captured"


def test_the_daily_cap_counts_your_local_day():
    out = drive(r"""
        os.environ["TZ"] = "Pacific/Kiritimati"  # UTC+14: the local day starts at 10:00 UTC the day before
        time.tzset()
        midnight = time.mktime(time.localtime()[:3] + (0, 0, 0, 0, 0, -1))
        os.makedirs(nellie.config.M)
        with open(nellie.config.LEDGER, "w") as f:
            for t in (midnight - 60, midnight + 60):
                f.write(time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + "\tx\n")
        today = nellie.config.calls_today()
        os.environ["TZ"] = "America/New_York"  # 2026-11-01: midnight is EDT (UTC-4), noon EST (UTC-5)
        time.tzset()
        with open(nellie.config.LEDGER, "w") as f:
            f.write("2026-11-01T03:30:00\tx\n2026-11-01T04:30:00\tx\n")  # 23:30 the day before, 00:30 that day
        print(json.dumps({"today": today, "dst": nellie.config.calls_today(now=1793534400)}))  # 2026-11-01 12:00 EST
    """)
    assert out == {"today": 1, "dst": 1}, out


def test_saved_options_win_over_a_sessions_environment():
    """opt() reads what you saved with /plugin or `claude plugin configure` (settings.json pluginConfigs) first: a
    terminal has no CLAUDE_PLUGIN_OPTION_*, and a session's own copy dates from when it started."""
    out = drive(
        r"""
        settings = os.path.expanduser("~/.claude/settings.json")
        cfg = json.load(open(settings))
        res = {"env": nellie.config.opt("daily_call_cap", 80)}
        cfg["pluginConfigs"] = {"other@x": {"options": {"daily_call_cap": 9}}, "nellie@nellie-dev": {"options": {
            "daily_call_cap": 500}}, "nellie@nellie": {"options": {"daily_call_cap": 1}}}  # a dev install's listed first
        with open(settings, "w") as f:
            json.dump(cfg, f)
        res["saved"] = nellie.config.opt("daily_call_cap", 80)
        cfg["pluginConfigs"]["nellie@nellie"]["options"]["inject_chars"] = 1500
        with open(settings, "w") as f:
            json.dump(cfg, f)
        r = repo("r")
        t = transcript("t.jsonl", "s1", r, "WORK " * 300)
        pd = register(t, "s1", r)
        import subprocess
        env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE_PLUGIN_OPTION_")}
        subprocess.run(["/usr/bin/python3", "-I", os.path.dirname(nellie.__file__), "retry"], env=env, capture_output=True, timeout=60)
        with open(os.path.join(pd, "memory.md"), "w") as f:  # a long memory, so the digest fills its budget
            f.write("# Memory: r\n\n## Open work\n" + "".join(f"- [o{i}] 2026-11-06 · fact {i} " + "word " * 25 + "\n"
                                                         for i in range(60)))
        subprocess.run(["/usr/bin/python3", "-I", os.path.dirname(nellie.__file__), "retry"], env=env, capture_output=True, timeout=60)
        res["digest"] = len(inject(pd)["hookSpecificOutput"]["additionalContext"])
        cfg["pluginConfigs"]["nellie@nellie"]["options"]["inject_chars"] = 500  # below the minimum, by hand
        with open(settings, "w") as f:
            json.dump(cfg, f)
        subprocess.run(["/usr/bin/python3", "-I", os.path.dirname(nellie.__file__), "retry"], env=env, capture_output=True, timeout=60)
        res["low"] = len(inject(pd)["hookSpecificOutput"]["additionalContext"])
        cfg["pluginConfigs"]["nellie@nellie"]["options"]["inject_chars"] = 50000  # above the hook output cap, by hand
        with open(settings, "w") as f:
            json.dump(cfg, f)
        res["high"] = nellie.config.budget()
        res["malformed"] = []
        for odd in (["not", "a", "dict"], {"nellie@nellie": 3}, {"nellie@nellie": {"options": 3}}):
            cfg["pluginConfigs"] = odd
            with open(settings, "w") as f:
                json.dump(cfg, f)
            res["malformed"].append(nellie.config.opt("daily_call_cap", 80))
        print(json.dumps(res))
    """,
        daily_call_cap=7,
    )
    assert out == {
        "env": 7,
        "saved": 1,
        "malformed": [7, 7, 7],
        "digest": out["digest"],
        "low": out["low"],
        "high": 9000,
    }, out
    assert out["digest"] <= 1500 and 1000 < out["low"] <= 1500, ("1,500 at least: the header must fit", out)


def test_odd_settings_never_stop_a_job():
    out = drive(r"""
        settings = os.path.expanduser("~/.claude/settings.json")
        with open(settings, "w") as f:
            f.write("[" * 100000 + "]" * 100000)  # valid JSON, too deep for Python's parser
        deep = nellie.disk.user_settings()
        with open(settings, "w") as f:
            json.dump({"permissions": {"allow": True}, "enabledPlugins": ["x"],
                       "pluginConfigs": {"nellie@a": 3, "nellie@nellie": {"options": {"daily_call_cap": {"x": 1}}}}}, f)
        r = repo("r")
        t = transcript("t.jsonl", "s1", r, "WORK " * 200, age_s=7200)
        pd = register(t, "s1", r, ended=True)
        nellie.jobs.run_distills()
        print(json.dumps({"done": ses(t)["distilled"] == ses(t)["conv_len"] > 0, "digest": os.path.exists(os.path.join(pd, "inject.json")),
                          "deep": deep}))
    """)
    assert out == {"done": True, "digest": True, "deep": {}}, out


def test_an_odd_ledger_byte_or_option_never_stops_the_jobs():
    """One undecodable ledger byte, fractional caps set by hand, a future-dated record: the jobs go on."""
    out = drive(r"""
        settings = os.path.expanduser("~/.claude/settings.json")
        cfg = json.load(open(settings))
        cfg["pluginConfigs"] = {"nellie@nellie": {"options": {"archive_days": 0.5, "archive_mb": 0.5}}}
        with open(settings, "w") as f:
            json.dump(cfg, f)
        r = repo("r")
        t = transcript("t.jsonl", "s1", r, "WORK " * 200, age_s=7200)
        register(t, "s1", r, ended=True)
        bad = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()).encode() + b"\txx\xff\xfe\n"  # not UTF-8
        with open(nellie.config.LEDGER, "wb") as f:  # today's row only: housekeeping leaves it, the cap must still read it
            f.write(bad)
        nellie.jobs.run_distills()
        res = {"done": ses(t)["distilled"] == ses(t)["conv_len"] > 0, "housekept": bool(nellie.schedule.load().get("housekept")),
               "kept": os.path.exists(ses(t)["archive"])}
        with open(nellie.config.LEDGER, "wb") as f:  # and an old row before it, for housekeeping to trim
            f.write(b"2000-01-01T00:00:00\told\n" + bad)
        later(3600)
        nellie.jobs.run_distills()
        res["ledger_trimmed"] = "2000-01-01" not in open(nellie.config.LEDGER, errors="replace").read()
        future = os.path.join(W, "future.jsonl")
        with open(future, "w") as f:
            f.write(json.dumps({"type": "user", "message": {"content": "FUTURE " * 100}, "timestamp": "2099-01-01T00:00:00Z",
                                "cwd": r, "gitBranch": "main", "sessionId": "fut00001"}) + "\n")
        register(future, "fut00001", r)
        os.remove(future)  # the app deleted it; its clock said 2099
        later(3600)
        nellie.jobs.run_distills()
        res["future_distilled"] = ses(future)["distilled"] == ses(future)["conv_len"] > 0
        print(json.dumps(res))
    """)
    assert out == {"done": True, "housekept": True, "kept": True, "ledger_trimmed": True, "future_distilled": True}, out


def test_settings_are_read_inside_the_jobs_deadline():
    out = drive(r"""
        import io, signal
        seen = []
        real = nellie.disk.user_settings
        nellie.disk.user_settings = lambda: (seen.append(nellie.capture.ALARM_S), real())[1]
        sys.stdin = io.StringIO(json.dumps({"hook_event_name": "SessionEnd"}))
        nellie.cli.capture_cmd(sync=True)
        signal.alarm(0)
        first, seen[:] = seen[:1], []
        sys.stdin = io.StringIO(json.dumps({"hook_event_name": "SessionStart"}))
        nellie.jobs.hook()
        signal.alarm(0)
        print(json.dumps({"first": first + seen[:1]}))
    """)
    assert out["first"] == [10, 600], ("arm() comes first: a settings file that blocks can't hang the job", out)


def test_model_none_in_one_job_leaves_other_sessions_alone():
    out = drive(
        r"""
        r = repo("r")
        th = transcript("h.jsonl", "sh", r, "HAIKU-SESSION " * 200, age_s=3600)
        register(th, "sh", r, ended=True)
        tn = transcript("n.jsonl", "sn", r, "NONE-SESSION " * 200)
        register(tn, "sn", r)
        try:
            nellie.jobs.distill_all(tn)  # the job of the session whose environment says model = none
        except TypeError:
            nellie.jobs.distill_all()
        print(json.dumps({"h": ses(th)["distilled"], "n": ses(tn)["distilled"] == ses(tn)["conv_len"] > 0,
                          "calls": ledger()}))
    """,
        model="none",
    )
    assert out["h"] == 0 and out["n"] and out["calls"] == [], out


def test_one_job_makes_at_most_six_calls():
    out = drive(r"""
        r = repo("r")
        for i in range(10):
            t = transcript(f"t{i}.jsonl", f"s{i}", r, f"session {i} work " * 100, age_s=3600 + i)
            register(t, f"s{i}", r, ended=True)
        q = transcript("q.jsonl", "sq", r, "quiet session " * 50)
        register(q, "sq", r)
        with open(q, "a") as f:  # a turn with no Stop: only the job's own top-up captures it
            f.write(json.dumps({"type": "user", "message": {"content": "more quiet work " * 50}, "cwd": r,
                                "timestamp": "2026-11-06T10:00:00Z", "gitBranch": "main", "sessionId": "sq"}) + "\n")
        os.utime(q, (time.time() - 1200, time.time() - 1200))
        nellie.jobs.distill_all()
        print(json.dumps({"calls": len(ledger())}))
    """)
    assert out["calls"] == 6, out


def test_the_cap_note_goes_once_nothing_waits():
    out = drive(
        r"""
        r = repo("r")
        ts = [transcript(f"t{i}.jsonl", f"s{i}", r, f"WORK-{i} " * 200, age_s=7200) for i in range(2)]
        for i, t in enumerate(ts):
            pd = register(t, f"s{i}", r, ended=True)
        nellie.jobs.run_distills()
        capped, said = json.load(open(nellie.config.STATUS)).get("note"), inject(pd).get("systemMessage", "")
        for _ in range(2):  # the next days: the session's calls
            rows = open(nellie.config.LEDGER).read().replace(time.strftime("%Y-%m-%d", time.gmtime()), "2000-01-01")
            with open(nellie.config.LEDGER, "w") as f:
                f.write(rows)
            nellie.jobs.run_distills()
        print(json.dumps({"capped": capped, "note": json.load(open(nellie.config.STATUS)).get("note"), "said": said,
                          "after": inject(pd).get("systemMessage", ""),
                          "done": all(ses(t)["distilled"] == ses(t)["conv_len"] for t in ts)}))
    """,
        daily_call_cap=1,
    )
    assert out["capped"] and out["done"] and not out["note"], out
    assert "daily cap reached" in out["said"] and "daily cap" not in out["after"], ("the digest says why", out)


def test_number_options_accept_a_decimal_point():
    out = drive(
        r"""
        print(json.dumps({"cap": nellie.config.opt("daily_call_cap", 80), "idle": nellie.config.opt("idle_minutes", 10),
                          "chars": nellie.config.opt("distill_chars", 24000)}))
    """,
        daily_call_cap="100.0",
        idle_minutes="5",
        distill_chars="inf",
    )
    assert out == {"cap": 100, "idle": 5, "chars": 24000}, out


def test_turning_off_or_model_none_stops_a_running_job():
    for name, change in (
        (
            "none",
            "s.setdefault('pluginConfigs', {}).setdefault('nellie@nellie', {})"
            ".setdefault('options', {})['model'] = 'none'",
        ),
        ("off", "s.setdefault('enabledPlugins', {})['nellie@nellie'] = False"),
    ):
        claude, log = switching_claude("claude-switch-" + name, change)
        drive(
            r"""
            r = repo("r")
            for i in range(3):
                register(transcript(f"t{i}.jsonl", f"s{i}", r, f"WORK-{i} " * 200, age_s=7200), f"s{i}", r, ended=True)
            nellie.jobs.run_distills()
            print("{}")
        """,
            claude,
        )
        calls = [x[:20] for x in open(log).read().splitlines() if x.startswith("-p ")]  # the prompt spans lines
        assert calls == ["-p --model haiku --e"], ("one call, then none: never --model none", name, calls)
