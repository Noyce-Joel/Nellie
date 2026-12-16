"""nellie <command>: the hooks' entry points and the commands you run."""

import contextlib
import glob
import json
import os
import signal
import sys
import time

from nellie import capture, config, disk, edits, handoff, inject, jobs, pacing, projects, schedule, transcripts

CAPTURE_TIMEOUT_S = 30  # SessionEnd's hook timeout is 15 s
SYNC_CAPTURE_TIMEOUT_S = 10
RENDER_S = 2  # show --render, inside the SessionStart hook: the wait for the state lock included


def capture_cmd(sync=False):
    tp = capture.event(SYNC_CAPTURE_TIMEOUT_S if sync else CAPTURE_TIMEOUT_S, capture=True)
    if tp and not sync:  # SessionEnd's own job distills, after the hook
        capture.arm(pacing.JOB_TIMEOUT_S)
        jobs.distill_all(tp)


def retry(view=None):
    """Run by you: lift a pause and every back-off now, and rewrite the digests. Skipped spans stay skipped; their
    text is in the archive."""
    with schedule.lock():
        st = schedule.load()
        st.update(pause_until=0, backoff_s=0, consecutive_failures=0)
        for e in st["sessions"].values():
            e.update(fails=0, next_attempt=0, first_fail_at=None, last_error=None)
        config.save(config.STATE2, st)
        for pdir, root in {
            (os.path.join(config.M, "projects", e["key"]), projects.root_of(e)) for e in st["sessions"].values()
        }:
            with contextlib.suppress(OSError, ValueError):
                inject.warn(pdir, root, disk.load(config.STATUS, {}), st)
        inject.warn_global()
    if view:
        return view.message("Retry", "Pause and back-offs cleared.")
    print("nellie: pause and back-offs cleared")


def adopt(hours=None, view=None):
    """Run by you, once after installing: archive the sessions that began before Nellie was installed, so run none of
    its hooks, and wrote in the last `hours`; from their start, model-free. The jobs distill them as usual. By default
    30 days where a project has no memory.md yet, else 1, so no session older than its memory is distilled after it. It
    excludes what the hooks last saw in exclude_paths (a terminal has no plugin options) and can't see a project's
    own plugin settings, so check what it lists."""

    def skipped(path, reason):
        if view:
            view.adoption(path, reason=reason)
        else:
            print(f"skipped {path}: {reason}")

    if view:
        view.heading("Adopt")
    state, excludes, n = disk.load(config.STATE2, {}), projects.excluded(), 0
    for tp in sorted(glob.glob(os.path.join(glob.escape(os.path.expanduser("~/.claude/projects")), "*", "*.jsonl"))):
        age = time.time() - os.path.getmtime(tp)
        if tp in state.get("sessions", {}) or age > (hours or 720) * 3600:
            continue
        cwd = projects.start_cwd(tp)
        cwd = cwd and os.path.realpath(cwd)
        if not cwd or transcripts.under(cwd, excludes):
            skipped(tp, "in exclude_paths" if cwd else "no folder in its first records")
            continue
        root = projects.repo_root(cwd)
        if projects.ignored(root, cwd):
            skipped(tp, "a temp or app-data folder")
            continue
        pdir = projects.project_dir(root)
        if projects.blocked(os.path.basename(pdir), root, cwd):
            skipped(tp, "project in exclude_paths")
            continue
        if hours is None and age > 24 * 3600 and os.path.exists(os.path.join(pdir, "memory.md")):
            continue
        os.makedirs(pdir, mode=0o700, exist_ok=True)
        capture.capture_session(
            tp, os.path.basename(tp)[: -len(".jsonl")], os.path.basename(pdir), pdir, excludes, root=root, start=cwd
        )
        n += 1
        if view:
            view.adoption(tp, root=root)
        else:
            print(f"adopted {tp} ({root})")
    if view:
        view.line(f"{n} session{'s' if n != 1 else ''} adopted. The next Nellie job distills what is due.")
        return
    print(f"nellie: {n} session(s) adopted; the next Nellie job distills what is due")


def projects_cmd(view=None):
    """Run by you: every project folder: live (a folder on disk points at it), ignored (a temp or app-data folder) or
    orphan (none does: it was deleted, or moved); its sessions; its name; where it is, or was. An orphan's files stay
    in ~/.nellie/projects/<name>/: nothing loads them, and you can search them or copy lines into another project's
    files by hand."""
    have, rows = projects.rows(), []
    for d in sorted(os.path.basename(p[:-1]) for p in disk.store_glob(config.M, "")):
        paths = [p for p, k in have if k == d]
        live = [p for p in paths if os.path.isdir(p)]
        n = len(glob.glob(os.path.join(glob.escape(config.M), "projects", d, "sessions", "*.md")))
        state = "live" if live else "ignored" if paths and projects.ignored(paths[0]) else "orphan"
        if view:
            rows.append((state, n, d, live or paths))
        else:
            print(f"{state:8}{n:5} sessions  {d}  {', '.join(live or paths) or '(folder unknown)'}")
    if view:
        view.projects(rows, projects.repo_root(os.getcwd()))


