"""state.v2.json: each session's offsets and what is due, under one lock."""

import contextlib
import fcntl
import json
import os
import time

from nellie import config, transcripts

FINAL_IDLE_S = 24 * 3600
MIN_PENDING = 500


@contextlib.contextmanager
def lock():
    """Held for milliseconds, never during a model call: every read-modify-write of state.v2.json, every archive
    append and card rewrite, every memory.md write. Per-turn captures and a running distill can't undo each other."""
    os.makedirs(config.M, mode=0o700, exist_ok=True)  # e.g. you deleted ~/.nellie while sessions were open
    with open(config.LOCK_STATE, "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def load():
    """state.v2.json, empty if it doesn't exist. One that can't be read raises: the job stops
    rather than write over every session's offsets."""
    try:
        with open(config.STATE2) as f:
            st = json.load(f)
    except FileNotFoundError:
        st = {"version": config.VERSION, "sessions": {}}
        config.save(config.STATE2, st)
    if st.get("version", 0) > config.VERSION:
        raise SystemExit("nellie: state.v2.json was written by a newer Nellie; not touching it")
    return st


def last_seen(path, e):
    try:
        return os.path.getmtime(path)
    except OSError:  # transcript gone: its last captured activity
        t = transcripts.local(e.get("last_activity"))
        return t.timestamp() if t and t.timestamp() <= time.time() else 0  # a future one is a wrong clock


def finality(path, e, now):
    """(final, can_skip): a tail is final once its session ended, was compacted after `distilled`, or has been
    idle a day; only an end or a day's idle finishes a short agent-only tail without a call."""
    done = e.get("ended") or now - last_seen(path, e) >= FINAL_IDLE_S
    return done or (e.get("compacted") or 0) > e["distilled"], done


def due(sessions, now):
    """Sessions in any repo with undistilled archive text that are due: T chars waiting, or 500 and idle
    >= idle_minutes, or any at all once final. Fewest strikes first (a healthy session probes before a failing one),
    then the oldest waiting text first: an old excerpt distilled after a newer one re-adds work the newer one
    finished. A session that just ended can wait its turn: SessionEnd has already captured it into its archive."""
    t_chars, idle_s, out = config.opt("distill_chars", 36000), config.opt("idle_minutes", 10) * 60, []
    for path, e in sessions.items():
        pend, seen = e["conv_len"] - e["distilled"], last_seen(path, e)
        if pend > 0 and (
            pend >= t_chars or (pend >= MIN_PENDING and now - seen >= idle_s) or finality(path, e, now)[0]
        ):
            # when its waiting text starts, as near as the state knows. ponytail: seg_from is the session's last
            # activity at its last commit, not the exact time of its next line (the archive has no per-line times),
            # so a part-distilled session sorts a little late
            out.append((e.get("fails", 0), str(e.get("seg_from") or e.get("started") or ""), len(out), path))
    return [p for *_, p in sorted(out)]


def job_order(paths, sess, own):
    """A job's due sessions: the project of the session that started it first, so the repo you're in is current
    soonest; due()'s order (oldest text first) within each part."""
    key = (sess.get(own) or {}).get("key")
    return sorted(paths, key=lambda p: key is None or sess[p].get("key") != key)


def touch_pending():
    with open(config.PENDING, "a"):
        os.utime(config.PENDING)
