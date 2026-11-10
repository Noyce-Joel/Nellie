"""Gate rules through hook.sh as Claude Code runs it: a rule you write with `ask: <command>` or `deny: <command>`
asks or denies before a matching Bash call, and wins over the read approval for ~/.nellie."""

import json
import os

from harness import PLUGIN, env, fresh_home, nellie, run_hook

RULES = """# Rules: how your agent must work

## Rules
- Never push without asking me first `ask: git push`
- No recursive force deletes `deny: rm -rf`
- Count lines by hand `ask: grep -c`
- [r9] 2026-11-16 · Model wrote this `deny: ls` · corrected

## Candidates
- [k8] 2026-11-16 · A held one `deny: cat` · corrected
"""


def decide(cmd, e, cwd):
    out = run_hook(
        "bash",
        {"session_id": "s1", "hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": cmd}},
        e,
        cwd=cwd,
        wait=False,
    )
    h = json.loads(out)["hookSpecificOutput"] if out.strip() else {}
    return h.get("permissionDecision"), h.get("permissionDecisionReason", "")


def test_a_rule_with_a_pattern_asks_or_denies_and_wins_over_the_read_approval():
    home, repo = fresh_home(301)
    mem = os.path.join(home, ".nellie")
    os.makedirs(mem)
    e = env(home=home)
    assert decide("git push origin x", e, repo) == (None, ""), "no rules.md: no gate"
    assert decide("ls ~/.nellie/projects", e, repo)[0] == "allow", "the read approval, with no gate file"
    with open(os.path.join(mem, ".rules.last"), "w") as f:  # r9 and k8 as Nellie wrote them: not the user's
        f.write("\n".join(x for x in RULES.split("\n") if not x.startswith("- ") or "[" in x[:4]))
    with open(os.path.join(mem, "rules.md"), "w") as f:  # saved after: the typed lines are yours
        f.write(RULES)
    os.utime(os.path.join(mem, ".rules.last"), (1, 1))
    nellie("show --render", e=e, cwd=repo)
    assert os.path.exists(os.path.join(mem, "gates.tsv")), os.listdir(mem)
    dec, why = decide("cd app && git push origin main", e, repo)
    assert dec == "ask" and "Never push without asking me first" in why and why.startswith("Nellie rule r"), why
    assert decide("rm -rf /tmp/x", e, repo)[0] == "deny"
    assert decide("git rm -rf x; rm -rf y", e, repo)[0] == "deny"
    for cmd in ("git status", "git pushd", 'git commit -m "then git push"', "rm -r x", "ls", "cat x"):
        assert decide(cmd, e, repo) == (None, ""), cmd
    assert decide("grep -n x ~/.nellie/ledger.tsv", e, repo)[0] == "allow", "a read of memory still approved"
    assert decide("grep -c x ~/.nellie/ledger.tsv", e, repo)[0] == "ask", "a gate wins over the read approval"


def test_hooks_json_runs_the_bash_hook_on_every_command():
    hooks = json.load(open(os.path.join(PLUGIN, "hooks", "hooks.json")))["hooks"]["PreToolUse"]
    bash = [h for g in hooks if g["matcher"] == "Bash" for h in g["hooks"]]
    assert len(bash) == 1 and 'hook.sh" bash' in bash[0]["command"] and "if" not in bash[0], bash


def test_the_rule_skill_ships_to_both_tools_and_its_file_is_adopted():
    """skills/nellie-rule: one folder for Claude Code (found by its place) and Codex (named in its manifest), run only
    when the user calls it. A rules.md created exactly as the skill says is adopted, shown and gated."""
    skill = os.path.join(PLUGIN, "skills", "nellie-rule")
    md = open(os.path.join(skill, "SKILL.md")).read()
    assert md.startswith("---\nname: nellie-rule\n") and "\ndisable-model-invocation: true\n" in md.split("---")[1]
    assert json.load(open(os.path.join(PLUGIN, ".codex-plugin", "plugin.json")))["skills"] == "./skills/"
    assert "allow_implicit_invocation: false" in open(os.path.join(skill, "agents", "openai.yaml")).read()
    new = md.split("create it as:\n\n   ```\n")[1].split("```")[0].replace("\n   ", "\n").lstrip()
    assert new.startswith("# Rules:") and "- <the rule>" in new, new
    home, repo = fresh_home(302)
    mem = os.path.join(home, ".nellie")
    os.makedirs(mem)
    with open(os.path.join(mem, "rules.md"), "w") as f:
        f.write(new.replace("<the rule>", "Never push without asking me first. `ask: git push`"))
    e = env(home=home)
    nellie("show --render", e=e, cwd=repo)
    shown = "".join(open(os.path.join(d, f)).read() for d, _, fs in os.walk(mem) for f in fs if f.startswith("inject"))
    assert "Never push without asking me first" in shown, os.listdir(mem)
    assert "- [r1!] " in open(os.path.join(mem, "rules.md")).read(), "adopted: an id and a pin"
    assert decide("git push origin x", e, repo)[0] == "ask"
