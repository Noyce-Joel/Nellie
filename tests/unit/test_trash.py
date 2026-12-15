"""trash.md: no path that drops or rewrites a stored line loses its text; none of them reads it back."""

import json
import os
import re
import tempfile

from support import captured_entry, distill_answer, page, rec, rules_md, write

from nellie import digest, disk, distill, memory, rules

TRASH_ROW = re.compile(r"^- \d{4}-\d{2}-\d{2} · ([a-z-]+)(?: by ([a-z]\d+))? · (\S+) · (- \[[a-z]\d+!?\] .*)$")


def lines(d):
    """Every fact line in the project folder's files, as stored: {line text: rendered line}."""
    out = {}
    for p in [os.path.join(d, "p", n) for n in ("memory.md", "rules.md")] + [
        os.path.join(d, "p", "topics", x) for x in sorted(os.listdir(os.path.join(d, "p", "topics")))
    ]:
        if os.path.exists(p):
            out.update((f["text"], memory._fact_line(f)) for f in memory.parse(open(p).read())["facts"])
    return out


def trash(d):
    """trash.md's rows as (why, by, file, old line), every row of the file accounted for."""
    md = disk.read(os.path.join(d, "p", disk.TRASH))
    rows = [r for r in md.split("\n") if r.startswith("- ")]
    got = [TRASH_ROW.match(r) for r in rows]
    assert all(got), [r for r, m in zip(rows, got) if not m]
    return [m.groups() for m in got]


def lost(before, after, rows):
    """Lines of `before` whose text is neither stored nor in the trash, verbatim."""
    binned = {r[3] for r in rows}
    return [line for t, line in before.items() if t not in after and line not in binned]


def setup(d):
    e = captured_entry(
        d, [rec("user", "the auth work and the deploy " * 30, ts="2026-11-10T10:00:00Z")], "abcd1234-0000"
    )
    mp = os.path.join(d, "p", "memory.md")
    write(
        mp,
        "# Memory: r\n\n## Open work\n"
        "- [o1] 2026-11-10 · You: rerun the benchmark against the frozen store before the release\n"
        "- [o2!] 2026-11-10 · You: ship v0.4 once the harness numbers are in\n"
        "- [o3] 2020-01-01 · Agent: an open item nobody has touched for years\n",
    )
    write(
        page(d, "auth"),
        "# auth\n\n## Decisions\n"
        + "".join(f"- [d{100 + i}] 2026-10-{1 + i % 28:02d} · auth decision {i} about tokens\n" for i in range(38))
        + "- [d200!] 2026-01-01 · the session cookie stays httpOnly; pinned by hand\n"
        + "- [d201] 2026-11-01 · Refresh tokens rotate on every use and the old one is revoked at once server side\n",
    )
    write(page(d, "deploy"), "# deploy\n\n## Gotchas\n- [g300] 2026-11-01 · the deploy script needs AWS_PROFILE set\n")
    return e, mp


