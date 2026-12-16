"""The background job hook.sh starts: capture, then the distills and consolidations that are due."""

import contextlib
import datetime as dt
import fcntl
import os
import sys
import time

from nellie import (
    archive,
    capture,
    config,
    digest,
    disk,
    distill,
    edits,
    github,
    inject,
    llm,
    pacing,
    projects,
    rules,
    schedule,
    upkeep,
)

HOUSEKEEP_S = 3600


def run_distills(own=None, made=0):
    """Capture quiet sessions' unread lines, then distill what is due, one committed call at a time: snapshot under
    the state lock, call the model without it, commit under it. Returns the job's call count so far."""
    excludes, prof = (
        projects.excluded(),
        (disk.stat(config.USER), disk.stat(config.RULES)),
    )  # profile.md and rules.md as the job found them
    # what you edited, typed or deleted by hand, anywhere
    with schedule.lock(), contextlib.suppress(OSError, ValueError):
        # the file you type your rules for every project into, there from the first job
        for p, new in ((config.RULES, rules.RULES_NEW), (config.USER, digest.ABOUT_NEW)):  # and the one about you
            if not os.path.exists(p):
                disk.atomic_write(p, new)
        state = schedule.load()
        folders = [p for p in disk.store_glob(config.M) if not projects.blocked(os.path.basename(p), state=state)]
        edits.settle_all([config.M] + folders, disk.utc_today())
    with schedule.lock():
        state = schedule.load()
    idle_s = config.opt("idle_minutes", 10) * 60
    for path, e in state["sessions"].items():  # top-up: turns with no Stop, sessions on an older version's hooks.json
        try:
            if projects.ignored(projects.root_of(e), e.get("start")):  # registered before temp folders were left out
                continue
            if os.path.getsize(path) > e["cap_offset"] and time.time() - os.path.getmtime(path) >= idle_s:
                if not projects.blocked(e["key"], projects.root_of(e), e.get("start"), state):
                    capture.capture_session(
                        path,
                        None,
                        e["key"],
                        os.path.join(config.M, "projects", e["key"]),
                        excludes,
                        observe=bool(e.get("registered_checkout")),
                    )
        except OSError:
            pass
        except Exception as ex:  # noqa: BLE001 - one bad transcript never stops the job
            print(f"nellie: top-up of {path}: {type(ex).__name__}: {ex}", file=sys.stderr)
    status, seen = disk.load(config.STATUS, {}), set()
    status.pop("note", None)
    with contextlib.suppress(OSError, ValueError):
        github.ref_check(state, seen)
    with schedule.lock():
        state, now = schedule.load(), time.time()
        if now - state.get("housekept", 0) >= HOUSEKEEP_S:  # ponytail: hourly, so the caps can be overshot for an hour
            with contextlib.suppress(OSError, ValueError):
                capture.housekeep(state, now)
            config.save(config.STATE2, state)
        sess = state["sessions"]
        paths = [
            p
            for p in schedule.due(sess, now)  # excluded after it was archived, or in a temp folder: never sent
            if not projects.blocked(sess[p]["key"], projects.root_of(sess[p]), sess[p].get("start"), state)
            and not projects.ignored(projects.root_of(sess[p]), sess[p].get("start"))
        ]
        paths = schedule.job_order(paths, sess, own)
        if config.opt("model", "haiku") == "none":  # this job makes no calls: its own session's text waits on nothing
            e = sess.get(own)
            if e and not projects.blocked(e["key"], projects.root_of(e), e.get("start"), state):
                e.update(distilled=e["conv_len"], fails=0, next_attempt=0, last_error=None, strike_to=None)
                seen.add((os.path.join(config.M, "projects", e["key"]), projects.root_of(e)))
                config.save(config.STATE2, state)
            paths = []
    claude = next(
        (
            p
            for p in (os.environ.get("NELLIE_CLAUDE_BIN"), llm.find_claude(), state.get("claude_bin"))
            if p and os.path.isabs(p) and os.access(p, os.X_OK)
        ),
        None,
    )
    bins = {
        "claude": claude,
        "codex": next(
            (p for p in (llm.find_codex(), state.get("codex_bin")) if p and os.path.isabs(p) and os.access(p, os.X_OK)),
            None,
        ),
    }
    # Consolidation, before the distills so a backlog never takes its calls: the client whose hook started this job;
    # the other one only if this one has no binary and the other has sessions here (so its login is one you use).
    mine = (state["sessions"].get(own) or {}).get("client") or "claude"
    other = "claude" if mine == "codex" else "codex"
    if (
        not bins[mine]
        and bins[other]
        and any((e.get("client") or "claude") == other for e in state["sessions"].values())
    ):
        mine = other
    made = upkeep.consolidate(bins, mine, status, made, seen)
    for path in paths:
        made = distill_session(path, bins, status, made, seen, now)
    with schedule.lock():
        state = schedule.load()
        status.update(
            backlog=len(schedule.due(state["sessions"], time.time())), paused_until=state.get("pause_until") or None
        )
        inject.warn_global()  # two small files: every job, so an edit of yours between jobs reaches it too
        if (
            disk.stat(config.USER),
            disk.stat(config.RULES),
        ) != prof:  # profile.md or rules.md changed (a commit, or you): every digest
            seen.update(
                (os.path.join(config.M, "projects", x["key"]), projects.root_of(x)) for x in state["sessions"].values()
            )
        for pdir, root in seen:  # digests first: status.json is the "job finished" signal
            with contextlib.suppress(OSError, ValueError):
                inject.warn(pdir, root, status, state)
    config.save(config.STATUS, status)
    return made


