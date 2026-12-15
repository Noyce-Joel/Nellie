"""rules.md: a rule's proof, the gates a session's rule passes, ids, and the user's own lines."""

import os
import tempfile

from support import captured_entry, q, rec, rules_md, texts, write

from nellie import disk, distill, memory, rules


def test_a_rule_line_is_its_rule_plus_proof():
    t = (
        'Never commit eval files. · "I don\'t want to commit the evals" [05ed0244] · "remove the evals" [a6862f90] · '
        "sessions 05ed0244,4c3b9430,a6862f90 · held: acts"
    )
    rule, quotes, sids, tags = memory.rule_proof(t)
    assert rule == "Never commit eval files." and quotes[1] == ("remove the evals", "a6862f90"), quotes
    assert sids == ["05ed0244", "4c3b9430", "a6862f90"] and tags == ["held: acts"], (sids, tags)
    assert memory.proof_text(rule, quotes, sids, tags) == t and memory.rule_of("Keep it short.") == "Keep it short."


def rstore(d, glob_rules=(), glob_cands=(), **projects):
    """A store at d with a global rules.md and projects' rules.md, each written as Nellie would (so nothing is locked)."""
    for path, (lines, cands) in [(os.path.join(d, disk.RULES_MD), (glob_rules, glob_cands))] + [
        (os.path.join(d, "projects", k, disk.RULES_MD), v) for k, v in projects.items()
    ]:
        write(path, rules_md(lines, cands))
        write(disk.last_written_path(path), rules_md(lines, cands))
    return d


def rules_in(d, key=None):
    """{rule: (section, sessions, tags)} of one rules.md."""
    m = memory.parse(
        disk.read(os.path.join(d, "projects", key, disk.RULES_MD) if key else os.path.join(d, disk.RULES_MD))
    )
    return {
        memory.rule_of(f["text"]): (f["type"], len(memory.rule_proof(f["text"])[2]), memory.rule_proof(f["text"])[3])
        for f in m["facts"]
    }


def at(d, key):
    return key, os.path.join(d, "projects", key, disk.RULES_MD)


LINES = {
    "aaaa1111": (
        "app",
        [
            "no, never push to main without asking me first",
            "please explain it in plain English",
            "stop using npm here, it is pnpm",
            "ok commit and push this now please",
        ],
    ),
    "bbbb2222": (
        "app",
        [
            "explain that in really plain English please",
            "commit and push this now please, thanks",
            "write a detailed handover and start a new session",
        ],
    ),
    "cccc3333": ("web", ["can you explain in plain English what broke", "please run the tests before saying done"]),
}


def test_repetition_alone_promotes_only_communication_rules():
    """ "2 or more sessions" makes a rule only of how to write or explain to the user. A workflow
    or codebase rule needs the user's standing word, a session's told or corrected, or the user's own edit; until
    then it waits in Candidates, however often it recurs ("do implementation work in a worktree", 6 sessions)."""
    d = rstore(
        tempfile.mkdtemp(),
        app=(
            [],
            [
                '- [k1] 2026-11-10 · Do implementation work in a new git worktree. · "start the '
                'implementation in a new work tree" [aaaa1111]',
                '- [k2] 2026-11-10 · Never commit eval files. · "keep the evals out" [aaaa1111]',
                '- [k3] 2026-11-10 · Explain in plain English. · "explain it in plain English" '
                "[aaaa1111] · communication",
            ],
        ),
    )
    lines = {
        "dddd4444": ("web", ["you should be doing this in the work tree"]),
        "eeee5555": ("app", ["keep the evals out of the commit", "can you explain that in plain English"]),
        "ffff6666": ("app", ["never commit the evals, keep the evals out of every PR"]),
    }
    assert rules.commit(
        d,
        [
            {"op": "touch", "id": "k1", "quotes": [q("dddd4444", "doing this in the work tree")]},
            {"op": "touch", "id": "k2", "quotes": [q("eeee5555", "keep the evals out")]},
            {"op": "touch", "id": "k3", "quotes": [q("eeee5555", "explain that in plain English")]},
        ],
        lines,
        "2026-11-11",
        at(d, "app"),
    ) == (3, 0)
    g, app = rules_in(d), rules_in(d, "app")
    assert g["Explain in plain English."][:2] == ("rule", 2), (
        "communication, 2 sessions: a rule, for every project",
        g,
    )
    assert g["Do implementation work in a new git worktree."][:2] == ("candidate", 2), (
        "2 sessions, 2 projects, workflow: held",
        g,
    )
    assert app == {"Never commit eval files.": ("candidate", 2, [])}, ("2 sessions, codebase: still a candidate", app)
    assert "[r3]" in disk.read(os.path.join(d, disk.RULES_MD)), "a promotion keeps the number: k3 -> r3"
    rules.commit(
        d,
        [{"op": "touch", "id": "k2", "quotes": [q("ffff6666", "never commit the evals")]}],
        lines,
        "2026-11-12",
        at(d, "app"),
    )
    assert rules_in(d, "app") == {"Never commit eval files.": ("candidate", 3, [])}, (
        "a touch never promotes it: only your own edit does"
    )


