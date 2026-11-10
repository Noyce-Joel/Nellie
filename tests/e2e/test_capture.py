"""Stop and SessionEnd capture: archives, offsets, races and slices."""

import glob
import json
import os
import stat
import subprocess
import time

from harness import (
    BAD,
    OK,
    PLUGIN,
    T,
    drive,
    env,
    fresh_home,
    hook_sh,
    nellie,
    picky_claude,
    recording_claude,
    run_hook,
    sessions,
    stop_ev,
    transcript,
    wait_for,
)

RACE_DRIVER = r"""
import json, os, subprocess, sys, time
here, repo, t, mode = sys.argv[1:5]
sys.path.insert(0, here)
import nellie.archive, nellie.capture, nellie.cli, nellie.config, nellie.disk, nellie.distill, nellie.github, nellie.inject, nellie.jobs, nellie.llm, nellie.memory, nellie.projects, nellie.redact, nellie.rules, nellie.schedule, nellie.transcripts  # HOME is a temp dir: nellie.config.M points there
pdir = nellie.projects.project_dir(nellie.projects.repo_root(repo))
key = os.path.basename(pdir)
ev = {"session_id": "s15", "transcript_path": t, "cwd": repo, "hook_event_name": "Stop"}
if mode == "offset":  # the turn grows, and another capture commits it, between this one's read and its commit
    real, raced = nellie.archive.capture_text, []
    def racing(snap, path, *rest):
        out = real(snap, path, *rest)
        if not raced:
            raced.append(1)
            with open(path, "a") as f:
                f.write(json.dumps({"type": "user", "message": {"content": "LATER-LINE"}, "sessionId": "s15",
                                    "cwd": repo, "timestamp": "2026-11-06T10:01:00Z"}) + "\n")
            nellie.capture.capture_session(path, "s15", key, pdir, ())
        return out
    nellie.archive.capture_text = racing
    nellie.capture.capture_session(t, "s15", key, pdir, ())
else:  # a separate capture process starts while this one holds the state lock
    real, kids = nellie.archive.capture_commit, []
    def slow(e, text, off, meta, sessions_dir):
        kid = subprocess.Popen(["/usr/bin/python3", "-I", os.path.join(here, "nellie"), "capture"],
                               stdin=subprocess.PIPE, cwd=repo)
        kid.stdin.write(json.dumps(ev).encode())
        kid.stdin.close()
        kids.append(kid)
        time.sleep(1.5)  # with the lock held, the other capture waits; without it, it appends first
        return real(e, text, off, meta, sessions_dir)
    nellie.archive.capture_commit = slow
    nellie.capture.capture_session(t, "s15", key, pdir, ())
    for kid in kids:
        kid.wait(timeout=30)
"""


SLICE_DRIVER = r"""
import json, os, sys
here, repo, t = sys.argv[1:4]
sys.path.insert(0, here)
import nellie.archive, nellie.capture, nellie.cli, nellie.config, nellie.disk, nellie.distill, nellie.github, nellie.inject, nellie.jobs, nellie.llm, nellie.memory, nellie.projects, nellie.redact, nellie.rules, nellie.schedule, nellie.transcripts
nellie.capture.SLICE_BYTES = 20000
pdir = nellie.projects.project_dir(nellie.projects.repo_root(repo))
real, seen = nellie.archive.capture_text, []
def dies_on_third(snap, path, *rest):
    seen.append(1)
    if len(seen) == 3:
        raise SystemExit("killed mid-capture")
    return real(snap, path, *rest)
nellie.archive.capture_text = dies_on_third
nellie.capture.capture_session(t, "s16", os.path.basename(pdir), pdir, ())
"""


