"""Recall at the point of action, through hook.sh as Claude Code runs it: before an edit, and on a prompt."""

import json
import os
import subprocess
import time

from harness import PLUGIN, env, fresh_home, nellie, run_hook

TOPIC = """# hooks

## Decisions
- [d1] 2026-11-10 · Keep nellie/hook.sh POSIX sh: dash runs it on Linux.
- [d2] 2026-11-10 · plan.md lists the build order.

## Gotchas
- [g3] 2026-11-11 · analyzeMeetingInternal retries twice; set max_attempts in convex/crons.ts, not in the action.
- [g4] 2026-11-11 · The pipelines browser record is slow on big repos.
"""


def store(n):
    """A repo with a git index and a store whose project has one topic page; the digest and recall files rendered."""
    home, repo = fresh_home(n)
    os.rmdir(os.path.join(repo, ".git"))
    for f in ("nellie/hook.sh", "a/plan.md", "b/plan.md", "convex/crons.ts"):
        os.makedirs(os.path.join(repo, os.path.dirname(f)), exist_ok=True)
        open(os.path.join(repo, f), "w").close()
    subprocess.run(["/usr/bin/git", "init", "-q", repo], check=True)
    subprocess.run(["/usr/bin/git", "-C", repo, "add", "-A"], check=True)
    repo = os.path.realpath(repo)
    pdir = os.path.join(home, ".nellie", "projects", "p")
    os.makedirs(os.path.join(pdir, "topics"))
    with open(os.path.join(home, ".nellie", "paths.tsv"), "w") as f:
        f.write(f"{repo}\tp\n")
    with open(os.path.join(pdir, "memory.md"), "w") as f:
        f.write(f"# Memory: {repo}\n\n## Overview\n- [v9] 2026-11-10 · What: a tool; see nellie/hook.sh\n")
    with open(os.path.join(pdir, "topics", "hooks.md"), "w") as f:
        f.write(TOPIC)
    with open(os.path.join(pdir, "topics", "trash.md"), "w") as f:  # removed lines (step 1): never recalled
        f.write("# trash\n\n## Decisions\n- [d8] 2026-11-12 · TRASHED nellie/hook.sh analyzeMeetingInternal\n")
    e = env(home=home)
    nellie("show --render", e=e, cwd=repo)
    return e, repo


def context(out):
    return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out.strip() else ""


def test_before_an_edit_the_facts_naming_that_file_once_a_session():
    e, repo = store(201)
    edit = lambda f, sid="s1": context(
        run_hook(
            "edit",
            {"session_id": sid, "hook_event_name": "PreToolUse", "tool_name": "Edit", "tool_input": {"file_path": f}},
            e,
            cwd=repo,
            wait=False,
        )
    )
    first = edit(os.path.join(repo, "nellie", "hook.sh"))
    assert "[d1 2026-11-10] Keep nellie/hook.sh POSIX" in first and "Check them before you edit" in first, first
    assert "v9" not in first and "What:" not in first, "never an overview line"
    assert len(first.encode()) <= 600
    assert edit(os.path.join(repo, "nellie", "hook.sh")) == "", "once per file per session"
    assert "[d1 " in edit(os.path.join(repo, "nellie", "hook.sh"), "s2"), "a new session sees it again"
    assert edit(os.path.join(repo, "a", "plan.md")) == "", "plan.md is in two folders and a clash name"
    assert edit("/elsewhere/nellie/hook.sh") == "", "a file outside the repo"
    assert "TRASHED" not in first
    sub, wt = os.path.join(repo, "nellie"), os.path.join(repo, ".worktrees", "w")
    os.makedirs(os.path.join(wt, "nellie"))
    open(os.path.join(wt, ".git"), "w").write("gitdir: /nowhere\n")
    e["CLAUDE_PROJECT_DIR"] = repo  # the agent cd'd into a subfolder: still the session's project
    got = context(
        run_hook(
            "edit",
            {
                "session_id": "s3",
                "tool_name": "Write",
                "tool_input": {"file_path": os.path.join(wt, "nellie", "hook.sh")},
            },
            e,
            cwd=sub,
            wait=False,
        )
    )
    assert "[d1 " in got, "a worktree's copy of the file, from a subfolder"