def test_rule_ids_are_unique_across_every_rules_file():
    """Ids are unique across every rules file: two files must never both hold an r1."""
    d = rstore(
        tempfile.mkdtemp(),
        ['- [r1] 2026-11-01 · Explain in plain English. · "explain it in plain English" [aaaa1111] · told'],
        web=(['- [r2] 2026-11-01 · Run the tests first. · "run the tests before saying done" [cccc3333] · told'], []),
    )
    here = ("app", os.path.join(d, "projects", "app", disk.RULES_MD))
    rules.commit(
        d,
        [
            {
                "op": "add",
                "type": "rule",
                "text": "Use pnpm, not npm.",
                "basis": "corrected",
                "quotes": [q("aaaa1111", "stop using npm here")],
            }
        ],
        {"aaaa1111": LINES["aaaa1111"]},
        "2026-11-11",
        here,
    )
    assert "- [r3] " in disk.read(here[1]), ("above every id in the store, not only this project's", disk.read(here[1]))
    rules.commit(
        d,
        [{"op": "touch", "id": "r2", "quotes": [q("cccc3333", "run the tests before saying done")]}],
        LINES,
        "2026-11-12",
        at(d, "web"),
    )
    assert rules_in(d)["Explain in plain English."][1] == 1 and rules_in(d, "web")["Run the tests first."][1] == 1


def test_a_rule_bound_to_this_task_is_held_until_a_second_session_says_it():
    """A one-off with a marker ("always ... for this plot") reads as standing to the model. Said in one session and
    tied to "this <thing>", it waits as a candidate; "this repo" is a place, not a task, and is not held."""
    d = rstore(tempfile.mkdtemp())
    lines = {
        "aaaa1111": (
            "ds",
            [
                "always winsorise at the 99th percentile for this plot please",
                "no typescript in this repo please, never",
                "never commit notebook outputs, that's every repo, not just this one",
            ],
        ),
        "bbbb2222": ("ds", ["again: always winsorise at the 99th percentile for this plot"]),
    }
    ops = [
        {
            "op": "add",
            "text": "Winsorise order-rate plots at the 99th percentile.",
            "kind": "codebase",
            "basis": "told",
            "quotes": [q("aaaa1111", "always winsorise at the 99th percentile for this plot")],
        },
        {
            "op": "add",
            "text": "Do not use TypeScript here.",
            "kind": "codebase",
            "basis": "told",
            "quotes": [q("aaaa1111", "no typescript in this repo please")],
        },
        {
            "op": "add",
            "text": "Never commit notebook outputs.",
            "kind": "codebase",
            "basis": "told",
            "quotes": [q("aaaa1111", "never commit notebook outputs, that's every repo, not just this one")],
        },
    ]
    rules.commit(d, ops, lines, "2026-11-11", at(d, "ds"))
    got = rules_in(d, "ds")
    assert got["Winsorise order-rate plots at the 99th percentile."] == ("candidate", 1, ["told", "held: this task"]), (
        got
    )
    assert got["Do not use TypeScript here."][0] == "rule" and got["Never commit notebook outputs."][0] == "rule", got
    kid = next(
        f["id"]
        for f in memory.parse(disk.read(os.path.join(d, "projects", "ds", disk.RULES_MD)))["facts"]
        if "Winsorise" in f["text"]
    )
    rules.commit(
        d,
        [{"op": "touch", "id": kid, "quotes": [q("bbbb2222", "always winsorise at the 99th percentile")]}],
        lines,
        "2026-11-12",
        at(d, "ds"),
    )
    assert rules_in(d, "ds")["Winsorise order-rate plots at the 99th percentile."] == ("rule", 2, ["told"]), (
        "a second session says it again: no longer one task"
    )


