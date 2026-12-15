"""Edits stick: pins, adopted typed lines, and deleted lines no model call brings back."""

import contextlib
import json
import os
import re
import tempfile

from support import captured_entry, rec, texts, write

from nellie import digest, disk, distill, edits, memory, rules


def test_no_model_op_or_cap_takes_a_pinned_line():
    """A pin locks a line against update, delete, the page cap, the 21-day rule and the open-work cap. A touch still
    dates it, and the closing rule still takes pinned open work whose PRs have closed."""
    mem = memory.parse(
        "# Memory: r\n\n## Open work\n- [o1!] 2026-10-01 · You: ship the thing\n- [o2] 2026-10-01 · old and plain\n\n"
        "## Decisions\n- [d3!] 2026-10-01 · use flock for the lock\n"
    )
    assert edits.apply_ops(
        mem,
        [
            {"op": "update", "id": "o1", "text": "reworded"},
            {"op": "delete", "id": "d3"},
            {"op": "delete", "id": "o1"},
            {"op": "touch", "id": "d3"},
        ],
        "2026-11-05",
    ) == (1, 3)
    memory.expire(mem, "2026-11-05")
    assert memory.render(mem) == (
        "# Memory: r\n\n## Open work\n- [o1!] 2026-10-01 · You: ship the thing\n\n"
        "## Decisions\n- [d3!] 2026-11-05 · use flock for the lock\n"
    ), memory.render(mem)
    page = memory.parse(
        "# t\n\n## Decisions\n- [d1!] 2026-01-01 · the oldest line, pinned\n"
        + "".join(f"- [d{i}] 2026-02-{i:02d} · fact {i}\n" for i in range(2, distill.PAGE_FACTS + 2))
    )
    assert edits.cap(page, distill.PAGE_FACTS) == 1 and len(page["facts"]) == distill.PAGE_FACTS
    assert [f["id"] for f in page["facts"]][:2] == ["d1", "d3"], "the oldest unpinned line went, not the pinned one"
    full = memory.empty("r")
    full["facts"] = [{"id": "o1", "type": "open", "date": "2026-11-01", "text": "mine", "pin": True}] + [
        {"id": f"o{i}", "type": "open", "date": "2026-11-02", "text": "o"} for i in range(2, memory.MAX_OPEN + 2)
    ]
    memory.expire(full, "2026-11-03")
    assert len(full["facts"]) == memory.MAX_OPEN and full["facts"][0]["id"] == "o1", (
        "the cap never evicts a pinned line"
    )
    done = memory.parse("# Memory: r\n\n## Open work\n- [o1!] 2026-11-01 · You: merge #12\n")
    memory.expire(done, "2026-11-09", lambda text: "2026-11-03")
    assert done["facts"] == [], "its PR closed 3 days ago: a pin locks the wording, the work is still done"


