"""Facts from gh and git: PR and commit states for open work, and what a repo is built with."""

import contextlib
import json
import os
import re
import shutil
import subprocess
import time

from nellie import config, disk, distill, memory, projects, redact, schedule

REF_RUNS = 10  # gh/git runs a job makes for the PRs and commits open work names (ref_check); a render makes none
MANIFESTS = (
    "package.json",
    "pyproject.toml",
    "Cargo.toml",
    "go.mod",
    "Makefile",
    "Gemfile",
    "pom.xml",
    "build.gradle",
    "requirements.txt",
    "manage.py",
    "pnpm-workspace.yaml",
    "turbo.json",
    "tsconfig.json",
    "uv.lock",
    "pnpm-lock.yaml",
    "yarn.lock",
    "bun.lock",
    "Dockerfile",
)  # names only: what a project is built with
PR_REF = re.compile(r"(?:[\w.-]+\s+)?(?:draft\s+)?(?:PR\s+)?#(\d{1,6})\b", re.I)


def pr_status(root, mine, runs=0):
    """warn's line annotator for digest.render: " (#N merged <date>)" or " (#N closed unmerged)" for each PR a line
    names that GitHub has closed (`gh pr view`), " (<sha> pushed)" for a commit an "unpushed" line names that a remote
    branch now has. A PR resolves by the repo named just before it or earlier in the line, or, after "PR", the repo
    opening the parenthesis after it, else the default: the repo that holds >= 80% of this project's sessions, or
    the only one. A bare "#N" with neither is skipped. `runs`: how many gh/git runs it may make; none (gh.json
    only) for every render, and a distill's view of its open lines. The function it
    returns also has .closed(line): the latest close date if every PR the line names has merged or closed, else
    None (the closing rule, c.expire); and .left: [runs it may still make]."""
    project = next((e.get("key") for e in mine.values()), None)
    rm = projects.repos(root, [x for e in mine.values() for x in (e.get("start"), e.get("last_cwd")) if x])
    if not rm:
        return None
    ran = [
        r
        for e in mine.values()
        if (x := e.get("last_cwd") or e.get("start"))
        for r in [projects.repo_root(x)]
        if r in rm
    ]
    top = max(set(ran), key=ran.count, default=None)
    dflt = top if top and ran.count(top) >= 0.8 * len(ran) else next(iter(rm)) if len(rm) == 1 else None
    gh = (
        os.environ.get("NELLIE_GH_BIN")
        if "NELLIE_GH_BIN" in os.environ
        else (
            shutil.which("gh")
            or next((b for b in ("/opt/homebrew/bin/gh", "/usr/local/bin/gh") if os.path.exists(b)), None)
        )
    )
    git, cache, left = os.environ.get("NELLIE_GIT_BIN", "/usr/bin/git"), disk.load(config.GH, {}), [runs]
    cache = cache if isinstance(cache, dict) else {}
    env = dict(os.environ, GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1")

    def ask(key, argv, timeout, parse):
        """[state, date, checked] from gh.json, rechecked after 30 min while OPEN or unpushed; a failed run stops
        the runs for this render and caches nothing. ponytail: gh.json is never pruned, and two renders racing may
        each drop the other's new entry (it is only asked again)."""
        hit = cache.get(key)
        if not (isinstance(hit, list) and len(hit) == 3 and isinstance(hit[2], (int, float))):
            hit = None
        elif hit[0] not in ("OPEN", "unpushed") or time.time() - hit[2] < 1800:
            return hit
        if left[0] <= 0 or not argv[0] or not os.access(argv[0], os.X_OK) or projects.blocked(project, root):
            return hit
        left[0] -= 1
        try:
            got = parse(
                subprocess.run(argv, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL, env=env)
            )
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError):
            got = None
        if not got:
            left[0] = 0
            return hit
        cache[key] = [*got, time.time()]
        with contextlib.suppress(OSError):
            disk.atomic_write(config.GH, json.dumps(cache))
        return cache[key]

    def gh_parse(p):
        if "Could not resolve to a PullRequest" in p.stderr:
            return ["none", ""]
        j = json.loads(p.stdout) if p.returncode == 0 else None
        return j and [j["state"], (j.get("mergedAt") or j.get("closedAt") or "")[:10]]

    def git_parse(p):
        if p.returncode == 0:
            return ["pushed" if p.stdout.strip() else "unpushed", ""]
        return ["none", ""] if re.search(r"(?i)malformed|unknown commit|no such commit", p.stderr) else None

    names = {n: r for r, (_, ns) in rm.items() for n in ns}
    alts = "|".join(map(re.escape, sorted(names, key=len)[::-1]))  # longest first
    name_re = re.compile(rf"(?<![\w.-])({alts})(?![\w.-])", re.I)

    def look(line):
        line = redact.redact(line)
        out, first, hits = [], None, [(x.end(), names[x.group(1).lower()]) for x in name_re.finditer(line)]
        prs = []  # each PR the line names: its [state, date, checked], or None if it can't be resolved or asked
        for m in PR_REF.finditer(line):
            pr = re.match(r"(?i)\S*\s*(draft\s+)?PR\s", m.group(0)) is not None
            before, paren = [r for end, r in hits if end <= m.start(1)], re.match(r"\s*\(", line[m.end() :])
            paren = paren and name_re.match(line, m.end() + paren.end())  # "PR #1790 (webapp, ...)"
            r = before[-1] if before else (names[paren.group(1).lower()] if paren else dflt) if pr else None
            if not (r and rm[r][0] and gh):
                prs.append(None)
                continue
            first = first or r
            st = ask(
                f"{rm[r][0]}#{m.group(1)}",
                [gh, "pr", "view", m.group(1), "-R", rm[r][0], "--json", "state,mergedAt,closedAt"],
                3,
                gh_parse,
            )
            prs.append(st)
            out += (
                [f" (#{m.group(1)} merged {st[1]})"]
                if st and st[0] == "MERGED"
                else [f" (#{m.group(1)} closed unmerged)"]
                if st and st[0] == "CLOSED"
                else []
            )
        unpushed = re.search(r"(?i)unpushed|not pushed", line)  # a session line's [sid8] is no commit
        for sha in dict.fromkeys(re.findall(r"\b[0-9a-f]{7,40}\b", re.sub(r"\[\w{8}\]", "", line)) if unpushed else ()):
            for r in [first or dflt] if first or dflt else rm:
                st = ask(f"{r}@{sha}", [git, "-C", r, "branch", "-r", "--contains", sha], 2, git_parse)
                out += [f" ({sha} pushed)"] if st and st[0] == "pushed" else []
                if st and st[0] != "none":
                    break
        return "".join(dict.fromkeys(out)), prs

    def status(line):
        return look(line)[0]

    def closed(line):
        prs = look(line)[1]
        return (
            max(st[1] for st in prs)
            if prs and all(st and st[0] in ("MERGED", "CLOSED") and st[1] for st in prs)
            else None
        )

    status.closed, status.left = closed, left
    return status


