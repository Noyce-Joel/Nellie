"""Which project a folder's sessions are filed in: repo roots, clones, paths.tsv, temp folders."""

import json
import os
import subprocess
import sys

from harness import HOME, PLUGIN, M, T, drive, env, fresh_home, run_hook, sessions, settle, transcript


def nellie_cmd_show(e, cwd):
    return subprocess.run(
        ["/usr/bin/python3", "-I", os.path.join(PLUGIN, "nellie"), "show"],
        capture_output=True,
        text=True,
        cwd=cwd,
        env=e,
        timeout=10,
    ).stdout


GIT_DRIVE = r'''
import shutil, subprocess, tempfile
G = ["/usr/bin/git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "init.defaultBranch=main",
     "-c", "protocol.file.allow=always"]
GE = {"HOME": os.environ["HOME"], "PATH": "/usr/bin:/bin", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}


def git(cwd, *a):
    return subprocess.run(G + list(a), cwd=cwd, env=GE, capture_output=True, text=True, check=True).stdout.strip()


def grepo(path, url=None):
    os.makedirs(path)
    git(path, "init", "-q")
    open(os.path.join(path, "README.md"), "w").write(path)
    git(path, "add", "-A")
    git(path, "commit", "-qm", "one")
    if url:
        git(path, "remote", "add", "origin", url)
    return path


def proj(folder):
    """The project a session in `folder` is filed in (None: no memory there); hook.sh must look up the same one."""
    r = nellie.projects.repo_root(folder)
    d = None if nellie.projects.ignored(r, os.path.realpath(folder)) else os.path.basename(nellie.projects.project_dir(r))
    sh = subprocess.run(["/bin/sh", os.path.join(sys.argv[1], "hook.sh"), "--key"], cwd=folder, capture_output=True,
                        text=True, env={"HOME": os.environ["HOME"], "PATH": "/usr/bin:/bin"}).stdout.split("\n")
    assert os.path.samefile(sh[0], r) and sh[1] == (d or ""), ("hook.sh and the package disagree", folder, sh, r, d)
    return d
'''