def test_end_start_catchup_cap_and_failure():
    home, repo = fresh_home("-catchup")  # its own HOME: the ledger counts only this check's calls
    m = os.path.join(home, ".nellie")
    key = os.path.realpath(repo).lstrip("/").replace("/", "-")
    pdir = os.path.join(m, "projects", key)
    t1 = transcript("t1.jsonl", "s1", "build the Nellie plugin " * 40, repo=repo)
    run_hook(
        "end",
        {"session_id": "s1", "transcript_path": t1, "cwd": repo, "hook_event_name": "SessionEnd"},
        env(home=home),
        cwd=repo,
    )
    md = open(os.path.join(pdir, "memory.md")).read()
    assert "ship the plugin" in md and "built the plugin" not in md, md  # the session's line is its archive's
    assert "Status: built the plugin" in open(glob.glob(os.path.join(pdir, "sessions", "*.md"))[0]).read()
    assert os.listdir(os.path.join(pdir, "sessions")) and stat.S_IMODE(os.stat(m).st_mode) == 0o700
    s1 = sessions(home)[t1]
    assert s1["cap_offset"] == os.path.getsize(t1) and s1["distilled"] == s1["conv_len"] > 0
    assert open(os.path.join(m, "ledger.tsv")).read().count("\n") == 1

    # SessionStart prints the ready-made digest; an idle registered transcript is caught up, an active one is not
    t2 = transcript("t2.jsonl", "s2", "second session work " * 40, age_s=3600, repo=repo)
    t3 = transcript("t3.jsonl", "s3", "third session, still open " * 40, repo=repo)
    run_hook(
        "start",
        {"session_id": "s2", "transcript_path": t2, "cwd": repo, "hook_event_name": "SessionStart"},
        env(home=home),
        cwd=repo,
    )
    out = run_hook(
        "start",
        {"session_id": "s3", "transcript_path": t3, "cwd": repo, "hook_event_name": "SessionStart"},
        env(home=home),
        cwd=repo,
    )
    ctx = json.loads(out)["hookSpecificOutput"]["additionalContext"]
    assert "ship the plugin" in ctx and " sessions/: full conversations). Before your first edit" in ctx
    s = sessions(home)
    assert s[t2]["distilled"] == s[t2]["conv_len"] > 0, "idle caught up"
    assert s[t3]["distilled"] == 0, "an active session is captured but not distilled yet"

    # daily cap: 2 calls already today, cap 2 -> the ended session waits
    run_hook(
        "end",
        {"session_id": "s3", "transcript_path": t3, "cwd": repo, "hook_event_name": "SessionEnd"},
        env(home=home, daily_call_cap=2),
        cwd=repo,
    )
    s3 = sessions(home)[t3]
    assert s3["cap_offset"] == os.path.getsize(t3) and s3["distilled"] == 0 < s3["conv_len"], (
        "capped: captured into the archive, distilled later"
    )
    assert "cap" in json.load(open(os.path.join(m, "status.json")))["note"]

    # failure: recorded with back-off, memory untouched, warning in the digest, no immediate retry
    md_before = open(os.path.join(pdir, "memory.md")).read()
    run_hook(
        "end",
        {"session_id": "s3", "transcript_path": t3, "cwd": repo, "hook_event_name": "SessionEnd"},
        env(claude=BAD, home=home),
        cwd=repo,
    )
    st = sessions(home)[t3]
    assert st["fails"] == 1 and st["next_attempt"] > time.time() and st["distilled"] == 0
    assert open(os.path.join(pdir, "memory.md")).read() == md_before
    assert "failing" in json.load(open(os.path.join(pdir, "inject.json")))["systemMessage"]
    run_hook(
        "end",
        {"session_id": "s3", "transcript_path": t3, "cwd": repo, "hook_event_name": "SessionEnd"},
        env(home=home),
        cwd=repo,
    )
    assert sessions(home)[t3]["fails"] == 1, "backing off, not retried"
    assert "ship the plugin" in nellie("show", e=env(home=home), cwd=repo) and '"calls_today": 3' in nellie(
        "status", e=env(home=home), cwd=repo
    ), "failed attempts count too"

    # filed by the folder the session started in, even when SessionEnd reports wherever it last cd'd to
    t4 = transcript("t4.jsonl", "s4", "fourth session moved into a subfolder " * 40, repo=repo)
    elsewhere = os.path.join(T, "elsewhere")
    os.makedirs(elsewhere)
    run_hook(
        "end",
        {"session_id": "s4", "transcript_path": t4, "cwd": elsewhere, "hook_event_name": "SessionEnd"},
        env(home=home),
        cwd=elsewhere,
    )
    s4 = sessions(home)[t4]
    assert s4["key"] == key and s4["distilled"] == s4["conv_len"] > 0
    assert not os.path.exists(os.path.join(m, "projects", os.path.realpath(elsewhere).lstrip("/").replace("/", "-")))


