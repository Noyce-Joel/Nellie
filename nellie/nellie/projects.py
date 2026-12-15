"""Which project a folder is: paths.tsv, which hook.sh reads too."""

import contextlib
import os
import re

from nellie import config, disk, schedule, transcripts


def repo_root(cwd):
    """Same rule as hook.sh: the git common dir's root (worktrees map to the main repo), else the cwd. A .git file
    whose git dir is gone or has no commondir (a submodule, a --separate-git-dir repo) roots at its own folder."""
    d = os.path.realpath(cwd)
    while d != "/":
        g = os.path.join(d, ".git")
        if os.path.isdir(g):
            return d
        if os.path.isfile(g):
            gd = open(g).readline().strip()
            gd = os.path.join(d, gd[len("gitdir: ") :] if gd.startswith("gitdir: ") else gd)
            cd = os.path.join(gd, "commondir")
            if not os.path.isfile(cd):  # no git dir (its repo moved), a submodule or a --separate-git-dir repo
                return d
            gd = os.path.realpath(os.path.join(gd, open(cd).readline().strip()))
            # ponytail: a submodule's linked worktree still maps inside .git/modules (shared, stable, but not its checkout's)
            return gd[: -len("/.git")] if gd.endswith("/.git") else gd
        d = os.path.dirname(d)
    return os.path.realpath(cwd)


def repos(root, cwds):
    """{repo: (owner/repo or None, its names)}: the root, its child folders with a .git, and the sessions' repos. The
    GitHub name is origin's url in .git/config (no git run); names are the folder, the GitHub name, and initials."""
    kids = []
    with contextlib.suppress(OSError):
        kids = [
            os.path.join(root, d) for d in sorted(os.listdir(root)) if os.path.exists(os.path.join(root, d, ".git"))
        ]
    out = {}
    for r in dict.fromkeys(repo_root(x) for x in [root, *kids, *cwds]):
        try:
            cfg = open(os.path.join(r, ".git", "config"), errors="replace").read()
        except OSError:
            continue
        m = re.search(
            r'\[remote "origin"\][^\[]*?url\s*=\s*\S*github\.com[:/]([\w.-]+/[\w.-]+?)(?:\.git)?\s', cfg + "\n"
        )
        names = {os.path.basename(r).lower()} | ({m.group(1).split("/")[1].lower()} if m else set())
        out[r] = (m and m.group(1), names | {"".join(w[:1] for w in n.split("-")) for n in names if "-" in n})
    return out


def start_cwd(transcript):
    """The folder the session started in (first cwd in its transcript). Sessions are filed there, as Claude Code
    files its own transcripts: the cwd at SessionEnd can be wherever the agent last cd'd to."""
    try:
        with open(transcript, errors="replace") as f:
            for r in transcripts.records(line for _, line in zip(range(50), f)):
                cwd = r.get("cwd")
                if cwd and isinstance(cwd, str) and "\0" not in cwd:  # anything else never breaks a capture
                    return cwd
    except (OSError, TypeError):
        pass
    return None


def origin(root):
    """The repo's origin as host/path, from .git/config (no git run): lower case, with no scheme, ".git" or trailing
    slash, and no user or standard port, so the ssh and https forms of one repo agree. The user is kept where the
    path is relative to their home (alice@box:proj), and any other port is kept: those name different repos. "" for
    no origin, or one that is a local path (a folder on this machine, not a project)."""
    try:
        cfg = open(os.path.join(root, ".git", "config"), errors="replace").read()
    except OSError:
        return ""
    url = re.search(r'\[remote "origin"\][^\[]*?^\s*url\s*=\s*(\S+)', cfg, re.M)
    url = url.group(1) if url else ""
    m = re.match(r"(?i)(?!file:)[a-z][a-z0-9+.-]*://(?:[^@/]*@)?([^/:]+)(:\d+)?/(.+)$", url)
    if m:
        host, path = (
            m.group(1) + (m.group(2) if m.group(2) not in (None, ":22", ":443", ":80", ":9418") else ""),
            m.group(3),
        )
    else:
        m = re.match(r"(?:([^@/]+)@)?([^/:]+):(?!/)(.+)$", url)  # scp form: git@host:owner/repo
        if not m:
            return ""
        host, path = (m.group(1) + "@" if m.group(1) and "/" not in m.group(3) else "") + m.group(2), m.group(3)
    return (host + "/" + re.sub(r"(\.git)?/*$", "", path)).lower()


def rows():
    """paths.tsv as [(folder, project folder name)]: the lookup hook.sh reads with sh builtins."""
    try:
        text = open(config.PATHS, encoding="utf-8", errors="replace").read()
    except OSError:  # not there, or not a file: hook.sh goes by the path's name
        return []
    return [tuple(x.split("\t", 1)) for x in text.split("\n") if "\t" in x]