def test_pinned_and_hand_edited_rules_are_never_touched():
    numbered = [f'- [r{i}] 2026-11-{i:02d} · Rule number {i}. · "quote {i} here" [aaaa1111]' for i in range(1, 13)]
    d = rstore(
        tempfile.mkdtemp(),
        numbered
        + [
            "- [r13!] 2026-11-01 · Pinned rule. · from my notes",
            "- [r14] 2026-11-01 · Mine now. · from my notes",
            "- [r15] 2026-11-01 · Rule with no quote. · from my notes",
        ],
    )
    gp = os.path.join(d, disk.RULES_MD)
    write(gp, disk.read(gp).replace("Mine now.", "Edited by hand."))
    ops = [
        *[{"op": "delete", "id": i, "quotes": [q("revoke", f"Please remove rule {i}")]} for i in ("r13", "r14", "r3")],
        {
            "op": "add",
            "text": "Explain in plain English.",
            "kind": "communication",
            "quotes": [q("aaaa1111", "explain it in plain English"), q("bbbb2222", "in really plain English")],
        },
    ]
    lines = dict(LINES, revoke=("app", ["Please remove rule r13", "Please remove rule r14", "Please remove rule r3"]))
    assert rules.commit(d, ops, lines, "2026-11-11", at(d, "app")) == (2, 2), "the two locked deletes are refused"
    g = rules_in(d)
    assert g["Pinned rule."][0] == "rule" and g["Edited by hand."][0] == "rule" and "Rule number 3." not in g, g
    assert all(v[0] == "rule" for v in g.values()) and len(g) == 15, ("nothing is demoted", g)
    assert "- [r13!]" in disk.read(gp)
    assert "- [r14!] 2026-11-11 · Edited by hand." in disk.read(gp), "its lock survives the write: the edit is pinned"
    old = rstore(tempfile.mkdtemp(), [], ['- [k1] 2026-10-01 · Stale candidate. · "a b c" [aaaa1111]'])
    rules.commit(old, [], {}, "2026-11-11", at(old, "app"))
    assert rules_in(old) == {"Stale candidate.": ("candidate", 1, [])}, "a candidate never expires"