def test_a_killed_job_keeps_each_committed_call():
    home, repo = os.path.join(T, "home3"), os.path.join(T, "repo3")
    os.makedirs(os.path.join(repo, ".git"))
    os.makedirs(home)
    t = os.path.join(T, "t7.jsonl")
    with open(t, "w") as f:
        for i in range(15):  # about 60k chars of excerpt: two calls
            f.write(
                json.dumps(
                    {
                        "type": "user",
                        "message": {"content": f"piece{i} " + "word " * 800},
                        "timestamp": "2026-11-06T10:00:00Z",
                        "cwd": repo,
                        "gitBranch": "main",
                        "sessionId": "s7",
                    }
                )
                + "\n"
            )
    n, rec = os.path.join(T, "calls7"), os.path.join(T, "rec7.stdin")
    killer = os.path.join(T, "claude-killer")
    with open(killer, "w") as f:  # call 0 answers; call 1 kills the job that started it, like SIGKILL or a reboot
        f.write(
            "#!/bin/sh\ncat > /dev/null\nif [ -f '%s' ]; then kill -9 $PPID; exit 1; fi\ntouch '%s'\n"
            "printf '%%s' '%s'\n" % (n, n, json.dumps(OK))
        )
    os.chmod(killer, stat.S_IRWXU)
    ev = {"session_id": "s7", "transcript_path": t, "cwd": repo, "hook_event_name": "SessionEnd"}
    subprocess.run(
        ["/bin/sh", os.path.join(PLUGIN, "hook.sh"), "end"],
        input=json.dumps(ev),
        text=True,
        cwd=repo,
        env=env(claude=killer, home=home),
        timeout=10,
    )
    for _ in range(100):
        st = os.path.join(home, ".nellie", "state.v2.json")
        if os.path.exists(n) and os.path.exists(st) and sessions(home).get(t, {}).get("distilled"):
            break
        time.sleep(0.1)
    time.sleep(0.5)
    e = sessions(home)[t]
    assert 0 < e["distilled"] < e["conv_len"], "the first call was saved before the job died"
    recording = os.path.join(T, "claude-rec7")
    with open(recording, "w") as f:
        f.write("#!/bin/sh\ncat > '%s'\nprintf '%%s' '%s'\n" % (rec, json.dumps(OK)))
    os.chmod(recording, stat.S_IRWXU)
    run_hook("end", ev, env(claude=recording, home=home), cwd=repo)
    sent = open(rec).read()
    assert "piece14" in sent and "piece0 " not in sent, "the retry starts after the committed call"
    assert sessions(home)[t]["distilled"] == sessions(home)[t]["conv_len"]


def test_capture_is_saved_before_any_model_call():
    home, repo = os.path.join(T, "home4"), os.path.join(T, "repo4")
    os.makedirs(os.path.join(repo, ".git"))
    os.makedirs(home)
    t = transcript("t8.jsonl", "s8", "BATCH-ONE work " * 60, repo=repo)
    killer = os.path.join(T, "claude-killer-first")
    with open(killer, "w") as f:  # the very first call kills the job that started it
        f.write("#!/bin/sh\ncat > /dev/null\ntouch '%s/killed8'\nkill -9 $PPID\nexit 1\n" % T)
    os.chmod(killer, stat.S_IRWXU)
    ev = {"session_id": "s8", "transcript_path": t, "cwd": repo, "hook_event_name": "SessionEnd"}
    subprocess.run(
        ["/bin/sh", os.path.join(PLUGIN, "hook.sh"), "end"],
        input=json.dumps(ev),
        text=True,
        cwd=repo,
        env=env(claude=killer, home=home),
        timeout=10,
    )
    for _ in range(100):
        if os.path.exists(os.path.join(T, "killed8")):
            break
        time.sleep(0.1)
    time.sleep(0.5)
    e = sessions(home)[t]
    assert e["cap_offset"] == os.path.getsize(t) and e["conv_len"] > 0 and e["ended"], (
        "the capture and the session's end were saved before the model was called"
    )
    run_hook("end", ev, env(home=home), cwd=repo)
    arc = open(sessions(home)[t]["archive"]).read()
    assert arc.count("BATCH-ONE") == 60 and sessions(home)[t]["distilled"] == sessions(home)[t]["conv_len"], (
        "captured once, then distilled"
    )


def test_back_off_does_not_stop_capture():
    home, repo = os.path.join(T, "home5"), os.path.join(T, "repo5")
    os.makedirs(os.path.join(repo, ".git"))
    os.makedirs(home)
    t = transcript("t9.jsonl", "s9", "first part " * 60, repo=repo)
    ev = {"session_id": "s9", "transcript_path": t, "cwd": repo, "hook_event_name": "SessionEnd"}
    run_hook("end", ev, env(claude=BAD, home=home), cwd=repo)
    assert sessions(home)[t]["next_attempt"] > time.time(), "backing off after a failed call"
    with open(t, "a") as f:  # the session goes on and ends again while backing off
        f.write(
            json.dumps(
                {
                    "type": "user",
                    "message": {"content": "TAIL-TEXT " * 60},
                    "timestamp": "2026-11-06T11:00:00Z",
                    "cwd": repo,
                    "gitBranch": "main",
                    "sessionId": "s9",
                }
            )
            + "\n"
        )
    run_hook("end", ev, env(home=home), cwd=repo)
    e = sessions(home)[t]
    assert e["cap_offset"] == os.path.getsize(t) and "TAIL-TEXT" in open(e["archive"]).read(), (
        "the tail is captured before the transcript can be deleted"
    )
    assert e["distilled"] == 0 and open(os.path.join(home, ".nellie", "ledger.tsv")).read().count("\n") == 1, (
        "but no call is made while backing off (the one row is the failed attempt)"
    )