def test_an_edit_is_pinned_a_typed_line_adopted_a_deleted_line_tombstoned():
    """settle, through settle_all (a job's start, a digest about to be shown): one pass over a project's files."""
    d = tempfile.mkdtemp()
    pdir = os.path.join(d, "p")
    mp, page = os.path.join(pdir, "memory.md"), os.path.join(pdir, "topics", "auth.md")
    was = (
        "# Memory: r\n\n## Overview\n- [v1] 2026-11-01 · Test: make check\n\n## Open work\n- [o2] 2026-11-01 · You: ship the thing\n"
        "- [o3] 2026-11-01 · Agent: fix the flaky login test in CI\n\n## Notes\n- a note under a heading of my own\n"
    )
    pg = "# auth\n\n## Decisions\n- [d7] 2026-11-01 · sessions live in redis\n\n## Gotchas\n"
    for path, text in ((mp, was), (page, pg)):
        write(path, text)
        write(disk.last_written_path(path), text)
    assert edits.settle_all([pdir], "2026-11-05") == 0, "nothing by hand: nothing written"
    write(
        mp,
        was.replace("ship the thing", "ship the thing on Friday")
        .replace("- [o3] 2026-11-01 · Agent: fix the flaky login test in CI\n", "")
        .replace("## Open work\n", "## Open work\n- Waiting: client to send the photos\n"),
    )
    write(page, pg + "- cookies need SameSite=Lax\n")
    assert edits.settle_all([pdir], "2026-11-05") == 2
    md = open(mp).read()
    assert md == (
        "# Memory: r\n\n## Overview\n- [v1] 2026-11-01 · Test: make check\n\n## Open work\n"
        "- [o8!] 2026-11-05 · Waiting: client to send the photos\n- [o2!] 2026-11-05 · You: ship the thing on Friday\n\n"
        "## Notes\n- a note under a heading of my own\n"
    ), md
    assert open(page).read() == pg + "- [g9!] 2026-11-05 · cookies need SameSite=Lax\n", (
        "ids go on across the project's files"
    )
    assert open(disk.last_written_path(mp)).read() == md, (
        "Nellie's copy is in step: the pin, not a difference, marks the line now"
    )
    gone = open(os.path.join(pdir, disk.FORGOTTEN)).read()
    assert gone.startswith(edits.FORGOTTEN_NEW) and re.search(
        r"(?m)^- \d{4}-\d\d-\d\d · Agent: fix the flaky login test in CI$", gone
    )
    assert edits.tombstones(mp) == edits.tombstones(page) == ["Agent: fix the flaky login test in CI"], (
        "one list for the folder"
    )
    assert edits.settle_all([pdir], "2026-11-06") == 0 and open(os.path.join(pdir, disk.FORGOTTEN)).read() == gone, (
        "once"
    )
    write(
        mp, md.replace("[o2!]", "[o2]")
    )  # you take the pin off: it stays off, and the line is Nellie's to update again
    assert (
        edits.settle_all([pdir], "2026-11-06") == 0
        and "- [o2] 2026-11-05 · You: ship the thing on Friday" in open(mp).read()
    )
    mem = memory.parse(open(mp).read())
    assert edits.apply_ops(mem, [{"op": "update", "id": "o2", "text": "You: ship it Monday"}], "2026-11-07") == (1, 0)
    os.remove(mp)  # the whole file gone is a reset, not a delete of every line
    assert edits.settle_all([pdir], "2026-11-06") == 0 and open(os.path.join(pdir, disk.FORGOTTEN)).read() == gone
    fresh = os.path.join(
        d, "q", "memory.md"
    )  # a file Nellie never wrote: a typed line is adopted, nothing else is known
    write(
        fresh, "# Memory: q\n\n## Open work\n- You: call the client\n- [o4] 2026-11-01 · a line with a tag of its own\n"
    )
    assert edits.settle_all([os.path.dirname(fresh)], "2026-11-05") == 1
    assert "- [o5!] 2026-11-05 · You: call the client\n- [o4] 2026-11-01 · a line with a tag" in open(fresh).read()
    assert texts(disk.last_written_path(fresh)) == ["You: call the client"]
    assert not os.path.exists(os.path.join(d, "q", disk.FORGOTTEN))


def test_a_deleted_line_is_not_added_again():
    """tombstoned(): the same words, whatever the case and punctuation, and a rule's own text only; a re-wording is
    a new line (delete it again)."""
    T = [
        "Run make lint before every commit",
        'Use pnpm in bakery-site, never npm. · "stop using npm here" [abcd1234] · corrected',
    ]
    for back in ("run make lint before every commit.", "Use pnpm in bakery-site; never npm"):
        assert edits.tombstoned(back, T), back
    for new in ("Before each commit, run make lint", "Run make check before every commit", "Use yarn in bakery-site"):
        assert not edits.tombstoned(new, T), new
    assert edits.tombstoned("anything at all", []) is None and edits.tombstoned("", T) is None


