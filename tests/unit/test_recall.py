"""Point-of-action recall: which identifiers count, which file names a fact may be matched by, what build writes."""

import json
import os
import shutil
import subprocess
import tempfile
from unittest.mock import patch

from nellie import recall


def git_repo(files):
    d = tempfile.mkdtemp()
    for f in files:
        os.makedirs(os.path.join(d, os.path.dirname(f)), exist_ok=True)
        open(os.path.join(d, f), "w").close()
    subprocess.run(["/usr/bin/git", "init", "-q", d], check=True)
    subprocess.run(["/usr/bin/git", "-C", d, "add", "-A"], check=True)
    return d


def test_idents_are_identifiers_never_plain_words():
    got = recall.idents(
        "Fix #1838 and WORK-304 in webapp/lib/x.ts: sourceCampaign, sync_gmail_once, Next.js; "
        "see https://github.com/a/b/pull/1842. The pipelines browser record, e.g. v1.2.3 or 2,000 rows."
    )
    for t in ("#1838", "#1842", "work-304", "webapp/lib/x.ts", "x.ts", "sourcecampaign", "sync_gmail_once"):
        assert t in got, (t, got)
    assert recall.idents("GitHub and LinkedIn in ~/Documents/app or /etc/hosts") == set(), "brands; home paths"
    for t in ("pipelines", "browser", "record", "e.g", "v1.2.3", "2,000", "fix"):
        assert t not in got, (t, got)


def test_tracked_reads_the_git_index_of_a_repo_or_a_folder_of_repos():
    r = git_repo(["src/a.py", "docs/b.md"])
    assert sorted(recall.tracked(r)) == ["docs/b.md", "src/a.py"]
    top = tempfile.mkdtemp()
    os.rename(r, os.path.join(top, "app"))
    assert sorted(recall.tracked(top)) == ["app/docs/b.md", "app/src/a.py"]
    shutil.copytree(os.path.join(top, "app"), os.path.join(top, "app-clone"))
    assert sorted(recall.tracked(top)) == ["docs/b.md", "src/a.py"], "two clones of a repo: one file each"
    assert recall.tracked(tempfile.mkdtemp()) is None


def test_keys_match_a_path_or_a_name_only_one_file_has():
    files = [
        "web/lib/x.ts",
        "web/a/plan.md",
        "web/b/plan.md",
        "web/a/util.ts",
        "web/b/util.ts",
        "web/partner-chat.tsx",
        "docs/MEMORY.md",
    ]
    k = lambda text, *others: next(recall.keys([text, *others], files))
    assert k("lib/x.ts is generated") == {"lib/x.ts"}
    assert k("x.ts is generated") == {"web/lib/x.ts"}, "a name one tracked file has: that file's path"
    assert k("follow plan.md") == set() and k("follow a/plan.md") == {"a/plan.md"}, "CLASH: by name never"
    assert k("memory.md holds the overview") == set(), "MEMORY.md vs memory.md"
    assert k("util.ts is shared") == set(), "a name in two folders"
    assert k("x.ts again", "old/x.ts") == set(), "two paths in the store share the name"
    assert k("the partner-chat container") == {"web/partner-chat.tsx"}, "a stem one file has"
    assert next(recall.keys(["x.ts is generated"], None)) == set(), "no index: no name matches"
    assert k("list it in the repo's .claude/launch.json") == {".claude/launch.json"}, "a dot folder keeps its dot"
    assert k("set it in ~/.codex/config.toml or /etc/a.conf") == set(), "a home or absolute path is not the repo's"


def test_file_keys_resolve_all_mentions_in_one_pass():
    files = [
        "lib/x.ts",
        "other/lib/x.ts",
        "other/LIB/X.ts",
        "pkg/Long_Name.test.ts",
        "a/same-name.py",
        "b/same-name.js",
    ]
    texts = [
        "lib/x.ts ../lib/x.ts",  # exact path plus a suffix
        "./other/lib/x.ts LIB/X.ts unknown/file.py",
        "Long_Name.test.ts",
        "try long_name",
        "same-name or x.ts",
    ]
    assert list(recall.keys(texts, iter(files))) == [
        set(),
        {"other/lib/x.ts", "LIB/X.ts", "unknown/file.py"},
        {"pkg/Long_Name.test.ts"},
        {"pkg/Long_Name.test.ts"},
        set(),
    ]
    assert list(recall.keys(texts, None)) == [
        {"lib/x.ts"},
        {"other/lib/x.ts", "LIB/X.ts", "unknown/file.py"},
        set(),
        set(),
        set(),
    ]