def test_stop_captures_each_turn_without_a_model_call():
    home, repo = fresh_home(6)
    t = transcript("t10.jsonl", "s10", "TURN-ONE work " * 40, repo=repo)
    ev = {
        "session_id": "s10",
        "transcript_path": t,
        "cwd": repo,
        "hook_event_name": "Stop",
        "last_assistant_message": "ok",
        "padding": "x" * 70000,
    }  # Stop payloads carry the whole final message
    t0 = time.time()
    out = subprocess.run(
        ["/bin/sh", os.path.join(PLUGIN, "hook.sh"), "stop"],
        input=json.dumps(ev),
        capture_output=True,
        text=True,
        cwd=repo,
        env=env(home=home),
        timeout=10,
    )
    took = time.time() - t0
    assert out.returncode == 0 and out.stdout == "" and took < 0.5, (out.returncode, out.stdout[:80], took)
    assert wait_for(lambda: sessions(home)[t]["cap_offset"] == os.path.getsize(t)), "captured"
    e = sessions(home)[t]
    assert "TURN-ONE" in open(e["archive"]).read() and e["distilled"] == 0
    assert not os.path.exists(os.path.join(home, ".nellie", "ledger.tsv")), "capture makes no model call"


def test_stop_waits_for_the_final_message():
    home, repo = fresh_home(7)
    t = os.path.join(T, "t13.jsonl")
    line = lambda role, text: (
        json.dumps(
            {
                "type": role,
                "message": {"content": [{"type": "text", "text": text}]},
                "timestamp": "2026-11-06T10:00:00Z",
                "cwd": repo,
                "gitBranch": "main",
                "sessionId": "s13",
            }
        )
        + "\n"
    )
    with open(t, "w") as f:
        f.write(line("user", "please answer " * 20))
    ev = {
        "session_id": "s13",
        "transcript_path": t,
        "cwd": repo,
        "hook_event_name": "Stop",
        "last_assistant_message": "FINAL-ANSWER  is\nhere",
    }
    subprocess.run(
        ["/bin/sh", os.path.join(PLUGIN, "hook.sh"), "stop"],
        input=json.dumps(ev),
        text=True,
        cwd=repo,
        env=env(home=home),
        timeout=10,
    )
    time.sleep(0.6)  # Claude Code writes the final message after Stop hooks return
    with open(t, "a") as f:
        f.write(line("assistant", "FINAL-ANSWER is here"))
    assert wait_for(lambda: "FINAL-ANSWER" in open(sessions(home)[t]["archive"]).read()), (
        "the final message is captured"
    )


def test_session_end_captures_before_the_transcript_is_deleted():
    home, repo = fresh_home(8)
    t = transcript("t11.jsonl", "s11", "ENDING-WORK " * 60, repo=repo)
    ev = {"session_id": "s11", "transcript_path": t, "cwd": repo, "hook_event_name": "SessionEnd"}
    status = os.path.join(home, ".nellie", "status.json")
    subprocess.run(
        ["/bin/sh", os.path.join(PLUGIN, "hook.sh"), "end"],
        input=json.dumps(ev),
        text=True,
        cwd=repo,
        env=env(home=home),
        timeout=10,
    )
    os.remove(t)  # the desktop app deletes a closed session's transcript right away
    assert wait_for(lambda: os.path.exists(status)), "the distill job finished"
    e = sessions(home)[t]
    assert "ENDING-WORK" in open(e["archive"]).read(), "captured inside the hook, before the deletion"
    assert e["distilled"] == e["conv_len"] > 0, "then distilled from the archive, with the transcript gone"


def test_a_capture_during_a_distill_is_not_lost():
    home, repo = fresh_home(9)
    t = transcript("t12.jsonl", "s12", "BEFORE-CALL " * 60, repo=repo)
    slow = os.path.join(T, "claude-slow")
    with open(slow, "w") as f:
        f.write("#!/bin/sh\ncat > /dev/null\nsleep 2\nprintf '%%s' '%s'\n" % json.dumps(OK))
    os.chmod(slow, stat.S_IRWXU)
    end = {"session_id": "s12", "transcript_path": t, "cwd": repo, "hook_event_name": "SessionEnd"}
    subprocess.run(
        ["/bin/sh", os.path.join(PLUGIN, "hook.sh"), "end"],
        input=json.dumps(end),
        text=True,
        cwd=repo,
        env=env(claude=slow, home=home),
        timeout=10,
    )
    time.sleep(0.8)  # the distill job is now inside its 2 s model call
    with open(t, "a") as f:
        for role, text in (("user", "DURING-CALL " * 60), ("assistant", "ok")):
            f.write(
                json.dumps(
                    {
                        "type": role,
                        "message": {"content": text},
                        "timestamp": "2026-11-06T10:05:00Z",
                        "cwd": repo,
                        "gitBranch": "main",
                        "sessionId": "s12",
                    }
                )
                + "\n"
            )
    stop = dict(end, hook_event_name="Stop", last_assistant_message="ok")
    subprocess.run(
        ["/bin/sh", os.path.join(PLUGIN, "hook.sh"), "stop"],
        input=json.dumps(stop),
        text=True,
        cwd=repo,
        env=env(claude=slow, home=home),
        timeout=10,
    )
    status = os.path.join(home, ".nellie", "status.json")
    assert wait_for(lambda: os.path.exists(status) and sessions(home)[t]["cap_offset"] == os.path.getsize(t), 20)
    time.sleep(3)  # let any further distill call finish
    e = sessions(home)[t]
    arc = open(e["archive"]).read()
    conv = arc.split("\n## Conversation\n", 1)[1]
    assert arc.count("BEFORE-CALL") == 60 and arc.count("DURING-CALL") == 60, "no capture lost or doubled"
    assert e["conv_len"] == len(conv), "the state's offsets agree with the file"