def test_on_a_prompt_facts_sharing_its_rare_identifiers_once_a_session():
    e, repo = store(202)
    ask = lambda p, sid="s1": context(
        run_hook(
            "prompt", {"session_id": sid, "hook_event_name": "UserPromptSubmit", "prompt": p}, e, cwd=repo, wait=False
        )
    )
    assert ask("why does analyzeMeetingInternal run three times?", "s0") == "", "one plain name alone: not enough"
    got = ask("why does analyzeMeetingInternal ignore max_attempts?")
    assert "[g3 2026-11-11]" in got and "Check them before you act" in got and len(got.encode()) <= 600, got
    assert ask("why does analyzeMeetingInternal ignore max_attempts?") == "", "once per fact per session"
    assert "[g3 " in ask("look at convex/crons.ts", "s4"), "a path is enough alone"
    assert ask("the pipelines browser record is slow", "s2") == "", "plain words never match"
    assert ask("hello", "s3") == ""
    assert "TRASHED" not in got
    old = os.path.join(e["HOME"], ".nellie", "recall", "s1")
    os.utime(old, (time.time() - 8 * 86400,) * 2)
    nellie("show --render", e=e, cwd=repo)
    assert not os.path.exists(old), "an old session's recall state goes with the next render"


def test_hooks_json_wires_recall_for_edits_and_prompts():
    hooks = json.load(open(os.path.join(PLUGIN, "hooks", "hooks.json")))["hooks"]
    pre = [g for g in hooks["PreToolUse"] if 'hook.sh" edit' in g["hooks"][0]["command"]]
    assert [g["matcher"] for g in pre] == ["Edit|Write|MultiEdit"], pre
    assert 'hook.sh" prompt' in hooks["UserPromptSubmit"][0]["hooks"][0]["command"]
    codex = json.load(open(os.path.join(PLUGIN, "hooks", "codex.json")))["hooks"]
    assert 'hook.sh" prompt' in codex["UserPromptSubmit"][0]["hooks"][0]["command"]


def test_handwritten_secrets_stay_out_of_recall_and_gate_files_and_hook_output():
    e, repo = store("redaction")
    pdir = os.path.join(e["HOME"], ".nellie", "projects", "p")
    private = "<private>HIDDEN-999 hidden/config.py</private> AKIAIOSFODNN7EXAMPLE"
    with open(os.path.join(pdir, "memory.md"), "a") as f:
        f.write(f"\n## Open work\n- [o10!] 2026-12-01 · Agent: Check ISSUE-900 in src/work.py {private}\n")
    with open(os.path.join(pdir, "rules.md"), "w") as f:
        f.write(f"## Rules\n- [r42!] 2026-12-01 · Please confirm `ask: git push` {private}\n")
    nellie("show --render", e=e, cwd=repo)
    for name in ("recall.json", "recall.tsv", "inject.json", "gates.tsv"):
        content = open(os.path.join(pdir, name)).read().lower()
        assert "hidden" not in content and "akiaios" not in content, name
    for mode, payload in (
        ("prompt", {"prompt": "Check ISSUE-900"}),
        ("edit", {"tool_input": {"file_path": os.path.join(repo, "src/work.py")}}),
        ("bash", {"tool_input": {"command": "git push"}}),
    ):
        got = run_hook(mode, dict(session_id=mode, **payload), e, cwd=repo, wait=False)
        assert "[private]" in got and "[REDACTED]" in got and "HIDDEN" not in got and "AKIAIOS" not in got, got


def test_an_excluded_root_blocks_warm_caches_across_known_clones():
    e, repo = store("excluded-cache")
    home = e["HOME"]
    clone = os.path.join(home, "clone")
    os.makedirs(os.path.join(clone, ".git"))
    with open(os.path.join(home, ".nellie", "paths.tsv"), "a") as f:
        f.write(f"{clone}\tp\n")
    with open(os.path.join(home, ".nellie", "options.json"), "w") as f:
        json.dump({"exclude_paths": [repo]}, f)
    e["CLAUDE_PLUGIN_OPTION_EXCLUDE_PATHS"] = "/an-unrelated-folder"
    for cwd in (repo, clone):
        for mode, payload in (
            ("start", {"hook_event_name": "SessionStart"}),
            ("prompt", {"prompt": "Check convex/crons.ts"}),
            ("edit", {"tool_input": {"file_path": os.path.join(cwd, "convex/crons.ts")}}),
        ):
            got = run_hook(mode, dict(session_id=mode, cwd=cwd, **payload), e, cwd=cwd, wait=False)
            assert not got, (mode, cwd, got)
        assert "analyzeMeetingInternal" not in nellie("show", e=e, cwd=cwd)
    assert not os.path.exists(os.path.join(home, ".nellie", "recall", "edit"))
