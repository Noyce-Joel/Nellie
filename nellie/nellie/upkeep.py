"""The run no one session is due for: the weekly topics consolidation of each project."""

import contextlib
import glob
import os
import re
import time

from nellie import config, disk, distill, github, llm, pacing, projects, schedule


def _slugs(memory_path):
    """The topic pages beside a memory.md, by slug."""
    return {
        os.path.basename(x)[:-3]
        for x in glob.glob(os.path.join(glob.escape(os.path.dirname(memory_path)), "topics", "*.md"))
    }


def consolidate(bins, client, status, made, seen):
    """Before the due loop: each project key with a memory.md, one call each when due, through `client` (the one
    whose hook started this job, or the only one with a binary) and the same pause, cap, ledger and state lock as a
    distill (state.consolidated[key]: at, since, fails, next, reviewed). A project is due 7 days after its last one if
    a distill came since; the first at once if there are facts from an older version to file (memory.md decisions and
    gotchas), else the week starts then. A failure retries the next day, on schedule again after MAX_FAILS; a systemic
    one pauses every call, as for a distill."""
    mds = sorted(disk.store_glob(config.M, "memory.md"))
    for k in [os.path.basename(os.path.dirname(p)) for p in mds]:
        prep, stage, mp = None, "prepare", os.path.join(config.M, "projects", k, "memory.md")
        try:
            with schedule.lock():
                state, now, model, claude = schedule.load(), time.time(), config.opt("model", "haiku"), bins[client]
                if projects.blocked(k, state=state):
                    continue
                st = state.setdefault("consolidated", {}).setdefault(k, {})
                if "at" not in st and not re.search(r"(?m)^- \[[dg]\d", disk.read(mp)):
                    st["at"] = now  # nothing from an older version to file: the wait starts now
                    config.save(config.STATE2, state)
                if (
                    now < st.get("next", 0)
                    or "at" in st
                    and not (st.get("since", 0) > st["at"] and now - st["at"] >= 7 * config.DAY_S)
                ):
                    continue
                if config.disabled() or model == "none" or not claude or not pacing.can_call(state, made):
                    break  # no claude: the distills pause on it; a success sets `at`, so an unlogged one can't repeat
                here = {e["key"]: projects.root_of(e) for e in state["sessions"].values()}
                prs = (
                    github.pr_status(here[k], {p: e for p, e in state["sessions"].items() if e["key"] == k})
                    if k in here
                    else None
                )
                prep = distill.prepare(
                    {"distilled": 0},
                    mp,
                    "",
                    st.get("reviewed", {}),
                    status=prs,
                    facts=github.repo_facts(here[k]) if k in here else "",
                )
                prep["client"] = client
            if projects.blocked(k, state=state):
                continue
            stage = "call"
            made += 1
            out, res = distill.call(
                prep, claude, config.opt("codex_model", "gpt-6-luna") if client == "codex" else model
            )
            stage = "commit"
            with schedule.lock():
                state = schedule.load()
                if projects.blocked(k, state=state):
                    llm.log_call(config.LEDGER, {"sid": "consolidate:" + k}, res, prep, 0, 0, "excluded")
                    continue
                old = _slugs(mp)
                applied, rejected = distill.commit(
                    {"distilled": 0},
                    mp,
                    dict(out, session_line=""),
                    prep["snap_md"],
                    prep["pending"],
                    "",
                    prep["pages"],
                    8,
                    closed=prs and prs.closed,
                )
                with contextlib.suppress(OSError):
                    llm.log_call(config.LEDGER, {"sid": "consolidate:" + k}, res, prep, applied, rejected)
                stage = "done"
                st = state.setdefault("consolidated", {}).setdefault(k, {})  # not saved before the call
                # pages it made are reviewed too: they hold what it sent
                new = _slugs(mp) - old
                st.update(
                    fails=0,
                    last_error=None,
                    reviewed={
                        **st.get("reviewed", {}),
                        **{
                            s: time.strftime("%Y-%m-%d")
                            for s in new | {os.path.basename(p)[:-3] for p in prep.get("pages", ())}
                        },
                    },
                )
                st["at"] = time.time()
                pacing.ok(state)
                config.save(config.STATE2, state)
                seen.update(
                    (os.path.join(config.M, "projects", e["key"]), projects.root_of(e))
                    for e in state["sessions"].values()
                    if k == e["key"]
                )
        except Exception as ex:  # noqa: BLE001 - recorded, never raised into Claude
            pacing.run_failed(k, ex, prep, status, stage)
    return made
