"""Distill jobs: what is due, in what order, one at a time, under locks and deadlines."""

import json
import os
import stat
import subprocess
import sys
import time

from harness import (
    OK,
    PLUGIN,
    T,
    counting_claude,
    drive,
    env,
    fresh_home,
    hook_sh,
    ledger_rows,
    run_hook,
    sessions,
    settle,
    stop_ev,
    transcript,
    wait_for,
)


def big_transcript(name, sid, word, repo, records=10, age_s=0):
    """records x 4,000-char user turns: shrink keeps at most 4,000 chars of a turn, so 10 pass T = 36k."""
    p = os.path.join(T, name)
    with open(p, "w") as f:
        for i in range(records):
            f.write(
                json.dumps(
                    {
                        "type": "user",
                        "message": {"content": f"{word}-{i} " * 700},
                        "timestamp": "2026-11-06T10:00:00Z",
                        "cwd": repo,
                        "gitBranch": "main",
                        "sessionId": sid,
                    }
                )
                + "\n"
            )
        f.write(
            json.dumps(
                {
                    "type": "assistant",
                    "message": {"content": "ok"},
                    "timestamp": "2026-11-06T10:00:01Z",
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


DEADLINE_DRIVER = r"""
import io, json, os, sys
here, ev, mode = sys.argv[1], sys.argv[2], sys.argv[3]
sys.path.insert(0, here)
import nellie.archive, nellie.capture, nellie.cli, nellie.config, nellie.disk, nellie.distill, nellie.github, nellie.inject, nellie.jobs, nellie.llm, nellie.memory, nellie.projects, nellie.redact, nellie.rules, nellie.schedule, nellie.transcripts, nellie.pacing
nellie.pacing.JOB_TIMEOUT_S, nellie.pacing.CALL_RESERVE_S = (2, 0) if mode == "kill" else (100, 200)
sys.stdin = io.StringIO(ev)
nellie.jobs.hook()
"""


STAMP_DRIVER = r"""
import os, sys
here, repo, t1, t2, mode = sys.argv[1:6]
sys.path.insert(0, here)
import nellie.archive, nellie.capture, nellie.cli, nellie.config, nellie.disk, nellie.distill, nellie.github, nellie.inject, nellie.jobs, nellie.llm, nellie.memory, nellie.projects, nellie.redact, nellie.rules, nellie.schedule, nellie.transcripts, nellie.pacing
pdir = nellie.projects.project_dir(nellie.projects.repo_root(repo))
if mode == "flag":  # t2's text is already captured; only its end will arrive during the run
    nellie.capture.capture_session(t2, "s28b", os.path.basename(pdir), pdir, (), root=repo)
real, runs = nellie.jobs.run_distills, []
def run_then_a_capture_arrives(*args):
    runs.append(1)
    made = real(*args)
    if len(runs) == 1:  # another session's capture, or just its end, lands while this job still holds the lock
        nellie.capture.capture_session(t2, "s28b", os.path.basename(pdir), pdir, (), ended=True, root=repo)
    return made
nellie.jobs.run_distills = run_then_a_capture_arrives
nellie.capture.capture_session(t1, "s28a", os.path.basename(pdir), pdir, (), ended=True, root=repo)
nellie.jobs.distill_all()
print(len(runs))
"""


def test_due_distills_older_text_first():
    """Waiting text goes oldest first, whichever session just ended or was touched last: an old excerpt
    distilled after a newer one re-adds work the newer one finished. A failing session still goes last."""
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
    import nellie.pacing
    import nellie.projects
    import nellie.redact
    import nellie.rules
    import nellie.schedule
    import nellie.transcripts  # noqa: E402

    paths = [transcript(f"d{i}.jsonl", f"d{i}", "idle work " * 40, age_s=7200 + i) for i in range(5)]
    sessions = {}
    for i, p in enumerate(paths):  # d0 touched last, its text newest; d4 touched first, its text oldest
        sessions[p] = dict(nellie.archive.new_entry(f"d{i}", "k"), conv_len=600, started=f"2026-11-1{4 - i}T10:00:00Z")
    sessions[paths[0]]["ended"] = True
    sessions[paths[3]]["seg_from"] = "2026-11-14T12:00:00Z"  # started early, but what waits is from the 14th
    sessions[paths[4]]["fails"] = 1
    assert nellie.schedule.due(sessions, time.time()) == [paths[2], paths[1], paths[0], paths[3], paths[4]]


def test_a_job_does_its_own_project_first_oldest_text_first():
    """The job a SessionEnd starts distills its own project's older text, then its own tail, then other projects."""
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
    import nellie.pacing
    import nellie.projects
    import nellie.redact
    import nellie.rules
    import nellie.schedule
    import nellie.transcripts  # noqa: E402

    sess = {
        "old": {"key": "k", "started": "2026-11-10T10:00:00Z"},
        "own": {"key": "k", "started": "2026-11-14T10:00:00Z"},
        "other": {"key": "x", "started": "2026-11-01T10:00:00Z"},
    }
    assert nellie.schedule.job_order(["other", "old", "own"], sess, "own") == ["old", "own", "other"]
    assert nellie.schedule.job_order(["other", "old"], sess, None) == ["other", "old"]


def test_the_due_rule():
    sys.path.insert(0, PLUGIN)
    import datetime as dt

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
    import nellie.pacing
    import nellie.projects
    import nellie.redact
    import nellie.rules
    import nellie.schedule
    import nellie.transcripts  # noqa: E402

    now = time.time()

    def entry(pend, idle_s, **kw):
        ts = dt.datetime.fromtimestamp(now - idle_s, dt.timezone.utc).isoformat().replace("+00:00", "Z")
        return dict(nellie.archive.new_entry("x", "k"), conv_len=pend, last_activity=ts, **kw)

    s = {
        "/nx/big": entry(40000, 0, started="2026-11-01T10:00:00Z"),
        "/nx/under-t": entry(30000, 0),
        "/nx/open": entry(10000, 0),
        "/nx/paused": entry(600, 11 * 60),
        "/nx/tiny-pause": entry(300, 11 * 60),
        "/nx/ended": entry(100, 0, ended=True, started="2026-11-02T10:00:00Z"),
        "/nx/compacted": entry(100, 0, compacted=100),
        "/nx/old": entry(50, 25 * 3600),
        "/nx/done": entry(0, 99999),
    }
    got = nellie.schedule.due(s, now)
    assert set(got) == {"/nx/big", "/nx/paused", "/nx/ended", "/nx/compacted", "/nx/old"}, got
    assert got.index("/nx/big") < got.index("/nx/ended"), "older waiting text first, even before an ended session"


def test_a_stop_distills_a_session_once_it_reaches_T():
    """T, distill_chars, is 36,000 by default (24,000 made 32.8 calls a day on a real user's history; 36,000, 29.3)."""
    home, repo = fresh_home(17)
    t = big_transcript("t17.jsonl", "s17", "BIG-TURN", repo, records=8)  # about 32k: under T
    hook_sh("stop", stop_ev("s17", t, repo), env(home=home), repo)
    assert wait_for(lambda: t in sessions(home) and sessions(home)[t]["conv_len"] > 30000), "captured"
    settle(home)
    assert sessions(home)[t]["distilled"] == 0 and ledger_rows(home) == 0, "not yet: under T"
    with open(t, "a") as f:  # two more turns: about 40k, over T
        for i in (8, 9):
            f.write(
                json.dumps(
                    {
                        "type": "user",
                        "message": {"content": f"BIG-TURN-{i} " * 700},
                        "cwd": repo,
                        "timestamp": "2026-11-06T10:00:02Z",
                        "gitBranch": "main",
                        "sessionId": "s17",
                    }
                )
                + "\n"
            )
    hook_sh("stop", stop_ev("s17", t, repo), env(home=home), repo)
    assert wait_for(lambda: sessions(home)[t]["distilled"] == sessions(home)[t]["conv_len"] > 0), (
        "distilled with no SessionEnd"
    )
    assert (
        ledger_rows(home) == 1
        and "ship the plugin"
        in open(
            os.path.join(home, ".nellie", "projects", os.path.realpath(repo).lstrip("/").replace("/", "-"), "memory.md")
        ).read()
    )


def test_one_model_call_at_a_time_and_none_is_left_behind():
    home, repo = fresh_home(18)
    fake = counting_claude("claude-count18")
    ts = [big_transcript(f"t18{i}.jsonl", f"s18{i}", f"DUE{i}", repo) for i in range(3)]
    for i, t in enumerate(ts):  # three sessions pass T at once; their Stops race for the distill lock
        hook_sh("stop", stop_ev(f"s18{i}", t, repo), env(claude=fake, home=home), repo)
    assert wait_for(lambda: all(sessions(home)[t]["distilled"] == sessions(home)[t]["conv_len"] > 0 for t in ts), 30), (
        "the lock holder re-checks for work that arrived meanwhile"
    )
    assert max(int(x) for x in open(fake + ".conc").read().split()) == 1, "never two model calls at once"


def test_compaction_makes_a_session_due():
    home, repo = fresh_home(23)
    t = transcript("t23.jsonl", "s23", "BEFORE-COMPACT " * 50, repo=repo)
    hook_sh("stop", stop_ev("s23", t, repo), env(home=home), repo)
    assert wait_for(lambda: sessions(home)[t]["conv_len"] > 0) and sessions(home)[t]["distilled"] == 0, "not due yet"
    run_hook(
        "start",
        {
            "session_id": "s23",
            "transcript_path": t,
            "cwd": repo,
            "hook_event_name": "SessionStart",
            "source": "compact",
        },
        env(home=home),
        cwd=repo,
    )
    e = sessions(home)[t]
    assert e["distilled"] == e["conv_len"] >= e["compacted"] > 0


def test_a_job_in_one_repo_distills_a_due_session_of_another():
    home, repo_a = fresh_home(24)
    repo_b = os.path.join(T, "repo24b")
    os.makedirs(os.path.join(repo_b, ".git"))
    tb = transcript("t24b.jsonl", "s24b", "OTHER-REPO " * 200, repo=repo_b)
    hook_sh("stop", stop_ev("s24b", tb, repo_b), env(home=home), repo_b)
    assert wait_for(lambda: sessions(home)[tb]["conv_len"] > 0)
    os.utime(tb, (time.time() - 3600, time.time() - 3600))  # B goes quiet
    ta = transcript("t24a.jsonl", "s24a", "here " * 10, repo=repo_a)
    hook_sh("stop", stop_ev("s24a", ta, repo_a), env(home=home), repo_a)
    assert wait_for(lambda: sessions(home)[tb]["distilled"] == sessions(home)[tb]["conv_len"])
    pdir_b = os.path.join(home, ".nellie", "projects", os.path.realpath(repo_b).lstrip("/").replace("/", "-"))
    assert "ship the plugin" in open(os.path.join(pdir_b, "memory.md")).read()
    assert wait_for(
        lambda: (
            "ship the plugin"
            in json.load(open(os.path.join(pdir_b, "inject.json")))["hookSpecificOutput"]["additionalContext"]
        )
    ), "the job writes digests a few ms after it saves the state"


def test_the_job_deadline_kills_the_model_call():
    home, repo = fresh_home(25)
    hang = os.path.join(T, "claude-hang25")
    with open(hang, "w") as f:
        f.write("#!/bin/sh\ncat > /dev/null\necho $$ > '%s/hang25.pid'\nsleep 60\n" % T)
    os.chmod(hang, stat.S_IRWXU)
    t = transcript("t25.jsonl", "s25", "HANGS " * 200, repo=repo)
    driver = os.path.join(T, "deadline_driver.py")
    with open(driver, "w") as f:
        f.write(DEADLINE_DRIVER)
    ev = json.dumps({"session_id": "s25", "transcript_path": t, "cwd": repo, "hook_event_name": "SessionEnd"})
    subprocess.run(
        ["/usr/bin/python3", "-I", driver, PLUGIN, ev, "reserve"],
        capture_output=True,
        text=True,
        cwd=repo,
        env=env(claude=hang, home=home),
        timeout=30,
    )
    assert not os.path.exists(os.path.join(T, "hang25.pid")), "no call starts with less than the reserve left"
    t0 = time.time()
    subprocess.run(
        ["/usr/bin/python3", "-I", driver, PLUGIN, ev, "kill"],
        capture_output=True,
        text=True,
        cwd=repo,
        env=env(claude=hang, home=home),
        timeout=30,
    )
    assert time.time() - t0 < 10, "the alarm ended the job"
    time.sleep(0.3)
    try:
        os.kill(int(open(os.path.join(T, "hang25.pid")).read()), 0)
        raise AssertionError("the model call outlived its job")
    except ProcessLookupError:
        pass
    assert "deadline" in json.load(open(os.path.join(home, ".nellie", "status.json")))["last_error"]


def test_an_unreadable_state_file_is_never_written_over():
    home, repo = fresh_home(26)
    st_path = os.path.join(home, ".nellie", "state.v2.json")
    os.makedirs(os.path.dirname(st_path))
    with open(st_path, "w") as f:
        f.write('{"version": 2, "sessions": {"half-written')
    t = transcript("t26.jsonl", "s26", "AFTER-CORRUPTION " * 50, repo=repo)
    hook_sh("stop", stop_ev("s26", t, repo), env(home=home), repo)
    time.sleep(2)
    assert open(st_path).read() == '{"version": 2, "sessions": {"half-written', "never written over"


def test_the_lock_holder_picks_up_work_that_arrived_during_its_run():
    driver = os.path.join(T, "stamp_driver.py")
    with open(driver, "w") as f:
        f.write(STAMP_DRIVER)
    for n, mode in ((28, "text"), (30, "flag")):
        home, repo = fresh_home(n)
        t1 = transcript(f"t{n}a.jsonl", "s28a", "FIRST " * 200, repo=repo)
        t2 = transcript(f"t{n}b.jsonl", "s28b", "ARRIVED-DURING " * 200, repo=repo)
        r = subprocess.run(
            ["/usr/bin/python3", "-I", driver, PLUGIN, repo, t1, t2, mode],
            capture_output=True,
            text=True,
            env=env(home=home),
            timeout=60,
        )
        assert r.stdout.strip() == "2", (mode, r.stderr[-500:])
        assert sessions(home)[t2]["distilled"] == sessions(home)[t2]["conv_len"] > 0, (
            mode,
            "no other event was needed",
        )


def test_a_job_that_cannot_get_the_distill_lock_leaves_at_once():
    import fcntl

    home, repo = fresh_home(29)
    lock = os.path.join(home, ".nellie", "lock")
    os.makedirs(os.path.dirname(lock))
    t = big_transcript("t29.jsonl", "s29", "WAITS", repo)
    with open(lock, "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)  # another job is distilling
        hook_sh("stop", stop_ev("s29", t, repo), env(home=home), repo)
        assert wait_for(lambda: sessions(home)[t]["cap_offset"] == os.path.getsize(t)), "it still captures"
        time.sleep(1.5)
        holders = subprocess.run(["/usr/sbin/lsof", "-t", lock], capture_output=True, text=True).stdout.split()
        assert [p for p in holders if int(p) != os.getpid()] == [] and ledger_rows(home) == 0, (
            "it leaves instead of queuing behind the lock"
        )


def test_a_resumed_session_is_no_longer_final():
    home, repo = fresh_home(31)
    t = transcript("t31.jsonl", "s31", "FIRST-PART " * 100, repo=repo)
    end = {"session_id": "s31", "transcript_path": t, "cwd": repo, "hook_event_name": "SessionEnd"}
    run_hook("end", end, env(home=home), cwd=repo)
    run_hook("start", dict(end, hook_event_name="SessionStart", source="resume"), env(home=home), cwd=repo)
    settle(home)
    calls = ledger_rows(home)  # after the resume's job
    assert sessions(home)[t]["ended"] is False, "a resume re-opens the session"
    for i in range(3):  # short turns after the resume: no longer a final tail each time
        with open(t, "a") as f:
            for role, text in (("user", f"tiny {i}"), ("assistant", "ok")):
                f.write(
                    json.dumps(
                        {
                            "type": role,
                            "message": {"content": text},
                            "timestamp": "2026-11-06T12:00:00Z",
                            "cwd": repo,
                            "gitBranch": "main",
                            "sessionId": "s31",
                        }
                    )
                    + "\n"
                )
        hook_sh("stop", stop_ev("s31", t, repo), env(home=home), repo)
        assert wait_for(lambda: sessions(home)[t]["cap_offset"] == os.path.getsize(t))
        settle(home)
    assert ledger_rows(home) == calls, "no call per short turn"


def test_a_compacted_session_waits_for_a_real_tail():
    home, repo = fresh_home(38)
    t = transcript("t38.jsonl", "s38", "WORK-BEFORE " * 100, repo=repo, age_s=3600)
    hook_sh("stop", stop_ev("s38", t, repo), env(home=home), repo)
    assert wait_for(lambda: sessions(home)[t]["distilled"] == sessions(home)[t]["conv_len"] > 0)
    settle(home)
    with open(t, "a") as f:
        f.write(
            json.dumps(
                {
                    "type": "assistant",
                    "message": {"content": "a short agent note"},
                    "timestamp": "2026-11-06T11:00:00Z",
                    "cwd": repo,
                    "gitBranch": "main",
                    "sessionId": "s38",
                }
            )
            + "\n"
        )
    run_hook(
        "start",
        {
            "session_id": "s38",
            "transcript_path": t,
            "cwd": repo,
            "hook_event_name": "SessionStart",
            "source": "compact",
        },
        env(home=home),
        cwd=repo,
    )
    e = sessions(home)[t]
    assert e["distilled"] < e["conv_len"] == e["compacted"], "a short agent-only tail waits; it isn't skipped"


def test_no_model_call_without_a_ledger_to_count_it():
    """The daily cap counts ledger rows, so a ledger that can't be read or written stops the calls."""
    calls = os.path.join(T, "noledger-calls")
    fake = os.path.join(T, "claude-noledger")
    with open(fake, "w") as f:
        f.write("#!/bin/sh\ncat > /dev/null\necho x >> '%s'\nprintf '%%s' '%s'\n" % (calls, json.dumps(OK)))
    os.chmod(fake, stat.S_IRWXU)
    out = drive(
        r"""
        r = repo("r")
        ts = [transcript(f"t{i}.jsonl", f"s{i}", r, f"WORK-{i} " * 200, age_s=3600) for i in range(3)]
        for i, t in enumerate(ts):
            register(t, f"s{i}", r, ended=True)
        open(nellie.config.LEDGER, "w").close()
        res = {}
        for mode in (0o400, 0o200):  # read-only, then write-only
            os.chmod(nellie.config.LEDGER, mode)
            nellie.jobs.run_distills()
            os.chmod(nellie.config.LEDGER, 0o600)
            later(5 * 3600)
            res[oct(mode)] = [ses(t)["last_error"] for t in ts]
        print(json.dumps(res))
    """,
        fake,
        daily_call_cap=2,
    )
    assert not os.path.exists(calls), ("no call without a ledger", out)
    assert all(e and "ledger" in e for errs in out.values() for e in errs), out


def test_a_compaction_marks_only_what_came_before_it():
    out = drive(r"""
        r = repo("r")
        t = transcript("t.jsonl", "s", r, "WORK-BEFORE " * 100, age_s=3600)
        register(t, "s", r)
        nellie.jobs.run_distills()
        register(t, "s", r, compacted=True, reopened=True)  # compacted with nothing pending
        transcript("t.jsonl", "s", r, "thanks")  # a short turn, some time later
        register(t, "s", r)
        nellie.jobs.run_distills()
        quiet = len([x for x in sids() if not x.startswith("consolidate:")])
        t2 = transcript("t2.jsonl", "s2", r, "LONG-WORK " * 100, age_s=3600)
        register(t2, "s2", r)
        real = nellie.distill.call
        def call_then_compact(prep, *a):  # the last turn before a compaction lands while a call runs
            out = real(prep, *a)
            if not os.path.exists(t2 + ".done"):
                open(t2 + ".done", "w").close()
                transcript("t2.jsonl", "s2", r, "DECIDED: ship it")
                register(t2, "s2", r, compacted=True, reopened=True)
            return out
        nellie.distill.call = call_then_compact
        nellie.jobs.run_distills()
        e = ses(t2)
        print(json.dumps({"quiet": quiet, "t2": [e["distilled"], e["conv_len"]], "calls": len([x for x in sids() if not x.startswith("consolidate:")])}))
    """)
    assert out["quiet"] == 1, ("a compaction with nothing pending makes no later short turn final", out)
    assert out["t2"][0] == out["t2"][1] and out["calls"] == 3, ("the turn before the compaction is distilled", out)


def test_a_commit_that_fails_midway_is_never_applied_twice():
    out = drive(r"""
        r = repo("r")
        t = transcript("t.jsonl", "s", r, "WORK " * 200, age_s=3600)
        pd = register(t, "s", r, ended=True)
        sd = os.path.join(pd, "sessions")
        os.chmod(sd, 0o555)  # the archive's card can't be rewritten (appends still work)
        try:
            for _ in range(3):
                nellie.jobs.run_distills()
                later(5 * 3600)
        finally:
            os.chmod(sd, 0o755)
        mp = os.path.join(pd, "memory.md")
        print(json.dumps({"facts": open(mp).read().count("ship the plugin") if os.path.exists(mp) else 0,
                          "calls": ledger()}))
    """)
    assert out["facts"] == 0 and out["calls"] == ["error"] * 3, ("nothing half-applied, so nothing applied twice", out)


def test_an_unwritable_ledger_never_repeats_a_call():
    calls = os.path.join(T, "ledger-calls")
    fake = os.path.join(T, "claude-counted")
    with open(fake, "w") as f:  # the ledger breaks while the call runs
        f.write(
            '#!/bin/sh\nf=$(mktemp)\ncat > "$f"\nchmod 0 "$HOME/.nellie/ledger.tsv"\n'
            "echo distill >> '%s'\nrm -f \"$f\"\nprintf '%%s' '%s'\n" % (calls, json.dumps(OK))
        )
    os.chmod(fake, stat.S_IRWXU)
    out = drive(
        r"""
        r = repo("r")
        t = transcript("t.jsonl", "s", r, "WORK " * 200, age_s=3600)
        register(t, "s", r, ended=True)
        open(nellie.config.LEDGER, "w").close()
        try:
            for _ in range(3):
                nellie.jobs.run_distills()
                os.chmod(nellie.config.LEDGER, 0o600)
                later(5 * 3600)
        finally:
            os.chmod(nellie.config.LEDGER, 0o600)
        print(json.dumps({"done": ses(t)["distilled"] == ses(t)["conv_len"] > 0}))
    """,
        fake,
    )
    assert out["done"] and open(calls).read().split() == ["distill"], (
        out,
        "the distill: kept, never repeated",
    )
    bad = os.path.join(T, "claude-ledger-bad")
    with open(bad, "w") as f:
        f.write(
            "#!/bin/sh\ncat > /dev/null\nchmod 0 \"$HOME/.nellie/ledger.tsv\"\nprintf '%%s' '%s'\n"
            % json.dumps({"is_error": True, "result": "structured output retries exhausted"})
        )
    os.chmod(bad, stat.S_IRWXU)
    out = drive(
        r"""
        r = repo("r")
        t = transcript("t.jsonl", "s", r, "BAD " * 200, age_s=3600)
        register(t, "s", r, ended=True)
        open(nellie.config.LEDGER, "w").close()
        try:
            nellie.jobs.run_distills()
        finally:
            os.chmod(nellie.config.LEDGER, 0o600)
        print(json.dumps({"fails": ses(t)["fails"], "waits": ses(t)["next_attempt"] > time.time()}))
    """,
        bad,
    )
    assert out == {"fails": 1, "waits": True}, ("a failed call is still recorded", out)


def test_a_session_end_job_distills_its_projects_older_text_first():
    """Older text waiting in the same project goes before the session that just ended: distilled after it, an old
    excerpt would re-add work the new one finished. Its archive is already captured, so its tail waits a job."""
    out = drive(r"""
        r = repo("r")
        for i in range(6):  # older ended sessions still waiting, e.g. after a pause
            t = transcript(f"old{i}.jsonl", f"so{i}", r, f"OLD-{i} " * 200, age_s=7200 + i)
            register(t, f"so{i}", r, ended=True)
        tj = transcript("just.jsonl", "sj", r, "JUST-ENDED " * 200)
        register(tj, "sj", r, ended=True)
        nellie.jobs.distill_all(tj)
        first = {"just": ses(tj)["distilled"] > 0, "calls": len(ledger())}
        nellie.jobs.distill_all(tj)
        print(json.dumps(dict(first, later=ses(tj)["distilled"] == ses(tj)["conv_len"] > 0)))
    """)
    assert not out["just"] and out["calls"] == 6 and out["later"], out