def ref_check(state, seen):
    """Once a job, with no lock held, ask GitHub and git about the PRs and unpushed commits that open-work lines
    name: REF_RUNS runs at most across every project, the most recently written memory.md first. The answers go to
    gh.json, which every render and distill reads without a run. Then, under the state lock, each project drops the
    open lines whose PRs all closed 3 days ago or more (c.close_open)."""
    left, today, done = REF_RUNS, disk.utc_today(), []
    for mp in sorted(disk.store_glob(config.M, "memory.md"), key=lambda f: disk.stat(f) or (0,), reverse=True):
        with contextlib.suppress(OSError, ValueError):
            key = os.path.basename(os.path.dirname(mp))
            if projects.blocked(key, state=state):
                continue
            mine = {p: e for p, e in state["sessions"].items() if e.get("key") == key}
            opens = [f["text"] for f in memory.parse(disk.read(mp))["facts"] if f["type"] == "open"]
            st = pr_status(projects.root_of(next(iter(mine.values()))), mine, left) if mine and opens else None
            if st:
                for x in opens:
                    st(x)
                left = st.left[0]
                done.append((mp, projects.root_of(next(iter(mine.values()))), st))
    with schedule.lock():
        for mp, root, st in done:
            with contextlib.suppress(OSError, ValueError):
                if not projects.blocked(
                    os.path.basename(os.path.dirname(mp)), root, state=state
                ) and distill.close_open(mp, st.closed, today):
                    seen.add((os.path.dirname(mp), root))


def repo_facts(root):
    """What a distill is shown the one time it is asked what the project is, read by code from the project's own
    folder (no git run): its folder name, the git repos inside it, its manifest files, package.json's script names, the
    README's first 1,200 characters. "" for a folder that is gone."""
    real = os.path.realpath(root)
    if not os.path.isdir(real):
        return ""
    kids = [os.path.basename(r) for r in projects.repos(real, []) if r != real]
    ask = [f"folder: {os.path.basename(real)}"] + ([f"git repos inside: {', '.join(sorted(kids)[:8])}"] if kids else [])
    with contextlib.suppress(OSError, ValueError):
        have = sorted(n for n in os.listdir(real) if n in MANIFESTS)
        ask += [f"files: {', '.join(have)}"] if have else []
        if "package.json" in have:
            scripts = disk.load(os.path.join(real, "package.json"), {}).get("scripts")
            ask += (
                [f"package.json scripts: {', '.join(list(scripts)[:20])}"]
                if isinstance(scripts, dict) and scripts
                else []
            )
    for n in ("README.md", "README", "readme.md", "README.rst", "README.txt"):
        with contextlib.suppress(OSError, ValueError):
            text = disk.read(os.path.join(real, n))[:1200].strip()
            if text:
                ask.append(f"{n} starts:\n{text}")
                break
    return "\n".join(ask)