def test_concurrent_captures_of_one_turn_append_it_once():
    home, repo = fresh_home(10)
    t = transcript("t14.jsonl", "s14", "ONCE-ONLY " * 60, repo=repo)
    ev = {
        "session_id": "s14",
        "transcript_path": t,
        "cwd": repo,
        "hook_event_name": "Stop",
        "last_assistant_message": "ok",
    }
    procs = [
        subprocess.Popen(
            ["/usr/bin/python3", "-I", os.path.join(PLUGIN, "nellie"), "capture"],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            cwd=repo,
            env=env(home=home),
        )
        for _ in range(10)
    ]
    for p in procs:
        p.stdin.write(json.dumps(ev).encode())
        p.stdin.close()
    for p in procs:
        p.wait(timeout=30)
    e = sessions(home)[t]
    arc = open(e["archive"]).read()
    assert arc.count("ONCE-ONLY") == 60 and e["conv_len"] == len(arc.split("\n## Conversation\n", 1)[1]), (
        "ten captures of the same turn append it once"
    )


def test_captures_serialize_under_the_state_lock():
    driver = os.path.join(T, "race_driver.py")
    with open(driver, "w") as f:
        f.write(RACE_DRIVER)
    for n, mode in ((11, "offset"), (12, "lock")):
        home, repo = fresh_home(n)
        t = transcript(f"t15{mode}.jsonl", "s15", f"RACED-{mode} " * 60, repo=repo)
        r = subprocess.run(
            ["/usr/bin/python3", "-I", driver, PLUGIN, repo, t, mode],
            capture_output=True,
            text=True,
            env=env(home=home),
            timeout=60,
        )
        assert r.returncode == 0, r.stderr[-800:]
        e = sessions(home)[t]
        arc = open(e["archive"]).read()
        assert arc.count(f"RACED-{mode}") == 60 and e["conv_len"] == len(arc.split("\n## Conversation\n", 1)[1]), (
            mode,
            arc.count(f"RACED-{mode}"),
        )
        assert e["cap_offset"] == os.path.getsize(t) and arc.count("LATER-LINE") == (mode == "offset"), (
            "the offset never moves back"
        )


def test_a_long_capture_commits_in_slices():
    home, repo = fresh_home(13)
    t = os.path.join(T, "t16.jsonl")
    with open(t, "w") as f:
        for i in range(40):  # ~160 KB: 8 slices of 20 KB
            f.write(
                json.dumps(
                    {
                        "type": "user",
                        "message": {"content": f"slice-record-{i} " + "w " * 2000},
                        "timestamp": "2026-11-06T10:00:00Z",
                        "cwd": repo,
                        "gitBranch": "main",
                        "sessionId": "s16",
                    }
                )
                + "\n"
            )
    driver = os.path.join(T, "slice_driver.py")
    with open(driver, "w") as f:
        f.write(SLICE_DRIVER)
    subprocess.run(
        ["/usr/bin/python3", "-I", driver, PLUGIN, repo, t],
        capture_output=True,
        text=True,
        env=env(home=home),
        timeout=60,
    )
    e = sessions(home)[t]
    arc = open(e["archive"]).read()
    assert 0 < e["cap_offset"] < os.path.getsize(t), "the slices before the kill were committed"
    assert (
        "slice-record-0 " in arc
        and arc.count("slice-record-") < 40
        and e["conv_len"] == len(arc.split("\n## Conversation\n", 1)[1])
    )


def test_offsets_follow_an_archive_edited_or_deleted_by_hand():
    """Self-heal: you delete a leaked line from an archive, or the whole file."""
    out = drive(r"""
        r = repo("r")
        ta = transcript("a.jsonl", "edit0001", r, "KEEP-THIS " * 100, age_s=7200)
        register(ta, "edit0001", r, ended=True)
        tb = transcript("b.jsonl", "gone0001", r, "LOST-THIS " * 100, age_s=7200)
        register(tb, "gone0001", r, ended=True)
        arc = ses(ta)["archive"]
        text = open(arc).read()
        with open(arc, "w") as f:
            f.write(text.replace("KEEP-THIS " * 10, "", 1))
        os.remove(ses(tb)["archive"])
        nellie.jobs.run_distills()
        a, b = ses(ta), ses(tb)
        print(json.dumps({"a": [a["conv_len"], a["distilled"], nellie.archive.conv_len(arc)], "b": [b["conv_len"], b["distilled"]],
                          "calls": ledger()}))
    """)
    assert out["a"][0] == out["a"][1] == out["a"][2], ("healed, then distilled to the real end", out)
    assert out["b"] == [0, 0] and out["calls"] == ["ok"], ("a deleted archive waits on nothing", out)