def test_a_session_adds_told_and_corrected_rules_to_its_project():
    d = tempfile.mkdtemp()
    e = captured_entry(
        d,
        [
            rec("user", "no! never push to main without asking me first. " + "also fix the build. " * 30),
            rec("user", "stop using npm here, it is pnpm"),
            rec("user", "can you make the summary shorter"),
        ],
        "abcd1234-0000",
    )
    mp, store = os.path.join(d, "p", "memory.md"), os.path.join(d, "store")
    prep = distill.prepare(e, mp, "/repo", store=store)
    assert prep["rules_text"].startswith("<rules>") and prep["rules"] == store
    out = {
        "ops": [
            {
                "op": "add",
                "type": "rule",
                "text": "Ask before pushing to main.",
                "basis": "told",
                "kind": "codebase",
                "quote": "never push to main without asking me first",
            },
            {
                "op": "add",
                "type": "rule",
                "text": "Use pnpm, not npm.",
                "basis": "corrected",
                "kind": "codebase",
                "quote": "stop using npm here",
            },
            {
                "op": "add",
                "type": "rule",
                "text": "Make each summary shorter.",
                "basis": "told",
                "kind": "communication",
                "quote": "make the summary shorter",
            },
            {"op": "add", "type": "rule", "text": "Push when done.", "basis": "corrected", "quote": "fix the build"},
            {"op": "add", "type": "rule", "text": "No quote."},
            {"op": "add", "type": "open", "text": "ship it"},
        ],
        "session_line": "s",
        "segment": "Did: x",
    }
    assert distill.commit(e, mp, out, prep["snap_md"], prep["pending"], "/repo", prep["pages"], store=store) == (5, 1)
    here = memory.parse(disk.read(os.path.join(os.path.dirname(mp), disk.RULES_MD)))
    got = {memory.rule_of(f["text"]): f["type"] for f in here["facts"]}
    assert got == {
        "Ask before pushing to main.": "rule",
        "Use pnpm, not npm.": "rule",
        "Make each summary shorter.": "rule",
        "Push when done.": "candidate",
    }, ("told or corrected: active here; one that acts is held", got)
    tails = {memory.rule_of(f["text"]): memory.rule_proof(f["text"])[3] for f in here["facts"]}
    assert tails["Ask before pushing to main."] == ["told"] and "told" not in tails["Make each summary shorter."], (
        "only the user's own marker makes it told, which is what lets a rule past the action guard",
        tails,
    )
    assert (
        not os.path.exists(os.path.join(store, disk.RULES_MD))
        or not memory.parse(disk.read(os.path.join(store, disk.RULES_MD)))["facts"]
    ), "a session never writes a global rule"
    assert (
        texts(mp) == ["ship it"]
        and "rule" in distill.SCHEMA["properties"]["ops"]["items"]["properties"]["type"]["enum"]
    )
    assert "preference" not in distill.SCHEMA["properties"]["ops"]["items"]["properties"]["type"]["enum"]


def test_user_words_are_the_users_own():
    """A rule's quote line is a plain U: entry: never a tagged one, nor a session's brief."""
    assert memory.user_words("U: plain words here\nU:   <bash-stdout>x y z\n  more\nA: no") == ["plain words here"]
    assert memory.user_words("U: Background (from the session that started this one): always X\nU: keep it short") == [
        "keep it short"
    ]  # an agent wrote the brief, so it is no quote of the user's
    item = distill.SCHEMA["properties"]["ops"]["items"]["properties"]
    assert "quote" in item and "rule" in item["type"]["enum"] and "correction" not in item["type"]["enum"]


def test_user_words_drop_an_agents_brief_and_pasted_text():
    """Neither is the user's own words: a rule's quote can't come from them."""
    conv = (
        "U: Task (from the session that started this one): Sam approved fixes 1 to 3\nU: keep it short please\n"
        'U: see this <pasted_content id="a1">You are a world class expert. You worked at three labs.</pasted_content> ok?\n'
        "U: Background (from the session that started this one): more\nU: <task-notification>x</task-notification>\n"
    )
    assert memory.user_words(conv) == ["keep it short please", "see this ok?"], memory.user_words(conv)


def test_a_model_delete_requires_a_user_quote_about_the_learned_rule():
    d = rstore(tempfile.mkdtemp(), ['- [r6] 2026-11-01 · Always use the formatter. · "use the formatter" [aaaa1111]'])
    here = at(d, "app")
    revoke = "Please drop the rule about the formatter"
    lines = {
        "thread": (
            "app",
            [
                revoke,
                "Always use the formatter.",
                "don't delete rule r6",
                "Remove rule r7 about the formatter",
                "write a meeting summary",
                "Delete rule r6?",
            ],
        )
    }
    remove = {"op": "delete", "id": "r6"}
    for quotes in (
        [],
        [q("thread", "Please drop")],
        [q("other", revoke)],
        [q("thread", "Always use the formatter.")],
        [q("thread", "delete rule r6")],
        [q("thread", "Delete rule r6")],
        [q("thread", "Remove rule r7 about the formatter")],
        [q("thread", "no more formatter")],
        [q("thread", "write a meeting summary")],
    ):
        assert rules.commit(d, [dict(remove, quotes=quotes)], lines, "2026-11-12", here) == (0, 1)
        assert "Always use the formatter." in rules_in(d)
    op = dict(remove, quotes=[q("thread", revoke)])
    assert rules.commit(d, [op], lines, "2026-11-12", here) == (1, 0)
    assert not rules_in(d)