def test_no_model_call_brings_back_a_line_you_deleted():
    """The gate, at every writer: a session's distill (facts, open work, a rule, the What line). A refusal is counted and logged; a line you type yourself is not gated."""
    d = tempfile.mkdtemp()
    store, pdir = os.path.join(d, "store"), os.path.join(d, "store", "projects", "app")
    mp, rp, page = (
        os.path.join(pdir, "memory.md"),
        os.path.join(pdir, disk.RULES_MD),
        os.path.join(pdir, "topics", "db.md"),
    )
    files = {
        mp: "# Memory: app\n\n## Overview\n- [v1] 2026-11-01 · Test: make check\n- [v2] 2026-11-01 · What: a freight quoting API.\n\n"
        "## Open work\n- [o3] 2026-11-01 · You: decide whether to cache geocoder lookups in Redis\n",
        page: "# db\n\n## Decisions\n- [d4] 2026-11-01 · Staging database listens on port 5433\n- [d5] 2026-11-01 · Migrations run with alembic\n",
        rp: rules.RULES_NEW.replace(
            "## Rules\n",
            '## Rules\n- [r6] 2026-11-01 · Run make lint before every commit. · "always run make lint before you commit" [aaaa1111] · told\n',
        ),
    }
    for path, text in files.items():
        write(path, text)
        write(disk.last_written_path(path), text)
    write(
        mp,
        files[mp]
        .replace("- [v1] 2026-11-01 · Test: make check\n- [v2] 2026-11-01 · What: a freight quoting API.\n", "")
        .replace("- [o3] 2026-11-01 · You: decide whether to cache geocoder lookups in Redis\n", ""),
    )
    write(page, files[page].replace("- [d4] 2026-11-01 · Staging database listens on port 5433\n", ""))
    write(rp, rules.RULES_NEW)
    e = captured_entry(
        d,
        [rec("user", "always run make lint before you commit, and staging is on 5433. " + "more words here. " * 40)],
        "aaaa1111-0000",
    )
    facts = "folder: app\nfiles: pyproject.toml"
    prep = distill.prepare(e, mp, "/app", store=store, facts=facts)
    assert prep["facts"] == facts, "the deletes are not settled yet: still asked"
    out = {
        "ops": [
            {"op": "add", "type": "decision", "topic": "db", "text": "Staging database listens on port 5433."},
            {"op": "add", "type": "open", "owner": "you", "text": "Decide whether to cache geocoder lookups in Redis"},
            {"op": "update", "id": "d5", "text": "Staging database listens on port 5433"},
            {
                "op": "add",
                "type": "rule",
                "text": "Run make lint before every commit.",
                "basis": "told",
                "kind": "codebase",
                "quote": "always run make lint before you commit",
            },
            {"op": "add", "type": "overview", "text": "A freight quoting API."},
            {"op": "add", "type": "decision", "topic": "db", "text": "Staging moved to port 6543 (not 5433)"},
        ],
        "session_line": "s",
        "segment": "",
    }
    err = os.path.join(d, "err")
    with open(err, "w") as f, contextlib.redirect_stderr(f):
        assert distill.commit(e, mp, out, prep["snap_md"], prep["pending"], "/app", prep["pages"], store=store) == (
            1,
            5,
        )
    assert texts(page) == ["Migrations run with alembic", "Staging moved to port 6543 (not 5433)"], texts(page)
    assert texts(mp) == [] and memory.parse(open(rp).read())["facts"] == [], "nothing you deleted came back"
    log = open(err).read()
    assert (
        log.count("nellie: tomb: ") == 5
        and "tomb: Staging database listens on port 5433. <- Staging database listens on port 5433\n" in log
    ), log
    assert distill.prepare(e, mp, "/app", store=store, facts=facts)["facts"] == "", (
        "you deleted the What line: not asked again"
    )
    write(
        rp, rules.RULES_NEW.replace("## Rules\n", "## Rules\n- Run make lint before every commit.\n")
    )  # you type it back
    edits.settle_file(rp, "2026-11-08")
    assert re.search(r"(?m)^- \[r\d+!\] 2026-11-08 · Run make lint before every commit\.$", open(rp).read()), (
        "typed by you: adopted, whatever forgotten.md says"
    )
    for _name in ("memory.md", "rules.md"):
        assert disk.FORGOTTEN not in json.dumps(distill.prepare(e, mp, "/app", store=store, facts=facts)), (
            "never sent to a model"
        )
    ctx = digest.render(memory.parse(open(mp).read()), mp, 5000, rules=[(rp, memory.parse(open(rp).read()))])
    assert "5433 on" not in json.dumps(ctx) and "geocoder" not in json.dumps(ctx), "never shown"