def distill_session(path, bins, status, made, seen, now):
    """This session's due calls, one at a time, each committed at once, through the client it ran in (bins: each
    client's binary); returns the job's call count so far. A failure is recorded against this session (failed()) and
    never raised: the other sessions still go."""
    prep, stage = None, "prepare"
    try:
        while made < pacing.CALLS_PER_RUN:
            prep, stage = None, "prepare"
            with schedule.lock():
                state = schedule.load()
                e = state["sessions"][path]
                if projects.blocked(e["key"], projects.root_of(e), e.get("start"), state):
                    break
                old = archive.heal(e)  # self-heal, logged: the offsets follow its archive if you edited or deleted it
                if old is not None:
                    print(
                        f"nellie: {path}: its archive has {e['conv_len']} chars, not {old}; offsets follow it",
                        file=sys.stderr,
                    )
                    config.save(config.STATE2, state)
                pdir = os.path.join(config.M, "projects", e["key"])
                mp, root = os.path.join(pdir, "memory.md"), projects.root_of(e)
                seen.add((pdir, root))
                # read before every call: you may switch it, or Nellie, off meanwhile
                model = config.opt("model", "haiku")
                if (
                    time.time() < max(state.get("pause_until", 0), e.get("next_attempt", 0))
                    or config.disabled()
                    or model == "none"
                    or time.time() > pacing.START + pacing.JOB_TIMEOUT_S - pacing.CALL_RESERVE_S
                ):
                    break
                step = archive.next_step(e, *schedule.finality(path, e, now))
                if step == "advance":
                    archive.advance(e)
                    config.save(config.STATE2, state)
                    continue
                if step == "none":
                    break
                if config.calls_today() >= config.opt("daily_call_cap", 80):  # attempts, checked before every call
                    status["note"] = "daily cap reached; text waits in the archive"
                    break
                open(config.LEDGER, "a").close()  # the cap counts its rows: no ledger, no call (this session waits)
                client = e.get("client") or "claude"
                if client == "codex":
                    model = config.opt("codex_model", "gpt-6-luna")
                    if not bins["codex"]:  # before "call": this session waits 4 h; Claude Code's sessions aren't paused
                        raise FileNotFoundError(
                            "no codex binary found (NELLIE_CODEX_BIN, or codex on a Codex session's PATH)"
                        )
                if not bins[client]:  # never PATH's claude, which can be an old install; a job run by hand has none
                    status["note"] = "no claude binary yet: text waits for a Claude Code session (or NELLIE_CLAUDE_BIN)"
                    break  # the text waits; nothing is struck or paused
                prs = github.pr_status(root, {p: x for p, x in state["sessions"].items() if x.get("key") == e["key"]})
                prep = dict(
                    distill.prepare(e, mp, root, store=config.M, status=prs, facts=github.repo_facts(root)),
                    client=client,
                )
            if projects.blocked(e["key"], root, e.get("start"), state):
                break
            stage = "call"
            made += 1
            out, res = distill.call(prep, bins[client], model)
            stage = "commit"
            with schedule.lock():
                state = schedule.load()
                e = state["sessions"][path]
                if projects.blocked(e["key"], root, e.get("start"), state):
                    llm.log_call(config.LEDGER, e, res, prep, 0, 0, "excluded")
                    break
                if e.get("gen", 0) != prep["gen"] or e["distilled"] != prep["distilled"]:
                    raise RuntimeError("the archive changed during the call; its answer is dropped")
                applied, rejected = distill.commit(
                    e,
                    mp,
                    out,
                    prep["snap_md"],
                    prep["pending"],
                    root,
                    prep["pages"],
                    store=config.M,
                    closed=prs and prs.closed,
                )
                stage = "done"
                with contextlib.suppress(OSError):  # a ledger that can't be written never undoes a commit
                    llm.log_call(config.LEDGER, e, res, prep, applied, rejected)
                e.update(fails=0, last_error=None, strike_to=None, first_fail_at=None)
                pacing.ok(state)
                # a distill since: its consolidation is due again
                state.setdefault("consolidated", {}).setdefault(e["key"], {})["since"] = time.time()
                config.save(config.STATE2, state)  # each call is committed: a later failure doesn't redo it
            status.update(last_success_at=dt.datetime.utcnow().isoformat(), last_success=path)
    except Exception as ex:  # noqa: BLE001 - recorded, never raised into Claude
        with schedule.lock():
            state = schedule.load()
            pacing.failed(state, path, ex, prep, status, stage)
            config.save(config.STATE2, state)
    return made


def distill_all(own=None):
    """Single-flight: the job that gets `lock`, non-blocking, distills whatever is due in any repo; any other job
    leaves at once. After letting go, the holder looks again if a capture touched pending.stamp meanwhile, within
    the same CALLS_PER_RUN. `own` is the session whose hook started the job."""
    made = 0
    while True:
        with open(config.LOCK, "w") as lk:
            try:
                fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return
            stamp = os.path.getmtime(config.PENDING) if os.path.exists(config.PENDING) else 0
            made = run_distills(own, made)
        if (
            os.path.getmtime(config.PENDING) if os.path.exists(config.PENDING) else 0
        ) <= stamp or time.time() > pacing.START + pacing.JOB_TIMEOUT_S - pacing.CALL_RESERVE_S:
            return


def hook():
    """SessionStart, and the job after SessionEnd's own capture: register, capture, distill what is due."""
    tp = capture.event(pacing.JOB_TIMEOUT_S)
    if tp is not None:
        distill_all(tp or None)