def status_cmd(view=None):
    st, state = disk.load(config.STATUS, {}), disk.load(config.STATE2, {})
    sessions = state.get("sessions", {})
    data = {
        **st,
        "calls_today": config.calls_today(),
        "daily_call_cap": config.opt("daily_call_cap", 80),
        "paused_until": state.get("pause_until") or None,
        "pending_chars": sum(e["conv_len"] - e["distilled"] for e in sessions.values()),
        "failing": {p: e.get("last_error") for p, e in sessions.items() if e.get("last_error")},
        "skipped": {
            p: e["skipped"] for p, e in sessions.items() if isinstance(e.get("skipped"), list) and e["skipped"]
        },
    }
    if view:
        return view.status(data)
    print(json.dumps(data, indent=1))


def render():
    """show --render: hook.sh runs it at SessionStart when a memory file was saved after the digest it is about to print,
    which means you edited one, or when paths.tsv doesn't list the folder: a second clone of a repo is matched to its
    project here (project_dir). Your edits are made to stick (c.settle_all: an edited line pinned, a typed one adopted,
    a deleted one tombstoned) and the digest is written again, this folder's and the one every folder gets. RENDER_S
    seconds at most, including the wait for the lock. After a timeout, hook.sh skips a digest still waiting for
    a captured turn, otherwise prints the digest it has. No model call, no gh or git run."""
    signal.alarm(RENDER_S)
    if config.disabled():
        return
    cwd = os.path.realpath(os.getcwd())
    root = projects.repo_root(cwd)
    pdir = (
        None
        if projects.ignored(root, cwd) or transcripts.under(cwd, projects.excluded())
        else projects.project_dir(root, False)
    )
    if pdir and projects.blocked(os.path.basename(pdir), root, cwd):
        pdir = None
    with schedule.lock():
        with contextlib.suppress(OSError, ValueError):
            edits.settle_all([config.M] + [pdir] * bool(pdir), disk.utc_today())
        if pdir and os.path.isdir(pdir):
            inject.warn(pdir, root, disk.load(config.STATUS, {}), schedule.load())
        inject.warn_global()


def show(view=None):
    def message(text):
        return view.message("Digest", text) if view else print(text)

    root = projects.repo_root(os.getcwd())
    if projects.ignored(root, os.getcwd()):
        return message(f"no memory for this folder: {root} is a temp or app-data folder, so Nellie keeps nothing here")
    pdir = projects.project_dir(root, False)
    if projects.blocked(os.path.basename(pdir) if pdir else "", root, os.getcwd()):
        return message("no memory for this folder: disabled or excluded")
    f = os.path.join(pdir, "inject.json") if pdir else None
    profile = disk.stat(config.USER)
    marker = inject.render_marker(pdir) if pdir else None
    profile_newer = profile and profile[0] > (disk.stat(f or config.GLOBAL) or (0,))[0]
    if profile_newer or (marker and os.path.exists(marker)):
        render()
        if marker and os.path.exists(marker):
            return message("memory refresh pending for this folder")
    # Match SessionStart even before this folder has a project digest.
    out = (disk.load(f, {}) if f else {}) or disk.load(config.GLOBAL, {})
    text = (
        handoff.context(out, pdir, os.getcwd())
        .get("hookSpecificOutput", {})
        .get("additionalContext", "no memory yet for this folder" + (f" ({f})" if f else ""))
    )
    if view:
        return view.digest(text)
    print(text)


USAGE = """usage: nellie <command>
  doctor     check local memory without making changes [--json]
  profile    review shared background for Claude Code and Codex [--help]
  status     last success and error, pause, pending text, calls today
  show       the digest a new session in this folder would get
  why        inspect this checkout’s handoff and sources [id] [--dismiss]
  retry      lift the pause and every back-off now
  adopt      archive recent sessions from before Nellie was installed (--hours N)
  projects   every project: live, orphan or ignored"""


def main():
    name = sys.argv[1] if len(sys.argv) > 1 else "status"
    args = sys.argv[2:]
    # Hook entry points never load the terminal view or change their output.
    if name == "hook":
        return jobs.hook()
    if name == "capture":
        return capture_cmd("--sync" in args)
    if name == "show" and "--render" in args:
        return render()

    view = None
    if sys.stdout.isatty() and "--plain" not in args and not (name in ("status", "doctor") and "--json" in args):
        from nellie import terminal

        view = terminal.View()
    if name == "doctor":
        from nellie import doctor

        sys.exit(doctor.run(args, view))
    if name == "profile":
        from nellie import profile

        sys.exit(profile.run([a for a in args if a != "--plain"], view))
    if name == "why":
        return handoff.why([a for a in args if a != "--plain"], view)
    if name == "adopt":
        hours = float(args[args.index("--hours") + 1]) if "--hours" in args else None
        return adopt(hours, view)
    cmd = {"status": status_cmd, "retry": retry, "show": show, "projects": projects_cmd}.get(name)
    if cmd:
        return cmd(view)
    if view:
        view.help(USAGE)
    else:
        print(USAGE)
    sys.exit(0 if name in ("-h", "--help", "help") else 2)