def test_repo_key_matches_between_sh_and_python():
    main, wt = os.path.join(T, "main"), os.path.join(T, "wt", "sub")
    os.makedirs(os.path.join(main, ".git", "worktrees", "wt"))
    os.makedirs(wt)
    with open(os.path.join(main, ".git", "worktrees", "wt", "commondir"), "w") as f:
        f.write("../..\n")
    with open(os.path.join(T, "wt", ".git"), "w") as f:
        f.write(f"gitdir: {main}/.git/worktrees/wt\n")
    sys.path.insert(0, PLUGIN)
    import nellie.archive
    import nellie.capture
    import nellie.cli
    import nellie.config
    import nellie.disk
    import nellie.distill
    import nellie.edits
    import nellie.github
    import nellie.inject
    import nellie.jobs
    import nellie.llm
    import nellie.memory
    import nellie.projects
    import nellie.redact
    import nellie.rules
    import nellie.schedule
    import nellie.transcripts  # noqa: E402

    # a submodule's checkout and a --separate-git-dir repo have a .git file but no commondir: the folder holding it
    # is the root, never a path inside another repo's .git
    g = ["/usr/bin/git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "protocol.file.allow=always"]
    ge = {"HOME": HOME, "PATH": "/usr/bin:/bin", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}
    lib, sup, sep = os.path.join(T, "lib"), os.path.join(T, "super"), os.path.join(T, "sep")
    for r in (lib, sup):
        subprocess.run(g + ["init", "-q", r], env=ge, check=True)
        subprocess.run(g + ["commit", "-q", "--allow-empty", "-m", "one"], cwd=r, env=ge, check=True)
    subprocess.run(g + ["submodule", "add", "-q", lib, "vendor/lib"], cwd=sup, env=ge, check=True, capture_output=True)
    subprocess.run(g + ["init", "-q", "--separate-git-dir", os.path.join(T, "sep.git"), sep], env=ge, check=True)
    os.makedirs(os.path.join(sep, "src"))
    gone = os.path.join(T, "gone-gitdir")  # a worktree whose repo moved: its folder, from any subfolder
    os.makedirs(os.path.join(gone, "sub"))
    with open(os.path.join(gone, ".git"), "w") as f:
        f.write("gitdir: /nonexistent/modules/x\n")
    crlf = os.path.join(T, "crlf")  # git reads a CRLF .git file; so must both of ours
    os.makedirs(os.path.join(crlf, "src"))
    with open(os.path.join(crlf, ".git"), "w") as f:
        f.write(f"gitdir: {main}/.git/worktrees/wt\r\n")
    bare = os.path.join(T, "bare.git")  # a bare repo's worktrees share one root, as before
    subprocess.run(g + ["init", "-q", "--bare", bare], env=ge, check=True)
    subprocess.run(g + ["-C", lib, "push", "-q", bare, "HEAD:refs/heads/main"], env=ge, check=True, capture_output=True)
    for b in ("b1", "b2"):
        subprocess.run(
            g + ["-C", bare, "worktree", "add", "-q", "-b", b, os.path.join(T, "bwt", b), "main"],
            env=ge,
            check=True,
            capture_output=True,
        )
    sub = os.path.join(sup, "vendor", "lib")
    os.makedirs(os.path.join(sub, "src"))
    for d, want in (
        (wt, main),
        (main, main),
        (T, T),
        (sub, sub),
        (os.path.join(sub, "src"), sub),
        (os.path.join(sep, "src"), sep),
        (os.path.join(gone, "sub"), gone),
        (os.path.join(crlf, "src"), main),
        (os.path.join(T, "bwt", "b1"), bare),
        (os.path.join(T, "bwt", "b2"), bare),
    ):
        sh = subprocess.run(
            ["/bin/sh", os.path.join(PLUGIN, "hook.sh"), "--key"],
            capture_output=True,
            text=True,
            cwd=d,
            env={"HOME": HOME, "PATH": "/usr/bin:/bin"},
        ).stdout.split("\n")[0]  # then: its project
        assert sh == nellie.projects.repo_root(d) == os.path.realpath(want), (d, sh, nellie.projects.repo_root(d))


def test_temp_and_app_data_folders_get_no_memory():
    """A folder a session can't return to (temp, app data) gets no memory; the home folder,
    ~/.claude, iCloud Drive and a temp worktree of a real repo do. NELLIE_INCLUDE_PATHS keeps memory anyway."""
    sys.path.insert(0, PLUGIN)
    import nellie.archive
    import nellie.capture
    import nellie.cli
    import nellie.config
    import nellie.disk
    import nellie.distill
    import nellie.edits
    import nellie.github
    import nellie.inject
    import nellie.jobs
    import nellie.llm
    import nellie.memory
    import nellie.projects
    import nellie.redact
    import nellie.rules
    import nellie.schedule
    import nellie.transcripts  # noqa: E402

    home, saved = "/nonexistent-nellie-home/u", dict(os.environ)  # not under a temp folder, as a real home isn't
    real = os.path.realpath(os.path.join(T, "code", "app"))
    os.makedirs(os.path.join(real, ".git"))
    wt = os.path.join("/private/tmp" if os.path.isdir("/private/tmp") else "/tmp", f"nellie-wt-{os.getpid()}")
    os.makedirs(os.path.join(real, ".git", "worktrees", "w"))
    with open(os.path.join(real, ".git", "worktrees", "w", "commondir"), "w") as f:
        f.write("../..\n")
    os.makedirs(wt)
    with open(os.path.join(wt, ".git"), "w") as f:
        f.write(f"gitdir: {real}/.git/worktrees/w\n")
    try:
        os.environ.update(HOME=home, TMPDIR=os.path.join(T, "tmpdir"))
        os.environ.pop("NELLIE_INCLUDE_PATHS", None)
        cases = {
            f"{home}/Library/Caches/x/y": True,
            "/tmp/x": True,
            "/private/tmp/x/y": True,
            "/var/folders/ab/T/z": True,
            "/var/tmp": True,
            os.path.join(T, "tmpdir", "p"): True,
            "/tmpfoo/x": False,
            "/": False,
            f"{home}/Library/Application Support/Claude/scratch-workspaces/s": True,
            f"{home}/Library/Caches/x": True,
            f"{home}/.cache/x": True,
            f"{home}/.Trash/old": True,
            f"{home}/.nellie": True,
            home: False,
            f"{home}/code/app": False,
            f"{home}/.claude": False,
            f"{home}/.codex": False,
            f"{home}/Library/Mobile Documents/com~apple~CloudDocs/p": False,
            f"{home}/Library/CloudStorage/Dropbox/p": False,
        }
        for p, want in cases.items():
            assert nellie.projects.ignored(os.path.realpath(p)) == want, (p, want)
        os.environ["NELLIE_INCLUDE_PATHS"] = T  # `real` stands in for ~/code/app, so it must not count as temp
        assert not nellie.projects.ignored(nellie.projects.repo_root(wt), wt), (
            "a /tmp worktree of a real repo keeps its repo's memory"
        )
        assert nellie.projects.ignored(os.path.realpath(wt)), "the temp folder itself, alone, gets none"
        del os.environ["NELLIE_INCLUDE_PATHS"]
        caches = os.path.join(home, "Library", "Caches", "x")  # a dotfiles repo at ~ roots everything at ~
        assert nellie.projects.ignored(home, caches) and not nellie.projects.ignored(home, os.path.join(home, "notes"))
        os.environ["TMPDIR"] = home  # a TMPDIR that is (or holds) your home never hides it
        assert not nellie.projects.ignored(os.path.join(home, "code", "app")) and nellie.projects.ignored(
            "/private/tmp/x"
        )
        os.environ["XDG_CACHE_HOME"] = os.path.join(home, "xdg-cache")
        assert nellie.projects.ignored(os.path.join(home, "xdg-cache", "pip"))
        os.environ["NELLIE_INCLUDE_PATHS"] = "relative/x, , /tmp/a"  # relative entries mean nothing; a boundary counts
        assert nellie.projects.ignored(os.path.realpath("/tmp/ab")) and not nellie.projects.ignored(
            os.path.realpath("/tmp/a/b")
        )
        os.environ["NELLIE_INCLUDE_PATHS"] = "~/, /tmp/b/"  # ~ and a trailing slash; it lifts the temp rule only
        assert not nellie.projects.ignored(os.path.realpath("/tmp/b/x"))
        assert nellie.projects.ignored(os.path.realpath(f"{home}/Library/Application Support/Claude/x")), (
            "app data stays out"
        )
    finally:
        os.environ.clear()
        os.environ.update(saved)
        os.remove(os.path.join(wt, ".git"))
        os.rmdir(wt)

    # end to end: no NELLIE_INCLUDE_PATHS, so the suite's own temp folder is ignored. Nothing is registered, made or
    # sent, and `show` says why
    r = os.path.join(T, "ign-repo")
    os.makedirs(os.path.join(r, ".git"))
    t = transcript("ign.jsonl", "ign1", "temp work " * 400, repo=r)
    e = env()
    del e["NELLIE_INCLUDE_PATHS"]
    calls = os.path.join(M, "ledger.tsv")
    before = open(calls).read() if os.path.exists(calls) else ""
    run_hook(
        "stop",
        {
            "session_id": "ign1",
            "transcript_path": t,
            "cwd": r,
            "hook_event_name": "Stop",
            "last_assistant_message": "ok",
        },
        e,
        cwd=r,
        wait=False,
    )  # no job runs: no status.json to wait for
    run_hook(
        "end",
        {"session_id": "ign1", "transcript_path": t, "cwd": r, "hook_event_name": "SessionEnd"},
        e,
        cwd=r,
        wait=False,
    )
    settle(e["HOME"])
    key = os.path.realpath(r).lstrip("/").replace("/", "-")
    assert not os.path.exists(os.path.join(M, "projects", key)), "no project folder"
    assert not os.path.exists(os.path.join(M, "state.v2.json")) or t not in sessions(), "never registered"
    assert (open(calls).read() if os.path.exists(calls) else "") == before, "no call"
    said = nellie_cmd_show(e, r)
    assert "temp or app-data folder" in said and "no memory yet" not in said, said
    new = os.path.join(T, "never-seen")
    os.makedirs(new)
    with open(os.path.join(new, "inject.json"), "w") as f:  # a file of the folder's own, not Nellie's
        json.dump({"hookSpecificOutput": {"additionalContext": "NOT-NELLIES"}}, f)
    said = nellie_cmd_show(env(), new)
    assert said.startswith("no memory yet for this folder") and "NOT-NELLIES" not in said, said
    assert not os.path.exists(os.path.join(M, "projects", os.path.realpath(new).lstrip("/").replace("/", "-"))), (
        "show registers nothing"
    )


def test_two_clones_share_a_project_and_other_folders_never_do():
    """Two clones of one origin -> the same project; fork, template, a-b and a/b -> different ones; temp and app-data
    folders -> none. A folder is its path: a move or a rename starts a new project (ponytail: path keying). hook.sh's
    lookup agrees on every one."""
    out = drive(
        GIT_DRIVE
        + r"""
j = lambda *p: os.path.join(W, *p)
os.makedirs(j("code"))
rows = []
def case(name, want, x, y):
    ok = {"SAME": x == y and x is not None, "DIFF": x != y, "NONE": x is None and y is None}[want]
    rows.append([name, want, x, y]) if not ok else None

r = grepo(j("code", "mv1"), "https://github.com/acme/mv1.git"); p = proj(r)
os.makedirs(j("elsewhere")); os.rename(r, j("elsewhere", "mv1"))
case("move a git repo: a new project", "DIFF", p, proj(j("elsewhere", "mv1")))
os.makedirs(j("work")); grepo(j("work", "api"), "git@github.com:acme/api.git")
case("nested repo vs its parent", "DIFF", proj(j("work")), proj(j("work", "api")))
r = grepo(j("code", "c1"), "https://github.com/acme/twice.git"); p = proj(r)
git(j("code"), "clone", "-q", r, "c2"); git(j("code", "c2"), "remote", "set-url", "origin", "git@github.com:Acme/twice.git")
case("two clones, https and ssh origin", "SAME", p, proj(j("code", "c2")))
case("and the first clone still is", "SAME", p, proj(r))
r = grepo(j("code", "up"), "https://github.com/acme/up.git"); p = proj(r)
git(j("code"), "clone", "-q", r, "fork"); git(j("code", "fork"), "remote", "set-url", "origin", "https://github.com/me/up.git")
git(j("code", "fork"), "remote", "add", "upstream", "https://github.com/acme/up.git")
case("fork", "DIFF", p, proj(j("code", "fork")))
r = grepo(j("code", "tpl-a"), "https://github.com/acme/a.git"); p = proj(r)
git(j("code"), "clone", "-q", r, "tpl-b"); git(j("code", "tpl-b"), "remote", "set-url", "origin", "https://github.com/acme/b.git")
case("two repos from one template", "DIFF", p, proj(j("code", "tpl-b")))
r = grepo(j("code", "remote"), "https://gitlab.com/acme/remote.git"); p = proj(r)
git(r, "remote", "set-url", "origin", "https://github.com/acme/remote.git")
case("new remote, same folder", "SAME", p, proj(r))
r = grepo(j("code", "mono")); os.makedirs(j("code", "mono", "packages", "web"))
case("monorepo subfolder", "SAME", proj(r), proj(j("code", "mono", "packages", "web")))
r = grepo(j("code", "wt")); git(r, "worktree", "add", "-q", j("outside-wt"), "-b", "out")
case("worktree outside the repo", "SAME", proj(r), proj(j("outside-wt")))
os.makedirs(j("code", "a-b")); os.makedirs(j("code", "a", "b"))
case("a-b and a/b", "DIFF", proj(j("code", "a-b")), proj(j("code", "a", "b")))
case("and each keeps its own", "SAME", proj(j("code", "a", "b")), proj(j("code", "a", "b")))
r = grepo(j("code", "real")); os.symlink(r, j("link"))
case("symlink", "SAME", proj(r), proj(j("link")))
t = tempfile.mkdtemp(dir="/tmp")
case("temp folder", "NONE", proj(t), None)
os.rmdir(t)
s = os.path.join(os.environ["HOME"], "Library", "Application Support", "Claude", "scratch-workspaces", "s1"); os.makedirs(s)
case("app scratch", "NONE", proj(s), None)
case("home is its own project", "DIFF", proj(os.environ["HOME"]), proj(j("code", "mono")))
u = grepo(j("fk", "u1"), "https://github.com/acme/lib.git"); pu = proj(u); git(j("fk"), "clone", "-q", u, "u2")
git(j("fk", "u2"), "remote", "set-url", "origin", "https://github.com/acme/lib.git"); proj(j("fk", "u2"))
git(j("fk", "u2"), "remote", "set-url", "origin", "https://github.com/me/lib.git"); proj(j("fk", "u2"))
git(j("fk"), "clone", "-q", u, "u3"); git(j("fk", "u3"), "remote", "set-url", "origin", "git@github.com:acme/lib.git")
case("a clone repointed at a fork keeps its project: a third clone still finds it", "SAME", pu, proj(j("fk", "u3")))
def org(url):
    d = tempfile.mkdtemp(dir=W); os.makedirs(os.path.join(d, ".git")); open(os.path.join(d, ".git", "config"), "w").write('[remote "origin"]\n\turl = %s\n' % url)
    return nellie.projects.origin(d)
case("origin: ssh and https agree", "SAME", org("git@github.com:Acme/App.git"), org("https://user:tok@github.com/acme/app/"))
case("origin: ssh port 22 is no port", "SAME", org("ssh://git@github.com:22/acme/app"), org("https://github.com/acme/app.git"))
case("origin: two users' home repos on one box", "DIFF", org("alice@box:proj.git"), org("bob@box:proj.git"))
case("origin: two ports of one host", "DIFF", org("http://localhost:3000/me/app"), org("http://localhost:8080/me/app"))
case("origin: a local path is none", "SAME", org("/Users/x/app"), "")
# deleting a project's folder forgets it: the next session there starts a new one under the same name
r = grepo(j("code", "forget")); pd = nellie.projects.project_dir(nellie.projects.repo_root(r)); os.makedirs(pd); shutil.rmtree(pd)
case("a deleted project folder", "SAME", os.path.basename(pd), proj(r))
print(json.dumps({"bad": rows, "tsv": open(nellie.config.PATHS).read().count("\n")}))
"""
    )
    assert out["bad"] == [] and out["tsv"] > 15, out


def test_an_older_store_is_claimed_by_path_and_no_file_changes():
    """A store from an older version: no paths.tsv, and id.json files no code reads now. The first lookup of a folder
    claims the project folder named after its path, and writes its paths.tsv line. No file that was there changes,
    moves or goes, so nothing is taken for a hand delete; a second lookup changes nothing; a new folder whose name
    is free gets nothing when not created."""
    out = drive(r"""
import hashlib
P = os.path.join(nellie.config.M, "projects")
slug = lambda r: os.path.realpath(r).lstrip("/").replace("/", "-")
live, new = repo("live"), repo("brand-new")
pd = os.path.join(P, slug(live)); os.makedirs(os.path.join(pd, "topics"))
md = "# Memory: %s\n\n## Overview\n\n## Open work\n- [o1!] 2026-11-06 · You: ship it\n- [o2] 2026-11-06 · Agent: test it\n" % live
for name, text in (("memory.md", md), (".memory.last", md), ("id.json", '{"paths": {}, "root": "/elsewhere"}'),
                   ("forgotten.md", nellie.edits.FORGOTTEN_NEW + "- 2026-11-06 · a deleted line about deploys\n"),
                   ("topics/build.md", "# build\n\n## Decisions\n- [d4] 2026-11-06 · use make\n"),
                   ("index.md", "- build: build\n"), ("cards.tsv", "x\n")):
    open(os.path.join(pd, name), "w").write(text)
def hashes():
    return {os.path.relpath(os.path.join(d, f), nellie.config.M): hashlib.sha256(open(os.path.join(d, f), "rb").read()).hexdigest()
            for d, _, fs in os.walk(nellie.config.M) for f in fs if not f.startswith("lock")}
before = hashes()
got = nellie.projects.project_dir(nellie.projects.repo_root(live), False)
after = hashes()
again = nellie.projects.project_dir(nellie.projects.repo_root(live))
with nellie.schedule.lock():
    settled = nellie.edits.settle_all([nellie.config.M] + [os.path.join(P, d) for d in os.listdir(P)], "2026-11-12")
print(json.dumps({"changed": [f for f in before if after.get(f) != before[f]], "added": sorted(set(after) - set(before)),
                  "same_dir": got == again == pd, "second": hashes() == after, "settled": settled,
                  "new": nellie.projects.project_dir(nellie.projects.repo_root(new), False),
                  "tsv": open(nellie.config.PATHS).read(), "want": "%s\t%s\n" % (os.path.realpath(live), slug(live))}))
""")
    assert out["changed"] == [] and out["same_dir"] and out["second"] and out["settled"] == 0, out
    assert out["added"] == ["paths.tsv"] and out["tsv"] == out["want"] and out["new"] is None, out


def test_a_second_clone_gets_the_first_ones_memory_at_its_first_session_start():
    """Through the real hooks: a session ends in a repo; a second clone of its origin, never seen before, prints the
    same memory at its first `hook.sh start`, and its next session is filed in the same project."""
    home, repo = fresh_home("cl")
    e, pj = env(home=home), os.path.join(home, ".nellie", "projects")
    clone = os.path.join(T, "repo-clone")
    for r in (repo, clone):
        os.makedirs(os.path.join(r, ".git"), exist_ok=True)
        with open(os.path.join(r, ".git", "config"), "w") as f:
            f.write('[remote "origin"]\n\turl = git@github.com:acme/plugin.git\n')
    t = transcript("cl1.jsonl", "cl1", "build the plugin " * 40, repo=repo)
    run_hook(
        "end", {"session_id": "cl1", "transcript_path": t, "cwd": repo, "hook_event_name": "SessionEnd"}, e, cwd=repo
    )
    assert len(os.listdir(pj)) == 1 and "ship the plugin" in run_hook("start", {"cwd": repo}, e, cwd=repo)
    pd = os.path.join(pj, os.listdir(pj)[0])
    first = json.loads(run_hook("start", {"cwd": clone}, e, cwd=clone))
    assert "ship the plugin" in first["hookSpecificOutput"]["additionalContext"], first
    t2 = transcript("cl2.jsonl", "cl2", "more work on the plugin " * 40, repo=clone)
    run_hook(
        "end", {"session_id": "cl2", "transcript_path": t2, "cwd": clone, "hook_event_name": "SessionEnd"}, e, cwd=clone
    )
    assert os.listdir(pj) == [os.path.basename(pd)] and len(os.listdir(os.path.join(pd, "sessions"))) == 2, os.listdir(
        pj
    )
    said = subprocess.run(
        ["/usr/bin/python3", "-I", os.path.join(PLUGIN, "nellie"), "projects"], capture_output=True, text=True, env=e
    ).stdout
    assert said.startswith("live") and os.path.realpath(clone) in said and os.path.realpath(repo) in said, said


def test_filesystem_root_has_one_stable_key_without_reusing_legacy_folders():
    out = drive(r"""
        import subprocess
        paths = nellie.config.PATHS
        old = [("/", ""), ("/", "-2"), ("/", "-3"), ("/filesystem-root", "filesystem-root")]
        nellie.disk.atomic_write(paths, "".join(f"{p}\t{k}\n" for p, k in old))
        keys = [os.path.basename(nellie.projects.project_dir("/")) for _ in range(3)]
        assert keys == ["filesystem-root-2"] * 3
        assert sorted(nellie.projects.rows()) == sorted(old + [("/", keys[0])])
        sh = subprocess.run(["/bin/sh", os.path.join(sys.argv[1], "hook.sh"), "--key"], cwd="/",
                            capture_output=True, text=True, check=True)
        print(json.dumps(sh.stdout.splitlines()))
    """)
    assert out == ["/", "filesystem-root-2"], out