def test_build_writes_both_indexes_and_never_an_overview_line():
    pdir, r = tempfile.mkdtemp(), git_repo(["src/hook.sh"])
    facts = [
        {"id": "v1", "type": "overview", "date": "2026-11-10", "text": "What: a tool in src/hook.sh"},
        {"id": "g2", "type": "gotcha", "date": "2026-11-11", "text": "src/hook.sh must stay POSIX: " + "x " * 200},
        {"id": "o3", "type": "open", "date": "2026-11-12", "text": "Agent: fix sync_gmail_once"},
    ]
    with patch.object(recall.config, "M", pdir):
        recall.build(pdir, r, facts)
    rows = [x.split("\t") for x in open(os.path.join(pdir, "recall.tsv")).read().splitlines()]
    assert [x[:2] for x in rows] == [["src/hook.sh", "g2"]], rows
    assert len(json.loads('"' + rows[0][2] + '"').encode()) <= recall.ITEM_BYTES
    idx = json.load(open(os.path.join(pdir, "recall.json")))
    assert [f[0] for f in idx["facts"]] == ["g2", "o3"] and idx["terms"]["sync_gmail_once"] == [1], idx


def test_gate_matches_a_command_by_its_words_never_text_inside_one():
    hit = lambda cmd: recall.matches(cmd, ["git", "push"])
    for cmd in (
        "git push",
        "git push origin x",
        "cd a && git push",
        "cd a; git  push -f",
        "make || git push",
        "x | git push",
        "(git push)",
        "echo $(git push)",
        "FOO=1 git push",
        "sudo git push",
        "/usr/bin/git push",
        "cd a\ngit push",
        "ls # note\ngit push",
        "echo a#b; git push",
        "git push 'unclosed",
        "wrapper proxy git push",
        "echo git push",
    ):
        assert hit(cmd), cmd
    for cmd in (
        "git pushd",
        "git status",
        'git commit -m "then git push"',
        "git commit -m 'a; git push'",
        "cat <<EOF\ngit push\nEOF",
        "ls # git push",
        "gitk push",
        "grep 'git push' x",
        "git -C a push",
    ):  # the last: a known miss
        assert not hit(cmd), cmd
    assert recall.matches("for d in a; do rm -rf $d; done", ["rm", "-rf"]) and recall.matches(
        "ls | xargs rm -rf", ["rm", "-rf"]
    )
    assert recall.matches("rm -rf /tmp/x", ["rm", "-rf"]) and not recall.matches("rm -r -f x", ["rm", "-rf"])


def test_gates_come_only_from_rules_the_user_wrote():
    pdir = tempfile.mkdtemp()
    rules = {
        "facts": [
            {
                "id": "r1",
                "type": "rule",
                "date": "2026-11-17",
                "pin": True,
                "text": "Never push without asking `ask: git push`",
            },
            {
                "id": "r2",
                "type": "rule",
                "date": "2026-11-17",
                "pin": True,
                "text": 'No `deny: rm -rf` ever · "q" [ab12cd34]',
            },
            {"id": "r3", "type": "rule", "date": "2026-11-17", "text": "Model wrote `deny: ls`"},
            {"id": "k4", "type": "candidate", "date": "2026-11-17", "pin": True, "text": "Held `deny: cat`"},
            {"id": "r5", "type": "rule", "date": "2026-11-17", "pin": True, "text": "Never push to main"},
        ]
    }
    path = os.path.join(pdir, "gates.tsv")
    recall.gates(path, [("rules.md", rules)])
    rows = [x.split("\t") for x in open(path).read().splitlines()]
    assert [r[:2] for r in rows] == [["ask", "git push"], ["deny", "rm -rf"]], rows
    assert json.loads('"' + rows[0][2] + '"') == "Nellie rule r1: Never push without asking `ask: git push`", rows
    recall.gates(path, [("rules.md", {"facts": rules["facts"][2:]})])
    assert not os.path.exists(path), "no gate: no file, so the hook starts no Python"