def test_adopt_starts_archiving_sessions_from_before_the_install():
    """Sessions that began before Nellie was installed run no Nellie hooks; `adopt` archives them, model-free,
    with the exclusions the hooks last saw (a terminal has no plugin options)."""
    out = drive(r"""
        import subprocess
        r = repo("r")
        rx = os.path.join(W, "secret")
        os.makedirs(rx, exist_ok=True)
        settings = os.path.expanduser("~/.claude/settings.json")
        cfg = json.load(open(settings))
        cfg["pluginConfigs"] = {"nellie@nellie": {"options": {"exclude_paths": [rx]}}}  # a list, if you edit it by hand
        with open(settings, "w") as f:
            json.dump(cfg, f)
        projects = os.path.expanduser("~/.claude/projects")
        def tx(name, cwd, text, days=0):
            d = os.path.join(projects, "-" + cwd.strip("/").replace("/", "-"))
            os.makedirs(d, exist_ok=True)
            p = os.path.join(d, name + ".jsonl")
            with open(p, "w") as f:
                for role, t in (("user", text), ("assistant", "ok")):
                    f.write(json.dumps({"type": role, "message": {"content": t}, "timestamp": "2026-11-06T10:00:00Z",
                                        "cwd": cwd, "gitBranch": "main", "sessionId": name}) + "\n")
            if days:
                age(p, days)
            return p
        new = tx("aaaa1111-new", r, "BEFORE-INSTALL " * 100)
        old = tx("bbbb2222-old", r, "LONG-AGO " * 100, days=3)
        secret = tx("cccc3333-sec", rx, "SECRET-WORK " * 100)
        known = tx("dddd4444-known", r, "KNOWN-WORK " * 100)
        register(known, "dddd4444-known", r)
        nocwd = tx("eeee5555-nocwd", r, "NO-CWD " * 100)
        with open(nocwd, "w") as f:
            f.write(json.dumps({"type": "user", "message": {"content": "x"}, "sessionId": "eeee5555-nocwd"}) + "\n")
        before = ses(known)["cap_offset"]
        env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE_PLUGIN_OPTION_")}
        res = subprocess.run(["/usr/bin/python3", "-I", os.path.dirname(nellie.__file__), "adopt", "--hours", "24"], env=env,
                             capture_output=True, text=True, timeout=60)
        st = nellie.schedule.load()["sessions"]
        print(json.dumps({"new": new in st and "BEFORE-INSTALL" in open(st[new]["archive"]).read(),
                          "old": old in st, "secret": secret in st, "known": st[known]["cap_offset"] == before,
                          "calls": ledger(), "said": res.stdout, "rc": res.returncode,
                          "excluded_in_process": os.path.realpath(rx) in nellie.projects.excluded()}))
    """)
    assert out["rc"] == 0 and out["new"] and out["known"] and out["calls"] == [], out
    assert not out["old"] and not out["secret"], ("only the last 24 h, never an excluded folder", out)
    assert "aaaa1111-new" in out["said"] and "dddd4444-known" not in out["said"], ("it lists what it adopted", out)
    assert "eeee5555-nocwd" in out["said"] and "skipped" in out["said"], ("and what it skipped", out)
    assert out["excluded_in_process"], ("exclude_paths as you saved it, with no hook environment", out)


def test_adopt_reads_30_days_for_a_project_with_no_memory_and_one_day_for_one_with_memory():
    """With no --hours, `adopt` brings in the last 30 days where a project has no memory.md yet, so a new user starts
    with memory; where one exists only the last day, so no session older than its memory is distilled after it."""
    out = drive(r"""
        projects = os.path.expanduser("~/.claude/projects")
        def tx(name, cwd, days):
            d = os.path.join(projects, "-" + cwd.strip("/").replace("/", "-"))
            os.makedirs(d, exist_ok=True)
            p = os.path.join(d, name + ".jsonl")
            with open(p, "w") as f:
                for role, t in (("user", "some work here " * 50), ("assistant", "ok")):
                    f.write(json.dumps({"type": role, "message": {"content": t}, "timestamp": "2026-11-06T10:00:00Z",
                                        "cwd": cwd, "gitBranch": "main", "sessionId": name}) + "\n")
            age(p, days)
        new, kept = repo("new"), repo("kept")
        unfiled(kept, "## Open work\n- [o1] 2026-11-01 · kept work\n")
        tx("aaaa1111-new", new, 20)
        tx("bbbb2222-old", new, 40)
        tx("cccc3333-kept", kept, 3)
        tx("dddd4444-today", kept, 0.5)
        nellie.cli.adopt()
        print(json.dumps({"sids": sorted(os.path.basename(p)[:4] for p in nellie.schedule.load()["sessions"]),
                          "calls": ledger()}))
    """)
    assert out["sids"] == ["aaaa", "dddd"] and out["calls"] == [], out