def test_every_distill_removal_lands_in_the_trash_and_a_pin_holds():
    """Delete, update, twin, a move that rewrites, the page cap and the 21-day rule, in one real commit: no line's
    text vanishes without a trash row, each row names why and the line that replaced it, and the old line is
    verbatim, so restoring is a copy back. A model op never moves a pinned line."""
    d = tempfile.mkdtemp()
    e, mp = setup(d)
    before = lines(d)
    ops = [
        {"op": "delete", "id": "d105"},
        {"op": "update", "id": "d106", "text": "auth decision 6, reworded by the model"},
        {"op": "update", "id": "o1", "text": "rerun the benchmark on the frozen store", "owner": "you"},
        {
            "op": "add",
            "type": "decision",
            "topic": "auth",
            "text": "Refresh tokens rotate on every use and the old one is revoked at once on the server",
        },  # a twin
        {"op": "update", "id": "g300", "topic": "auth", "text": "deploy needs AWS_PROFILE and a region"},  # a move
        {"op": "delete", "id": "d200"},
        {"op": "update", "id": "o2", "text": "the model rewrites a pinned line"},
        {"op": "add", "type": "decision", "topic": "auth", "text": "a brand new auth decision"},
        {"op": "add", "type": "decision", "topic": "auth", "text": "another brand new auth decision"},
    ]
    distill_answer(e, mp, ops)
    after, rows = lines(d), trash(d)
    assert lost(before, after, rows) == [], lost(before, after, rows)
    why = {r[3].split(" · ", 1)[1]: r[:3] for r in rows}
    assert why["auth decision 5 about tokens"] == ("distill-delete", None, "topics/auth.md"), why
    assert why["auth decision 6 about tokens"] == ("distill-update", "d106", "topics/auth.md"), why
    assert why["You: rerun the benchmark against the frozen store before the release"] == (
        "distill-update",
        "o1",
        "memory.md",
    ), why
    assert why["Refresh tokens rotate on every use and the old one is revoked at once server side"][:2] == (
        "distill-twin",
        "d201",
    ), why
    assert why["the deploy script needs AWS_PROFILE set"] == ("distill-update", "g300", "topics/deploy.md"), why
    assert why["Agent: an open item nobody has touched for years"][0] == "expire", why
    assert sum(r[0] == "cap" for r in rows) == 2, "40 places, 42 lines: the 2 oldest unpinned go"
    for r in rows:
        assert r[3] == before[r[3].split(" · ", 1)[1]], "the old line, verbatim: copy it back to restore"
    assert "the session cookie stays httpOnly; pinned by hand" in after, "a pinned line: no delete, no eviction"
    assert "You: ship v0.4 once the harness numbers are in" in after
    assert not any("pinned" in r[3] or "ship v0.4" in r[3] for r in rows)
    once = open(os.path.join(d, "p", disk.TRASH)).read()
    distill_answer(e, mp, [{"op": "touch", "id": "d201"}])
    assert open(os.path.join(d, "p", disk.TRASH)).read() == once, "nothing removed, nothing binned"


def test_consolidation_closing_and_a_rules_delete_bin_their_lines():
    d = tempfile.mkdtemp()
    e, mp = setup(d)
    prep = distill.prepare({"distilled": 0}, mp, "~/r", {})
    assert prep["pending"][0] == "<consolidate/>"
    distill.commit(
        {"distilled": 0},
        mp,
        {"ops": [{"op": "delete", "id": "g300"}], "session_line": ""},
        prep["snap_md"],
        prep["pending"],
        "~/r",
        prep["pages"],
        8,
    )
    write(mp, "# Memory: r\n\n## Open work\n- [o9] 2026-11-01 · You: merge #12 after review\n")
    assert distill.close_open(mp, lambda text: "2026-11-02", "2026-11-09") == 1
    store, rp = os.path.join(d, "store"), os.path.join(d, "p", "rules.md")
    rmd = rules_md(['- [r5] 2026-11-01 · Use pnpm, never npm, in this repo · "it\'s pnpm here" [abcd1234]'])
    write(rp, rmd)
    write(disk.last_written_path(rp), rmd)  # Nellie's own line, not one you edited
    revoke = "Drop the rule about pnpm"
    delete = {"op": "delete", "id": "r5", "quotes": [{"session": "s", "quote": revoke}]}
    assert rules.commit(store, [delete], {"s": ("p", [revoke])}, "2026-11-09", ("p", rp)) == (1, 0)
    rows = {r[3].split(" · ", 1)[1]: r[:3] for r in trash(d)}
    assert rows["the deploy script needs AWS_PROFILE set"] == ("consolidate-delete", None, "topics/deploy.md"), rows
    assert rows["You: merge #12 after review"] == ("closed", None, "memory.md"), rows
    assert rows['Use pnpm, never npm, in this repo · "it\'s pnpm here" [abcd1234]'] == (
        "rules-delete",
        None,
        "rules.md",
    ), rows


def test_the_trash_is_never_shown_or_sent():
    d = tempfile.mkdtemp()
    e, mp = setup(d)
    distill_answer(e, mp, [{"op": "delete", "id": "d105"}, {"op": "delete", "id": "g300"}])
    assert trash(d)
    out = digest.render(memory.parse(open(mp).read()), mp, 5000)
    prep = distill.prepare(e, mp, "~/r")
    cons = distill.prepare({"distilled": 0}, mp, "~/r", {})
    for text in (json.dumps(out), json.dumps(prep), json.dumps(cons)):
        assert "auth decision 5 about tokens" not in text and "AWS_PROFILE" not in text and disk.TRASH not in text
    assert "trash" not in memory.pages(os.path.join(d, "p")), "never a topic page"