def project_dir(root, create=True):
    """~/.nellie/projects/<name> for the folder `root` (a repo_root), made known if new: the one place a folder
    becomes a project. Its paths.tsv line ("<folder><tab><name>") names it. A folder with none is a clone of the
    origin of exactly one listed folder, and shares its project; else it is named after its path
    (/Users/you/app is Users-you-app, "-2" if another folder holds that name), and a project folder of that name
    already on disk (an older store's) is its own. None for an unknown folder when not `create` (show, render).
    A line is written under the state lock, so never call this while holding it; a path or a name with a tab or a
    newline is never written (hook.sh then asks Python at every start).
    ponytail: path keying. A repo that moves or is renamed starts a new project, and its old one stays on disk
    under its old name (`nellie projects` lists it); add a folder identity if moves turn out common."""

    def mapped(paths):
        # Old "/" rows had an empty key, then "-2", "-3" etc. Keep those rows and their folders untouched.
        return next((k for p, k in paths if p == root and k and not (root == "/" and re.fullmatch(r"-\d+", k))), None)

    d = mapped(rows())
    if d:
        return os.path.join(config.M, "projects", d)
    with schedule.lock():
        have = rows()
        d = mapped(have)
        org = origin(root) if not d else ""
        same = {k for p, k in have if org and origin(p) == org}  # a second clone of one repo: one memory
        d = d or (same.pop() if len(same) == 1 else None)
        if not d:
            name, n, taken = root.lstrip("/").replace("/", "-") or "filesystem-root", 1, {k for _, k in have}
            d = name
            while d in taken or root == "/" and os.path.lexists(os.path.join(config.M, "projects", d)):
                n += 1
                d = f"{name}-{n}"
            if not create and not os.path.isdir(os.path.join(config.M, "projects", d)):
                return None
        if not re.search(r"[\t\n]", root + d):
            with contextlib.suppress(OSError):  # something else is in its place: slower lookups, never a lost capture
                disk.atomic_write(config.PATHS, "".join(f"{p}\t{k}\n" for p, k in sorted({*have, (root, d)})))
    return os.path.join(config.M, "projects", d)


IGNORED_HOME = ("Library/Application Support", "Library/Caches", ".cache", ".local/share/Trash", ".Trash", ".nellie")


def ignored(root, cwd=None):
    """Temp and app-data folders get no memory, since a session can't start in the same one twice.
    The session's own folder is checked (a dotfiles repo at ~ doesn't make ~/Library/Caches a project), except in a
    linked worktree outside its repo, where the repo's root is (a /tmp worktree of ~/code/app is that repo's).
    NELLIE_INCLUDE_PATHS (comma-separated folders, unset by default) lifts the temp rule under them, never the app-data
    one: the tests run in temp folders. The home folder itself is a project. ponytail: no case folding
    (macOS); Windows paths later."""
    cwd = os.path.realpath(cwd) if cwd else root
    p, home = cwd if transcripts.under(cwd, [root]) else root, os.path.realpath(os.path.expanduser("~"))
    td = os.path.realpath(os.environ.get("TMPDIR") or "/tmp")
    tmp = [os.path.realpath(x) for x in ("/tmp", "/var/tmp", "/var/folders")] + [td] * (
        not transcripts.under(home, [td])
    )
    app = [os.path.join(home, d) for d in IGNORED_HOME] + [
        os.path.realpath(os.path.expanduser(x)) for x in [os.environ.get("XDG_CACHE_HOME")] if x
    ]
    keep = [
        os.path.realpath(os.path.expanduser(x.strip()))
        for x in os.environ.get("NELLIE_INCLUDE_PATHS", "").split(",")
        if x.strip().startswith(("/", "~"))
    ]  # a relative entry would depend on the job's cwd: it means nothing
    return not transcripts.under(home, [p]) and (
        transcripts.under(p, tmp) and not transcripts.under(p, keep) or transcripts.under(p, app)
    )


def excluded():
    """Exclusions from either client apply to their shared store."""
    options = disk.load(os.path.join(config.M, "options.json"), {})
    paths = options.get("exclude_paths") if isinstance(options, dict) else None
    values = [config.opt("exclude_paths", ""), os.environ.get("CLAUDE_PLUGIN_OPTION_EXCLUDE_PATHS", "")]
    values.extend(paths if isinstance(paths, list) else [paths])
    return list(
        dict.fromkeys(
            os.path.realpath(os.path.expanduser(p.strip()))
            for value in values
            if isinstance(value, str)
            for p in value.split(",")
            if p.strip()
        )
    )


def blocked(key, root=None, cwd=None, state=None, target=None):
    """An excluded repo root blocks its shared memory, including other clones and linked worktrees. An excluded
    subfolder blocks that session or edit. Resolve from saved roots as well as paths.tsv for jobs without a cwd."""
    if config.disabled():
        return True
    excludes = excluded()
    if not excludes:
        return False
    paths = [root, cwd, target]
    if key:
        paths += [p for p, k in rows() if k == key]
        if state is None:
            state = disk.load(config.STATE2, {})
        paths += [
            e.get("root") or e.get("cwd") or root_of(e)
            for e in state.get("sessions", {}).values()
            if e.get("key") == key
        ]
        if not any(paths):
            return True  # no way to locate an orphan memory safely
    return any(transcripts.under(os.path.realpath(p), excludes) for p in set(paths) if p)


def hook_blocked(key, ev):
    cwd = os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
    return blocked(key, cwd, ev.get("cwd") or os.getcwd(), target=(ev.get("tool_input") or {}).get("file_path"))


def root_of(e):
    """Where a session's project is on disk: where it ran (an older version's entries lack root; display only)."""
    return e.get("root") or "/" + e["key"].replace("-", "/")