def test_a_commit_settles_every_file_before_any_op():
    """A line deleted from one page is not added to another by the same answer, and a pinned line is never moved."""
    d = tempfile.mkdtemp()
    e = captured_entry(d, [rec("user", "talk about the deploy " * 60)], "abcd1234-0000")
    pdir = os.path.join(d, "p")
    mp, a, b = (
        os.path.join(pdir, "memory.md"),
        os.path.join(pdir, "topics", "deploy.md"),
        os.path.join(pdir, "topics", "infra.md"),
    )
    pa = "# deploy\n\n## Decisions\n- [d1] 2026-11-01 · routeplan deploys to render on merge to main\n- [d2] 2026-11-01 · deploys need a green CI run first\n"
    pb = "# infra\n\n## Decisions\n- [d3] 2026-11-01 · terraform state lives in the ops bucket\n"
    for path, text in ((a, pa), (b, pb)):
        write(path, text)
        write(disk.last_written_path(path), text)
    prep = distill.prepare(e, mp, "~/r")
    write(
        a,
        pa.replace("- [d1] 2026-11-01 · routeplan deploys to render on merge to main\n", "").replace(
            "green CI run first", "green CI run, always"
        ),
    )
    out = {
        "ops": [
            {
                "op": "add",
                "type": "decision",
                "topic": "infra",
                "text": "Routeplan deploys to render on merge to main.",
            },
            {"op": "update", "id": "d2", "text": "deploys need a green CI run", "topic": "infra"},
        ],
        "session_line": "s",
        "segment": "",
    }
    with open(os.path.join(d, "err"), "w") as f, contextlib.redirect_stderr(f):
        assert distill.commit(e, mp, out, prep["snap_md"], prep["pending"], "~/r", prep["pages"]) == (0, 2)
    assert (
        texts(b) == ["terraform state lives in the ops bucket"]
        and "- [d2!] 2026-11-03 · deploys need a green CI run, always\n" in open(a).read()
    )


def test_first_template_adoption_records_what_a_later_deletion_removes():
    path = os.path.join(tempfile.mkdtemp(), "rules.md")
    write(path, rules.RULES_NEW.replace("## Rules\n", "## Rules\n- Use the project formatter.\n"))
    assert edits.settle_file(path, "2026-11-20")
    assert disk.read(disk.last_written_path(path)) == disk.read(path)
    write(path, rules.RULES_NEW)
    assert edits.settle_file(path, "2026-11-21")
    assert edits.tombstones(path) == ["Use the project formatter."]
    assert not edits.settle_file(path, "2026-11-22")
    assert edits.tombstoned("Use the project formatter", edits.tombstones(path))


def test_deletion_matching_keeps_unicode_and_never_matches_empty_keys():
    deleted = ["构建工具", "Café", "STRASSE", "???"]
    assert edits.tombstoned("预览端口", deleted) is None
    assert edits.tombstoned("दिन", ["दीन"]) is None
    assert edits.tombstoned("构建工具。", deleted) == "构建工具"
    assert edits.tombstoned("Cafe\u0301!", deleted) == "Café"
    assert edits.tombstoned("Straße", deleted) == "STRASSE"
    assert edits.tombstoned("!", deleted) is None and edits.tombstoned("", deleted) is None


def test_equal_day_caps_keep_pins_and_later_additions():
    day = "2026-11-11"
    for kind, prefix, n in (("decision", "d", distill.PAGE_FACTS), ("open", "o", memory.MAX_OPEN)):
        mem = memory.parse(
            "".join(f"- [{prefix}{i}{'!' if i == 1 else ''}] {day} · item {i}\n" for i in range(1, n + 1))
        )
        assert edits.apply_ops(mem, [dict(op="add", type=kind, text="latest addition")], day) == (1, 0)
        if kind == "open":
            memory.expire(mem, day)
        else:
            assert edits.cap(mem, n) == 1
        assert [f["id"] for f in mem["facts"]] == [prefix + "1"] + [f"{prefix}{i}" for i in range(3, n + 2)]
        assert mem["facts"][-1]["text"] == "latest addition"
