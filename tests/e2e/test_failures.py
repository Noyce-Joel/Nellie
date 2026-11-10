"""Failed model calls: strikes, skips, back-off, outages and pauses."""

import json
import os
import stat
import subprocess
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
    nellie,
    picky_claude,
    run_hook,
    sessions,
    settle,
    stop_ev,
    transcript,
    wait_for,
)


def poke(home, fn):
    """Edit state.v2.json the way a job would: under its lock, atomically."""
    import fcntl

    m = os.path.join(home, ".nellie")
    with open(os.path.join(m, "lock.state"), "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        st = json.load(open(os.path.join(m, "state.v2.json")))
        fn(st)
        with open(os.path.join(m, "state.v2.json.tmp"), "w") as f:
            json.dump(st, f)
        os.replace(os.path.join(m, "state.v2.json.tmp"), os.path.join(m, "state.v2.json"))


def unblock(st):
    for e in st["sessions"].values():
        e["next_attempt"] = 0


TIMEOUT_DRIVER = r"""
import json, os, sys
here, repo, ta, tb = sys.argv[1:5]
sys.path.insert(0, here)
import nellie.archive, nellie.capture, nellie.cli, nellie.config, nellie.disk, nellie.distill, nellie.github, nellie.inject, nellie.jobs, nellie.llm, nellie.memory, nellie.projects, nellie.redact, nellie.rules, nellie.schedule, nellie.transcripts
nellie.llm.CALL_TIMEOUT_S = 1
pdir = nellie.projects.project_dir(nellie.projects.repo_root(repo))
for t, sid in ((ta, "s32a"), (tb, "s32b")):
    nellie.capture.capture_session(t, sid, os.path.basename(pdir), pdir, (), ended=True, root=repo)
nellie.jobs.run_distills()
first = nellie.schedule.load()["sessions"][tb]
for _ in range(2):
    with nellie.schedule.lock():
        st = nellie.schedule.load()
        st["sessions"][ta]["next_attempt"] = 0
        nellie.config.save(nellie.config.STATE2, st)
    nellie.jobs.run_distills()
st = nellie.schedule.load()
print(json.dumps({"b_after_first": first["distilled"] == first["conv_len"] > 0, "a": st["sessions"][ta]}))
"""


def test_a_usage_limit_pauses_everything_without_a_strike():
    home, repo = fresh_home(19)
    reset = int(time.time()) + 3 * 3600
    limit = counting_claude("claude-limit19", result_error=f"Claude AI usage limit reached|{reset}")
    t = transcript("t19.jsonl", "s19", "LIMITED " * 200, repo=repo)
    end = {"session_id": "s19", "transcript_path": t, "cwd": repo, "hook_event_name": "SessionEnd"}
    run_hook("end", end, env(claude=limit, home=home), cwd=repo)
    st = json.load(open(os.path.join(home, ".nellie", "state.v2.json")))
    assert st["pause_until"] == reset and st["sessions"][t]["fails"] == 0, "paused until the reset; no strike"
    run_hook("end", end, env(home=home), cwd=repo)
    assert ledger_rows(home) == 1, "nothing is called while paused"
    assert '"paused_until"' in nellie("status", e=env(home=home), cwd=repo)
    nellie("retry", e=env(home=home), cwd=repo)
    run_hook("end", end, env(home=home), cwd=repo)
    assert sessions(home)[t]["distilled"] == sessions(home)[t]["conv_len"] and ledger_rows(home) == 2


def test_a_bad_span_strikes_only_its_session_then_is_skipped():
    home, repo = fresh_home(20)
    fake = counting_claude("claude-bad20", bad_marker="BAD-SPAN")
    bad = transcript("t20a.jsonl", "s20a", "BAD-SPAN " * 200, repo=repo)
    good = transcript("t20b.jsonl", "s20b", "GOOD-SPAN " * 200, repo=repo, age_s=3600)
    hook_sh("stop", stop_ev("s20b", good, repo), env(claude=fake, home=home), repo)  # registers and captures good
    assert wait_for(lambda: sessions(home)[good]["distilled"] == sessions(home)[good]["conv_len"] > 0)
    st_path = os.path.join(home, ".nellie", "state.v2.json")
    end = {"session_id": "s20a", "transcript_path": bad, "cwd": repo, "hook_event_name": "SessionEnd"}
    for strike in (1, 2, 3):
        with open(good, "a") as f:  # the other session keeps working, so its calls succeed between the failures
            f.write(
                json.dumps(
                    {
                        "type": "user",
                        "message": {"content": f"MORE-GOOD-{strike} " * 100},
                        "sessionId": "s20b",
                        "cwd": repo,
                        "timestamp": "2026-11-06T11:00:00Z",
                        "gitBranch": "main",
                    }
                )
                + "\n"
            )
        os.utime(good, (time.time() - 3600, time.time() - 3600))
        run_hook("end", end, env(claude=fake, home=home), cwd=repo)
        st = json.load(open(st_path))
        if strike < 3:
            assert st["sessions"][bad]["fails"] == strike and st["sessions"][bad]["next_attempt"] > time.time()
            st["sessions"][bad]["next_attempt"] = 0  # don't wait out the back-off
            with open(st_path + ".tmp", "w") as f:
                json.dump(st, f)
            os.replace(st_path + ".tmp", st_path)
        assert st["sessions"][good]["distilled"] == st["sessions"][good]["conv_len"] > 0, "the other session proceeds"
        assert not st.get("pause_until"), "a bad span alone never pauses everything"
    e = st["sessions"][bad]
    assert e["distilled"] == e["conv_len"] and len(e["skipped"]) == 1, "after 3 strikes the span is skipped"
    pdir = os.path.join(home, ".nellie", "projects", os.path.realpath(repo).lstrip("/").replace("/", "-"))
    msg = json.load(open(os.path.join(pdir, "inject.json")))["systemMessage"]
    assert "skipped" in msg and "failing" not in msg, ("a skipped span is no longer failing", msg)
    assert "BAD-SPAN" in open(e["archive"]).read(), "its text stays searchable"


def test_three_failures_in_a_row_pause_everything():
    home, repo = fresh_home(21)
    fake = counting_claude("claude-broken21", result_error="something unrecognised went wrong")
    ts = [transcript(f"t21{i}.jsonl", f"s21{i}", f"WORK-{i} " * 200, repo=repo, age_s=3600) for i in range(3)]
    for i, t in enumerate(ts[:2]):
        hook_sh("stop", stop_ev(f"s21{i}", t, repo), env(claude=fake, home=home), repo)
    time.sleep(2)
    end = {"session_id": "s212", "transcript_path": ts[2], "cwd": repo, "hook_event_name": "SessionEnd"}
    run_hook("end", end, env(claude=fake, home=home), cwd=repo)
    st = json.load(open(os.path.join(home, ".nellie", "state.v2.json")))
    assert st.get("pause_until", 0) > time.time(), "an unrecognised outage still stops the calls"
    assert ledger_rows(home) == 3


def test_a_span_that_always_times_out_is_struck_while_others_proceed():
    home, repo = fresh_home(32)
    slow = os.path.join(T, "claude-slow32")
    with open(slow, "w") as f:
        f.write(
            '#!/bin/sh\nf=$(mktemp)\ncat > "$f"\nif grep -q SLOW-SPAN "$f"; then sleep 5; fi\nrm -f "$f"\n'
            "printf '%%s' '%s'\n" % json.dumps(OK)
        )
    os.chmod(slow, stat.S_IRWXU)
    ta = transcript("t32a.jsonl", "s32a", "SLOW-SPAN " * 100, repo=repo, age_s=7200)
    tb = transcript("t32b.jsonl", "s32b", "FAST-SPAN " * 100, repo=repo, age_s=3600)
    driver = os.path.join(T, "timeout_driver.py")
    with open(driver, "w") as f:
        f.write(TIMEOUT_DRIVER)
    r = subprocess.run(
        ["/usr/bin/python3", "-I", driver, PLUGIN, repo, ta, tb],
        capture_output=True,
        text=True,
        env=env(claude=slow, home=home),
        timeout=120,
    )
    out = json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else {}
    assert out.get("b_after_first"), ("the other session is distilled in the same run", r.stderr[-400:])
    assert len(out["a"]["skipped"]) == 1, "a span that always times out is struck, then skipped"
    assert "timed out" in out["a"]["skipped"][0][2], ("a readable reason, not the argv", out["a"]["skipped"])


def test_a_missing_claude_binary_waits_without_striking_or_pausing():
    home, repo = fresh_home(33)
    t = transcript("t33.jsonl", "s33", "NO-BINARY " * 100, repo=repo)
    run_hook(
        "end",
        {"session_id": "s33", "transcript_path": t, "cwd": repo, "hook_event_name": "SessionEnd"},
        env(claude="/nonexistent/claude", home=home),
        cwd=repo,
    )
    st = json.load(open(os.path.join(home, ".nellie", "state.v2.json")))
    e = st["sessions"][t]
    assert st.get("pause_until", 0) < time.time(), "a job with no binary (one run by hand) never pauses the others"
    assert e["fails"] == 0 and not e.get("last_error") and e["distilled"] < e["conv_len"], ("the text just waits", e)
    assert ledger_rows(home) == 0, "no call ran, so none is counted"


def test_outages_pause_and_strike_at_most_once_a_pause():
    home, repo = fresh_home(34)
    for n, message in enumerate(
        (
            "API Error: 503 Service Unavailable",
            "Connection error.",
            "Unable to connect to API. Check your internet connection",
        )
    ):
        down = counting_claude(f"claude-down34{n}", result_error=message)
        t = transcript(f"t34{n}.jsonl", f"s34{n}", "DURING-OUTAGE " * 100, repo=repo)
        run_hook(
            "end",
            {"session_id": f"s34{n}", "transcript_path": t, "cwd": repo, "hook_event_name": "SessionEnd"},
            env(claude=down, home=home),
            cwd=repo,
        )
        st = json.load(open(os.path.join(home, ".nellie", "state.v2.json")))
        assert st["pause_until"] > time.time() and st["sessions"][t]["fails"] == 0, (message, "systemic: no strike")
        poke(home, lambda st: st.update(pause_until=0, consecutive_failures=0))
    odd = counting_claude("claude-odd34", result_error="something nobody has seen before")
    ts = [transcript(f"t34{x}.jsonl", f"s34{x}", "UNKNOWN-OUTAGE " * 100, repo=repo) for x in "xyz"]
    ends = [
        {"session_id": f"s34{x}", "transcript_path": t, "cwd": repo, "hook_event_name": "SessionEnd"}
        for x, t in zip("xyz", ts)
    ]
    for end in ends:  # three different spans fail in a row: an outage whose text nobody recognised
        run_hook("end", end, env(claude=odd, home=home), cwd=repo)
    calls, s = ledger_rows(home), sessions(home)
    assert json.load(open(os.path.join(home, ".nellie", "state.v2.json")))["pause_until"] > time.time()
    assert [s[t]["fails"] for t in ts] == [1, 1, 1]
    poke(home, lambda st: (st.update(pause_until=0), [st["sessions"][t].update(next_attempt=0) for t in ts]))
    run_hook("end", ends[0], env(claude=odd, home=home), cwd=repo)
    s = sessions(home)
    assert ledger_rows(home) == calls + 1, "while it lasts, one call (a probe) per pause"
    assert sum(s[t]["fails"] for t in ts) == 4 and not any(s[t]["skipped"] for t in ts), "it strikes one span at a time"


def test_one_bad_memory_file_does_not_stop_other_repos():
    home, repo_x = fresh_home(35)
    repo_y = os.path.join(T, "repo35y")
    os.makedirs(os.path.join(repo_y, ".git"))
    key_x = os.path.realpath(repo_x).lstrip("/").replace("/", "-")
    pdir_x = os.path.join(home, ".nellie", "projects", key_x)
    os.makedirs(pdir_x)
    with open(os.path.join(pdir_x, "memory.md"), "wb") as f:
        f.write(b"# Memory: x\n\n## Open work\n- [o1] 2026-11-01 \xc2\xb7 caf\xe9 latin-1 edit\n")
    tx = transcript("t35x.jsonl", "s35x", "IN-X " * 200, repo=repo_x, age_s=7200)
    hook_sh(
        "end",
        {"session_id": "s35x", "transcript_path": tx, "cwd": repo_x, "hook_event_name": "SessionEnd"},
        env(home=home),
        repo_x,
    )
    settle(home)
    ty = transcript("t35y.jsonl", "s35y", "IN-Y " * 200, repo=repo_y)
    run_hook(
        "end",
        {"session_id": "s35y", "transcript_path": ty, "cwd": repo_y, "hook_event_name": "SessionEnd"},
        env(home=home),
        cwd=repo_y,
    )
    s = sessions(home)
    assert s[ty]["distilled"] == s[ty]["conv_len"] > 0, "repo Y still distills"
    assert s[tx]["fails"] == 0 and "Unicode" in s[tx]["last_error"], "repo X's error is recorded, not struck"
    assert json.load(open(os.path.join(home, ".nellie", "status.json"))).get("last_success") == ty, (
        "the job still finishes: digests and status.json"
    )


def test_a_skipped_span_ends_where_it_first_failed():
    home, repo = fresh_home(36)
    fake = counting_claude("claude-bad36", bad_marker="BAD-SPAN")
    t = transcript("t36.jsonl", "s36", "BAD-SPAN " * 100, repo=repo)
    end = {"session_id": "s36", "transcript_path": t, "cwd": repo, "hook_event_name": "SessionEnd"}
    run_hook("end", end, env(claude=fake, home=home), cwd=repo)
    first_end = sessions(home)[t]["conv_len"]
    with open(t, "a") as f:  # the session goes on after the first failure
        f.write(
            json.dumps(
                {
                    "type": "user",
                    "message": {"content": "LATER-GOOD " * 100},
                    "timestamp": "2026-11-06T11:00:00Z",
                    "cwd": repo,
                    "gitBranch": "main",
                    "sessionId": "s36",
                }
            )
            + "\n"
        )
    for _ in range(2):  # one span failing again doesn't trip the breaker; another session succeeds meanwhile
        poke(home, lambda st: (unblock(st), st.update(last_ok=time.time())))
        run_hook("end", end, env(claude=fake, home=home), cwd=repo)
    e = sessions(home)[t]
    assert [s[:2] for s in e["skipped"]] == [[0, first_end]] and e["distilled"] == first_end, e["skipped"]
    poke(home, unblock)
    run_hook("end", end, env(claude=fake, home=home), cwd=repo)
    assert sessions(home)[t]["distilled"] == sessions(home)[t]["conv_len"], "the later text is distilled on its own"


def test_a_strike_before_a_success_does_not_bound_a_later_skip():
    home, repo = fresh_home(39)
    flag, fake = os.path.join(T, "flaky39.once"), os.path.join(T, "claude-flaky39")
    fail = json.dumps({"is_error": True, "result": "structured output retries exhausted"})
    with open(fake, "w") as f:  # FLAKY fails once, BAD-LATER always
        f.write(
            '#!/bin/sh\nf=$(mktemp)\ncat > "$f"\nif grep -q BAD-LATER "$f" || { grep -q FLAKY "$f" && '
            "[ ! -e '%s' ] && touch '%s'; }; then rm -f \"$f\"; printf '%%s' '%s'; exit 0; fi\nrm -f \"$f\"\n"
            "printf '%%s' '%s'\n" % (flag, flag, fail, json.dumps(OK))
        )
    os.chmod(fake, stat.S_IRWXU)
    t = transcript("t39.jsonl", "s39", "FLAKY " * 100, repo=repo)
    end = {"session_id": "s39", "transcript_path": t, "cwd": repo, "hook_event_name": "SessionEnd"}
    between = lambda st: (unblock(st), st.update(consecutive_failures=0, last_ok=time.time()))  # noqa: E731
    run_hook("end", end, env(claude=fake, home=home), cwd=repo)
    poke(home, between)
    run_hook("end", end, env(claude=fake, home=home), cwd=repo)
    first = sessions(home)[t]["distilled"]
    assert first == sessions(home)[t]["conv_len"] > 0, "struck once, then distilled"
    with open(t, "a") as f:
        f.write(
            json.dumps(
                {
                    "type": "user",
                    "message": {"content": "BAD-LATER " * 100},
                    "timestamp": "2026-11-06T11:00:00Z",
                    "cwd": repo,
                    "gitBranch": "main",
                    "sessionId": "s39",
                }
            )
            + "\n"
        )
    for _ in range(3):
        poke(home, between)
        run_hook("end", end, env(claude=fake, home=home), cwd=repo)
    e = sessions(home)[t]
    assert [s[:2] for s in e["skipped"]] == [[first, e["conv_len"]]] and e["distilled"] == e["conv_len"], e["skipped"]


def test_model_none_clears_a_stale_pause_warning():
    home, repo = fresh_home(37)
    limit = counting_claude("claude-limit37", result_error=f"Claude AI usage limit reached|{int(time.time()) + 7200}")
    t = transcript("t37.jsonl", "s37", "BEFORE-NONE " * 100, repo=repo)
    end = {"session_id": "s37", "transcript_path": t, "cwd": repo, "hook_event_name": "SessionEnd"}
    run_hook("end", end, env(claude=limit, home=home), cwd=repo)
    pdir = os.path.join(home, ".nellie", "projects", os.path.realpath(repo).lstrip("/").replace("/", "-"))
    assert "paused" in json.load(open(os.path.join(pdir, "inject.json"))).get("systemMessage", "")
    with open(t, "a") as f:
        f.write(
            json.dumps(
                {
                    "type": "user",
                    "message": {"content": "AFTER-NONE " * 100},
                    "timestamp": "2026-11-06T11:00:00Z",
                    "cwd": repo,
                    "gitBranch": "main",
                    "sessionId": "s37",
                }
            )
            + "\n"
        )
    run_hook("end", end, env(home=home, model="none"), cwd=repo)
    inject = os.path.join(pdir, "inject.json")  # no memory and nothing to warn about: no file at all
    assert "systemMessage" not in (json.load(open(inject)) if os.path.exists(inject) else {}), (
        "with no model calls nothing is paused or failing"
    )


def test_two_bad_spans_never_starve_a_healthy_session():
    claude = picky_claude("claude-two-bad", ["BAD-A", "BAD-B"])
    out = drive(
        r"""
        r = repo("r")
        ta = transcript("a.jsonl", "sa", r, "BAD-A alpha " * 100, age_s=7200)
        tb = transcript("b.jsonl", "sb", r, "BAD-B beta " * 100, age_s=7100)
        register(ta, "sa", r, ended=True)
        register(tb, "sb", r, ended=True)
        nellie.jobs.run_distills()
        later(16 * 60)
        nellie.jobs.run_distills()  # A, B, A: three different spans in a row trip the breaker
        tripped = paused()
        tc = transcript("c.jsonl", "sc", r, "GOOD parser work " * 100)
        register(tc, "sc", r, ended=True)
        for _ in range(36):  # 3 h of jobs, one every 5 minutes
            later(5 * 60)
            nellie.jobs.run_distills()
        print(json.dumps({"tripped": tripped, "c": ses(tc)["distilled"] == ses(tc)["conv_len"] > 0,
                          "a": ses(ta)["skipped"], "b": ses(tb)["skipped"]}))
    """,
        claude,
    )
    assert out["tripped"], out
    assert out["c"], ("the healthy session is distilled", out)
    assert len(out["a"]) == len(out["b"]) == 1, ("both bad spans are skipped in the end", out)


def test_a_broken_memory_md_holds_back_only_its_own_repo():
    out = drive(r"""
        rx, ry = repo("x"), repo("y")
        px = nellie.projects.project_dir(nellie.projects.repo_root(rx))
        os.makedirs(px, exist_ok=True)  # project_dir makes the folder now (its id.json)
        with open(os.path.join(px, "memory.md"), "wb") as f:  # saved as latin-1 by an editor, the bad byte at 403
            f.write(b"# Memory: x\n\n" + b"a" * 390 + b"\xe9\n")
        tx = [transcript(f"x{i}.jsonl", f"sx{i}", rx, f"IN-X-{i} " * 200, age_s=7200) for i in range(3)]
        for i, t in enumerate(tx):
            register(t, f"sx{i}", rx, ended=True)
        ty = transcript("y.jsonl", "sy", ry, "IN-Y " * 200, age_s=3600)
        register(ty, "sy", ry, ended=True)
        nellie.jobs.run_distills()
        print(json.dumps({"y": ses(ty)["distilled"] == ses(ty)["conv_len"] > 0, "paused": paused(), "calls": sids(),
                          "x": [[ses(t)["fails"], ses(t)["skipped"], ses(t)["distilled"]] for t in tx],
                          "error": ses(tx[0])["last_error"], "warn": inject(px).get("systemMessage", "")}))
    """)
    assert out["y"] and not out["paused"] and out["calls"] == ["sy"], (
        "the other repo goes on; no outage",
        out,
    )
    assert out["x"] == [[0, [], 0]] * 3 and "position 403" in out["error"], ("held back, never struck or skipped", out)
    assert "memory.md" in out["warn"], ("its digest says why", out)


def test_a_memory_folder_that_cannot_be_written_holds_back_only_its_repo():
    out = drive(r"""
        rx, ry = repo("x"), repo("y")
        tx = transcript("x.jsonl", "sx", rx, "IN-X " * 200, age_s=7200)
        px = register(tx, "sx", rx, ended=True)
        ty = transcript("y.jsonl", "sy", ry, "IN-Y " * 200, age_s=3600)
        register(ty, "sy", ry, ended=True)
        os.chmod(px, 0o555)  # sessions/ inside still takes the archive; memory.md can't be written
        try:
            nellie.jobs.run_distills()
            nellie.jobs.run_distills()  # the next job doesn't pay for another call: x waits
        finally:
            os.chmod(px, 0o755)
        print(json.dumps({"y": ses(ty)["distilled"] == ses(ty)["conv_len"] > 0, "paused": paused(),
                          "x": [ses(tx)["fails"], ses(tx)["distilled"]], "error": ses(tx)["last_error"],
                          "calls": sorted(ledger()), "finished": json.load(open(nellie.config.STATUS)).get("last_success") == ty}))
    """)
    assert out["y"] and not out["paused"] and out["x"] == [0, 0], ("not an outage, not the span's fault", out)
    assert out["finished"], ("x's digest can't be written either; the job still finishes", out)
    assert "Permission" in out["error"] and out["calls"] == ["error", "ok"], (
        "x's call still counts",
        out,
    )


def test_a_memory_md_that_cannot_be_read_is_never_written_over():
    out = drive(r"""
        r = repo("r")
        t = transcript("t.jsonl", "s", r, "WORK " * 200, age_s=7200)
        pd = register(t, "s", r, ended=True)
        mp = os.path.join(pd, "memory.md")
        os.symlink(os.path.join(W, "unmounted", "memory.md"), mp)  # a vault on a volume that isn't mounted
        nellie.jobs.run_distills()
        link = os.path.islink(mp)
        os.remove(mp)
        with open(mp, "w") as f:
            f.write("# Memory: r\n\nkeep this\n")
        os.chmod(mp, 0)
        later(5 * 3600)
        nellie.jobs.run_distills()
        os.chmod(mp, 0o600)
        print(json.dumps({"link": link, "kept": "keep this" in open(mp).read(), "distilled": ses(t)["distilled"],
                          "calls": sids()}))
    """)
    assert out["link"] and out["kept"], ("never written over", out)
    assert out["distilled"] == 0 and out["calls"] == [], (
        "held back until it can be read",
        out,
    )


def test_numbers_and_prose_in_a_failure_are_not_an_outage():
    numbers = picky_claude(
        "claude-numbers",
        ["NUM-SPAN"],
        error="Error: the file has 403 lines and 529 TODOs, key sk-ant-" + "A1b2C3d4" * 4,
    )  # and a key in a failure is stored redacted
    prose = os.path.join(T, "claude-prose")
    with open(prose, "w") as f:  # prose about rate limits instead of the structured output
        f.write(
            "#!/bin/sh\ncat > /dev/null\nprintf '%%s' '%s'\n"
            % json.dumps({"is_error": False, "result": "We hit the API rate limit and an overloaded queue."})
        )
    os.chmod(prose, stat.S_IRWXU)
    for claude in (numbers, prose):
        out = drive(
            r"""
            r = repo("r")
            t = transcript("t.jsonl", "s", r, "NUM-SPAN " * 200, age_s=3600)
            register(t, "s", r, ended=True)
            nellie.jobs.run_distills()
            print(json.dumps({"fails": ses(t)["fails"], "paused": paused(),
                              "leak": "A1b2C3d4" in ses(t)["last_error"] + json.dumps(nellie.disk.load(nellie.config.STATUS, {}))}))
        """,
            claude,
        )
        assert out == {"fails": 1, "paused": False, "leak": False}, (os.path.basename(claude), out)


def test_a_reset_time_already_past_still_pauses():
    limit = counting_claude("claude-old-limit", result_error=f"Claude AI usage limit reached|{int(time.time()) - 3600}")
    out = drive(
        r"""
        r = repo("r")
        ts = [transcript(f"t{i}.jsonl", f"s{i}", r, f"WORK-{i} " * 200, age_s=7200) for i in range(3)]
        for i, t in enumerate(ts):
            register(t, f"s{i}", r, ended=True)
        nellie.jobs.run_distills()
        nellie.jobs.run_distills()
        print(json.dumps({"calls": len(ledger()), "paused": paused()}))
    """,
        limit,
    )
    assert out["paused"] and out["calls"] == 1, out


def test_the_failing_warning_belongs_to_the_failing_repo():
    claude = picky_claude("claude-y-fails", ["IN-Y"])
    out = drive(
        r"""
        rx, ry = repo("x"), repo("y")
        tx = transcript("x.jsonl", "sx", rx, "IN-X " * 200, age_s=7200)
        px = register(tx, "sx", rx, ended=True)
        ty = transcript("y.jsonl", "sy", ry, "IN-Y " * 200, age_s=3600)
        py = register(ty, "sy", ry, ended=True)
        nellie.jobs.run_distills()
        print(json.dumps({"x": inject(px).get("systemMessage", ""), "y": inject(py).get("systemMessage", "")}))
    """,
        claude,
    )
    assert "failing" not in out["x"] and "failing" in out["y"], out


def test_an_unrecognised_outage_skips_nothing_until_a_call_succeeds():
    flag = os.path.join(T, "outage.on")
    open(flag, "w").close()
    fake = os.path.join(T, "claude-outage")
    with open(fake, "w") as f:  # while the outage lasts every call fails with a text nobody recognises
        f.write(
            "#!/bin/sh\ncat > /dev/null\nif [ -e '%s' ]; then printf '%%s' '%s'; else printf '%%s' '%s'; fi\n"
            % (flag, json.dumps({"is_error": True, "result": "something nobody has seen before"}), json.dumps(OK))
        )
    os.chmod(fake, stat.S_IRWXU)
    out = drive(
        r"""
        r = repo("r")
        t = transcript("t.jsonl", "s", r, "TURN-0 " * 600, age_s=3600)
        register(t, "s", r)
        for i in range(1, 37):  # 3 h of one busy session: a turn and a job every 5 minutes
            later(5 * 60)
            transcript("t.jsonl", "s", r, f"TURN-{i} " * 600, age_s=3600)
            register(t, "s", r)
            nellie.jobs.run_distills()
        during = ses(t)["skipped"]
        os.remove("FLAG_PATH")  # the outage ends
        for _ in range(6):
            later(4 * 3600)
            nellie.jobs.run_distills()
        e = ses(t)
        print(json.dumps({"during": during, "after": e["skipped"], "done": e["distilled"] == e["conv_len"]}))
    """.replace("FLAG_PATH", flag),
        fake,
    )
    assert out["during"] == [] and out["after"] == [] and out["done"], out


def test_a_lone_bad_span_is_skipped_after_a_day():
    claude = picky_claude("claude-lone-bad", ["LONE-BAD"])
    out = drive(
        r"""
        r = repo("r")
        t = transcript("t.jsonl", "s", r, "LONE-BAD " * 200, age_s=3600)
        register(t, "s", r, ended=True)
        for _ in range(8):  # a day of jobs, every 4 h, with no other session to succeed
            nellie.jobs.run_distills()
            later(4 * 3600)
        nellie.jobs.run_distills()
        skipped, calls = ses(t)["skipped"], len(ledger())
        transcript("t.jsonl", "s", r, "LONE-BAD again " * 200, age_s=3600)
        register(t, "s", r)
        for _ in range(3):  # the next span fails too, within a few hours: its own day starts now
            later(2 * 3600)
            nellie.jobs.run_distills()
        print(json.dumps({"skipped": skipped, "calls": calls, "then": ses(t)["skipped"]}))
    """,
        claude,
    )
    assert len(out["skipped"]) == 1 and out["calls"] <= 9 and out["then"] == out["skipped"], out


def test_a_later_bad_span_gets_its_own_day():
    flag, fake = os.path.join(T, "own-day.once"), os.path.join(T, "claude-own-day")
    fail = json.dumps({"is_error": True, "result": "structured output retries exhausted"})
    with open(fake, "w") as f:  # FLAKY fails once, BAD-LATER always
        f.write(
            '#!/bin/sh\nf=$(mktemp)\ncat > "$f"\nif grep -q BAD-LATER "$f" || { grep -q FLAKY "$f" && '
            "[ ! -e '%s' ] && touch '%s'; }; then rm -f \"$f\"; printf '%%s' '%s'; exit 0; fi\nrm -f \"$f\"\n"
            "printf '%%s' '%s'\n" % (flag, flag, fail, json.dumps(OK))
        )
    os.chmod(fake, stat.S_IRWXU)
    out = drive(
        r"""
        r = repo("r")
        t = transcript("t.jsonl", "s", r, "FLAKY " * 200, age_s=3600)
        register(t, "s", r, ended=True)
        nellie.jobs.run_distills()  # a strike, then a success
        later(3600)
        nellie.jobs.run_distills()
        later(25 * 3600)
        transcript("t.jsonl", "s", r, "BAD-LATER " * 200, age_s=3600)
        register(t, "s", r)
        for _ in range(3):  # a new span fails three times within a few hours, with no other session
            nellie.jobs.run_distills()
            later(2 * 3600)
        print(json.dumps({"skipped": ses(t)["skipped"], "fails": ses(t)["fails"]}))
    """,
        fake,
    )
    assert out == {"skipped": [], "fails": 3}, ("its day counts from its own first failure", out)


def test_a_pause_note_only_where_text_waits():
    limit = picky_claude("claude-b-limit", ["IN-B"], error=f"Claude AI usage limit reached|{int(time.time()) + 7200}")
    out = drive(
        r"""
        ra, rb = repo("a"), repo("b")
        ta = transcript("a.jsonl", "sa", ra, "IN-A " * 200, age_s=7200)
        pa = register(ta, "sa", ra, ended=True)
        tb = transcript("b.jsonl", "sb", rb, "IN-B " * 200, age_s=3600)
        pb = register(tb, "sb", rb, ended=True)
        nellie.jobs.run_distills()
        print(json.dumps({"a": inject(pa).get("systemMessage", ""), "b": inject(pb).get("systemMessage", "")}))
    """,
        limit,
    )
    assert "paused" not in out["a"] and "paused" in out["b"], out


def test_retry_forgets_a_cause_you_fixed():
    out = drive(r"""
        r = repo("x")
        px = nellie.projects.project_dir(nellie.projects.repo_root(r))
        os.makedirs(px, exist_ok=True)  # project_dir makes the folder now (its id.json)
        mp = os.path.join(px, "memory.md")
        with open(mp, "wb") as f:
            f.write(b"# Memory: x\n\n\xe9\n")
        t = transcript("t.jsonl", "s", r, "IN-X " * 200, age_s=3600)
        register(t, "s", r, ended=True)
        nellie.jobs.run_distills()
        before = inject(px).get("systemMessage", "")
        with open(mp, "w") as f:  # you fix it, then run retry, as the digest says
            f.write("# Memory: x\n")
        nellie.cli.retry()
        print(json.dumps({"before": before, "after": inject(px).get("systemMessage", "")}))
    """)
    assert "can't be read" in out["before"] and not out["after"], out


def test_a_pause_of_days_shows_its_date():
    reset = int(time.time()) + 3 * 86400  # a weekly limit
    limit = picky_claude("claude-weekly", ["IN-W"], error=f"Claude AI usage limit reached|{reset}")
    out = drive(
        r"""
        r = repo("w")
        pw = register(transcript("w.jsonl", "sw", r, "IN-W " * 200, age_s=3600), "sw", r, ended=True)
        nellie.jobs.run_distills()
        print(json.dumps({"note": inject(pw).get("systemMessage", "")}))
    """,
        limit,
    )
    assert time.strftime("paused until %Y-%m-%d %H:%M", time.localtime(reset)) in out["note"], out