def test_a_cwd_that_is_not_a_string_never_stops_a_capture():
    home, repo = fresh_home(52)
    t = os.path.join(T, "t52.jsonl")
    with open(t, "w") as f:
        f.write(json.dumps({"type": "user", "message": {"content": "x"}, "cwd": 42, "sessionId": "s52"}) + "\n")
        f.write(
            json.dumps({"type": "user", "message": {"content": "y"}, "cwd": "/a\u0000b", "sessionId": "s52"}) + "\n"
        )
        for role, text in (("user", "REAL-WORK " * 100), ("assistant", "ok")):
            f.write(
                json.dumps(
                    {
                        "type": role,
                        "message": {"content": text},
                        "timestamp": "2026-11-06T10:00:00Z",
                        "cwd": repo,
                        "gitBranch": "main",
                        "sessionId": "s52",
                    }
                )
                + "\n"
            )
    ev = {
        "session_id": "s52",
        "transcript_path": t,
        "cwd": home,
        "hook_event_name": "Stop",
        "last_assistant_message": "",
    }
    nellie(
        "capture", json.dumps(ev), env(home=home), cwd=repo
    )  # the payload's cwd is elsewhere: the transcript decides
    assert t in sessions(home) and sessions(home)[t]["start"] == os.path.realpath(repo), "the first string cwd counts"


def test_text_deleted_from_a_distilled_archive_loses_no_later_turn():
    """Self-heal: you delete a leaked line from the part already distilled, then keep working; the next turn
    must still reach the model."""
    claude, prompts = recording_claude("claude-heal53")
    out = drive(
        r"""
        r = repo("r")
        t = transcript("t.jsonl", "heal0001", r, "LEAKED-LINE " * 250, age_s=3600)
        register(t, "heal0001", r, ended=True)
        nellie.jobs.run_distills()  # distilled
        arc = ses(t)["archive"]
        text = open(arc).read()
        with open(arc, "w") as f:  # most of the distilled part goes
            f.write(text.replace("LEAKED-LINE " * 240, "", 1))
        transcript("t.jsonl", "heal0001", r, "THE-NEXT-TURN " * 60, age_s=3600)
        register(t, "heal0001", r, ended=True)
        nellie.jobs.run_distills()
        print(json.dumps({"left": ses(t)["conv_len"] - ses(t)["distilled"], "real": nellie.archive.conv_len(arc) == ses(t)["conv_len"]}))
    """,
        claude,
    )
    sent = [open(os.path.join(prompts, f)).read() for f in sorted(os.listdir(prompts))]
    assert len(sent) == 2 and "THE-NEXT-TURN" in sent[1], ("the turn after the edit is distilled", out, len(sent))
    assert out == {"left": 0, "real": True}, out


def test_an_archive_replaced_during_a_call_drops_the_answer():
    out = drive(r"""
        r = repo("r")
        t = transcript("t.jsonl", "s", r, "OLD-ARCHIVE " * 200, age_s=3600)
        register(t, "s", r, ended=True)
        real = nellie.distill.call
        def call_while_pruned(prep, *a):
            out = real(prep, *a)
            os.remove(ses(t)["archive"])  # pruned: another session made this repo's 301st archive file
            transcript("t.jsonl", "s", r, "AFTER-PRUNE " * 300)  # longer than the old span
            register(t, "s", r)  # the next capture starts a new archive
            return out
        nellie.distill.call = call_while_pruned
        nellie.jobs.run_distills()
        e = ses(t)
        print(json.dumps({"distilled": e["distilled"], "calls": ledger()}))
    """)
    assert out["distilled"] == 0 and out["calls"] == ["error"], ("the answer is dropped, the call still counts", out)


def test_a_malformed_record_never_stops_other_sessions():
    out = drive(r"""
        rb, rc = repo("b"), repo("c")
        tb = transcript("b.jsonl", "sb", rb, "IN-B " * 200)
        register(tb, "sb", rb, ended=True)
        with open(tb, "a") as f:  # then records from something else: numbers and lists where strings go
            f.write(json.dumps({"type": "assistant", "message": {"content": "odd"}, "timestamp": "2026-11-06T10:01:00Z",
                                "cwd": 1, "gitBranch": ["x"], "sessionId": "sb"}) + "\n")
            f.write(json.dumps({"type": "assistant", "message": {"content": "odder"}, "timestamp": 1730000000, "cwd": 1,
                                "gitBranch": ["x"], "sessionId": "sb"}) + "\n")
        os.utime(tb, (time.time() - 3600, time.time() - 3600))  # no Stop for it: the job's top-up captures it
        tc = transcript("c.jsonl", "sc", rc, "IN-C " * 200, age_s=3600)
        register(tc, "sc", rc, ended=True)
        os.environ["CLAUDE_PLUGIN_OPTION_EXCLUDE_PATHS"] = os.path.join(W, "elsewhere")
        nellie.jobs.distill_all()
        got = {"b": ses(tb)["distilled"] == ses(tb)["conv_len"] > 0, "captured": ses(tb)["cap_offset"] == os.path.getsize(tb),
               "c": ses(tc)["distilled"] == ses(tc)["conv_len"] > 0, "branch": ses(tb)["branch"]}
        td = transcript("d.jsonl", "sd", rc, "IN-D " * 200)
        register(td, "sd", rc)
        transcript("d.jsonl", "sd", rc, "MORE-D " * 200, age_s=3600)  # unread lines for the top-up
        te = transcript("e.jsonl", "se", rc, "IN-E " * 200, age_s=3600)
        register(te, "se", rc, ended=True)
        real = nellie.archive.capture_text
        nellie.archive.capture_text = lambda e, path, *a: (_ for _ in ()).throw(RuntimeError("bug")) if path == td else real(e, path, *a)
        nellie.jobs.distill_all()  # any other failure in one session's top-up
        got["e"] = ses(te)["distilled"] == ses(te)["conv_len"] > 0
        print(json.dumps(got))
    """)
    assert out == {"b": True, "captured": True, "c": True, "branch": "main", "e": True}, out


def test_an_archive_started_again_forgets_the_old_files_offsets():
    claude = picky_claude("claude-old-bad", ["OLD-BAD"])
    out = drive(
        r"""
        r = repo("r")
        t = transcript("t.jsonl", "s", r, "OLD-BAD " * 300, age_s=3600)
        register(t, "s", r, ended=True, compacted=True)
        nellie.jobs.run_distills()  # a strike and a compaction mark, both in the old file's units
        os.remove(ses(t)["archive"])  # pruned, or deleted by hand
        transcript("t.jsonl", "s", r, "fresh")
        register(t, "s", r)
        e = ses(t)
        print(json.dumps({k: e.get(k) for k in ("fails", "strike_to", "compacted", "distilled", "conv_len")}))
    """,
        claude,
    )
    assert out["fails"] == 0 and not out["strike_to"] and not out["compacted"] and out["distilled"] == 0, out


def test_an_invalid_byte_in_a_transcript_does_not_stop_its_capture():
    home, repo = fresh_home(43)
    t = os.path.join(T, "t43.jsonl")
    with open(t, "wb") as f:
        f.write(
            json.dumps(
                {
                    "type": "user",
                    "message": {"content": "BYTE-X " * 100},
                    "timestamp": "2026-11-06T10:00:00Z",
                    "cwd": repo,
                    "gitBranch": "main",
                    "sessionId": "s43",
                }
            )
            .encode()
            .replace(b"BYTE-X", b"BYTE-\xff", 1)
            + b"\n"
        )
    hook_sh("stop", stop_ev("s43", t, repo), env(home=home), repo)
    assert wait_for(
        lambda: (
            os.path.exists(os.path.join(home, ".nellie", "state.v2.json"))
            and t in sessions(home)
            and sessions(home)[t]["conv_len"] > 0
        )
    ), "registered and captured"


def test_session_end_capture_finishes_while_another_capture_keeps_winning():
    """The app may delete a transcript as soon as SessionEnd's hook returns, so its capture never leaves the rest
    to a running Stop capture: each miss means the other one committed, so it ends at the file's end."""
    out = drive(r"""
        r = repo("r")
        t = transcript("t.jsonl", "s", r, "FIRST " * 100)
        pd = register(t, "s", r)
        for i in range(30):
            transcript("t.jsonl", "s", r, f"BIG-{i} " * 400)
        nellie.capture.SLICE_BYTES = 4000
        real, wins = nellie.archive.capture_text, []

        def rival(snap, path, excludes=(), limit=None):  # the last turn's Stop capture commits first, 5 times
            out = real(snap, path, excludes, limit)
            if len(wins) < 5:
                wins.append(1)
                with nellie.schedule.lock():
                    st = nellie.schedule.load()
                    e = st["sessions"][path]
                    nellie.archive.capture_commit(e, *real(e, path, excludes, limit), os.path.join(pd, "sessions"))
                    nellie.config.save(nellie.config.STATE2, st)
            return out
        nellie.archive.capture_text = rival
        nellie.capture.capture_session(t, "s", os.path.basename(pd), pd, (), ended=True, root=nellie.projects.repo_root(r))
        print(json.dumps({"all": ses(t)["cap_offset"] == os.path.getsize(t), "wins": len(wins)}))
    """)
    assert out == {"all": True, "wins": 5}, out
