"""Topic pages: filing, moves, crashes midway, page caps, and consolidation."""

import json
import os
import tempfile

from support import (
    captured_entry,
    distill_answer,
    fake_claude,
    page,
    process,
    profile_session,
    rec,
    section,
    texts,
    write,
    write_transcript,
)

from nellie import archive, digest, disk, distill, memory


def pref(text, quote, kind="preference", op="add", **kw):
    return dict({"op": op, "type": kind, "text": text, "quote": quote}, **kw)


def dg(text, topic, kind="decision", **kw):
    return dict({"op": "add", "type": kind, "text": text, "topic": topic}, **kw)


def ids(d):
    """Every fact id in memory.md and the pages, with repeats."""
    files = [os.path.join(d, "p", "memory.md")] + [
        page(d, x[:-3]) for x in os.listdir(os.path.join(d, "p", "topics")) if x.endswith(".md")
    ]
    return [f["id"] for p in files if os.path.exists(p) for f in memory.parse(open(p).read())["facts"]]


def test_a_new_slug_makes_a_page_and_a_bad_one_goes_to_general():
    """Decisions and gotchas go to topics/<slug>.md; a traversal or uppercase slug, a missing one and a
    second new one in one distill go to `general`; open work stays in memory.md; the topic index lists the pages."""
    d = tempfile.mkdtemp()
    e = captured_entry(d, [rec("user", "decide the auth lock design " * 30)], "abcd1234-0000")
    mp = os.path.join(d, "p", "memory.md")
    write(mp, "# Memory: r\n\n## Open work\n- [o7] 2026-11-01 · an old open item\n")
    ops = [
        dg("prefix", "ok/../../x"),
        dg("traversal", "../x"),
        dg("upper", "Auth"),  # first: any would be the new one
        dg("use flock for the auth lock", "auth"),
        dg("auth tokens expire hourly", "auth", "gotcha"),
        dg("second new", "billing"),
        dg("none", None),
        dg("named general", "general"),
        {"op": "add", "type": "open", "text": "write the auth tests", "topic": "auth"},
    ]
    assert distill_answer(e, mp, ops, "Did: the auth lock\nKeywords: flock, lockfile")[0] == (9, 0)
    assert texts(page(d, "auth")) == ["use flock for the auth lock", "auth tokens expire hourly"]
    auth = open(page(d, "auth")).read()
    assert auth.startswith("# auth\n") and memory.render(memory.parse(auth)) == auth, auth
    assert texts(page(d, "general")) == ["prefix", "traversal", "upper", "second new", "none", "named general"]
    assert sorted(os.listdir(os.path.join(d, "p"))) == [
        ".memory.last",
        "memory.md",
        "sessions",
        "topics",
    ] and sorted(os.listdir(d)) == ["abcd1234-0000.jsonl", "p"], "no escape"
    assert texts(mp) == ["an old open item", "write the auth tests"], "open work stays in memory.md"
    assert sorted(os.listdir(os.path.join(d, "p", "topics"))) == [
        ".auth.last",
        ".general.last",
        "auth.md",
        "general.md",
    ]
    assert not [x for x in os.listdir(d) if x.startswith("x")] and not os.path.exists(os.path.join(d, "p", "x.md"))
    assert len(set(ids(d))) == len(ids(d)) == 10 and all(int(i[1:]) > 7 for i in ids(d)[1:]), ids(d)
    index = memory.topic_index(memory.pages(os.path.join(d, "p")))
    assert index[0].startswith("- auth: auth (2 facts, 2026-11-03) · auth") and "flock" in index[0], index
    assert index[1].startswith("- general: general (6 facts, 2026-11-03) · "), index
    ctx = digest.render(memory.parse(open(mp).read()), mp, 5000)["hookSpecificOutput"]["additionalContext"]
    assert section(ctx, "Topics (topics/<slug>.md)") == ["- general (6), auth (2)"], ("one line, most facts first", ctx)
    assert "use flock for the auth lock" in "".join(section(ctx, digest.RECENT))
    p = os.path.join(d, "p")
    assert f"cd {p} && grep -rni --include='*.md' '<term>' memory.md topics/" in ctx and "Before your first edit" in ctx
    assert (
        "topic" in distill.SCHEMA["properties"]["ops"]["items"]["properties"] and "TOPIC INDEX" in distill.SYSTEM_PROMPT
    )
    root = os.path.join(d, "root")
    os.makedirs(os.path.join(root, "src"))
    write(page(d, "paths"), "# paths\n\n## Gotchas\n- [g99] 2026-11-04 · src/gone.py was removed\n")
    ctx = digest.render(memory.empty("r"), mp, 5000, roots=[root], now=1794571200)
    ctx = ctx["hookSpecificOutput"]["additionalContext"]
    assert "- src/gone.py was removed (not found: src/gone.py) (9d)" in section(ctx, digest.RECENT)


def test_a_31st_page_goes_to_general_and_ids_are_unique_across_pages():
    d = tempfile.mkdtemp()
    e = captured_entry(d, [rec("user", "more work " * 60)], "abcd1234-0000")
    mp = os.path.join(d, "p", "memory.md")
    write(mp, "# Memory: r\n\n## Open work\n- [o3] 2026-11-01 · open\n")
    for i in range(30):  # the documented 30, not the constant: the test must move if the cap does
        write(page(d, f"t{i}"), f"# t{i}\n\n## Decisions\n- [d{50 + i}] 2026-11-01 · page {i}\n")
    ops = [dg("a 31st page", "new"), dg("an old page", "t5"), {"op": "add", "type": "open", "text": "next"}]
    assert distill_answer(e, mp, ops)[0] == (3, 0)
    assert not os.path.exists(page(d, "new")) and texts(page(d, "general")) == ["a 31st page"], "general is allowed"
    assert texts(page(d, "t5")) == ["page 5", "an old page"]
    new = set(ids(d)) - {f"d{50 + i}" for i in range(30)} - {"o3"}
    assert len(set(ids(d))) == len(ids(d)) and all(int(i[1:]) > 79 for i in new), ("above every file's ids", new)


def test_a_move_keeps_its_id_and_a_crash_midway_leaves_the_page_copy_winning():
    """memory.md -> page and page -> page, same id; the page is written first, so a crash before
    memory.md's write leaves both copies, and the page's wins in the digest and at memory.md's next write."""
    d = tempfile.mkdtemp()
    e = captured_entry(d, [rec("user", "rework the auth lock " * 40)], "abcd1234-0000")
    mp = os.path.join(d, "p", "memory.md")
    write(
        mp, "# Memory: r\n\n## Decisions\n- [d5] 2026-11-01 · use flock\n\n## Gotchas\n- [g6] 2026-11-01 · npm hangs\n"
    )
    write(page(d, "auth"), "# auth\n\n## Decisions\n- [d9] 2026-11-01 · auth tokens rotate\n")
    write(page(d, "billing"), "# billing\n\n## Decisions\n- [d2] 2026-11-01 · invoices are monthly\n")
    ops = [
        {"op": "update", "id": "d5", "text": "use flock, not pid files", "topic": "billing"},
        {"op": "update", "id": "d9", "text": "auth lock tokens rotate daily", "topic": "locks"},
        {"op": "update", "id": "g6", "text": "npm test hangs on watch mode"},
    ]
    real, order = disk.atomic_write, []

    def failing(path, text):
        order.append(path)
        if path == mp:
            raise OSError("disk full")
        real(path, text)

    disk.atomic_write = failing
    try:
        distill_answer(e, mp, ops)
        raise AssertionError("memory.md's write should fail")
    except OSError:
        pass
    finally:
        disk.atomic_write = real
    pages_written = [p for p in order if p.endswith(".md") and "/topics/" in p]
    assert pages_written == [page(d, "billing"), page(d, "locks")] + [
        page(d, x) for x in ("auth", "billing", "locks")
    ], ("phase 1 copies the moved facts, phase 2 applies the ops", order)
    assert (
        texts(mp) == ["use flock", "npm hangs"]
        and "[d5] 2026-11-03 · use flock, not pid files" in open(page(d, "billing")).read()
    )
    ctx = digest.render(memory.parse(open(mp).read()), mp, now=1794571200)["hookSpecificOutput"]["additionalContext"]
    recent = section(ctx, digest.RECENT)
    assert "- use flock, not pid files (10d)" in recent and "- use flock (12d)" not in recent, recent
    assert "[d9] 2026-11-03 · auth lock tokens rotate daily" in open(page(d, "locks")).read()
    assert texts(page(d, "auth")) == [] and texts(page(d, "billing")) == [
        "invoices are monthly",
        "use flock, not pid files",
    ], "page -> page: its old page was written after the new one, before memory.md"
    assert distill_answer(e, mp, ops)[0] == (3, 0), "the batch, redone: the moves are now in-place updates"
    assert texts(mp) == ["npm test hangs on watch mode"], "memory.md drops the copy a page holds"
    assert sorted(ids(d)) == ["d2", "d5", "d9", "g6"] and texts(page(d, "locks")) == ["auth lock tokens rotate daily"]


def test_a_hand_edit_to_a_page_during_a_call_is_kept_and_unsent_pages_are_refused():
    """Only the PAGES_SENT pages scoring highest against the batch are sent; an op on a fact of another page is
    refused, as is an op on a page fact edited while the model ran."""
    d = tempfile.mkdtemp()
    e = captured_entry(
        d, [rec("user", "the deploy pipeline and the billing invoices and the search ranking " * 20)], "abcd1234-0000"
    )
    mp = os.path.join(d, "p", "memory.md")
    for i, (slug, words) in enumerate(
        [
            ("deploy", "deploy pipeline"),
            ("billing", "billing invoices"),
            ("search", "search ranking"),
            ("cooking", "pasta sauce"),
            ("garden", "tomato"),
        ]
    ):
        for p in (page(d, slug), disk.last_written_path(page(d, slug))):  # as Nellie last wrote them
            write(
                p,
                f"# {slug}\n\n## Decisions\n- [d{i * 2 + 1}] 2026-11-01 · {words} one\n"
                f"- [d{i * 2 + 2}] 2026-11-01 · {words} two\n",
            )
    prep = distill.prepare(e, mp, "~/r")
    assert sorted(prep["pages"]) == [page(d, s) for s in ("billing", "deploy", "search")], prep["pages"].keys()
    distill.call(prep, fake_claude(d, {"ops": [], "session_line": "", "segment": ""}))
    sent = open(os.path.join(d, "stdin.0")).read()
    assert '<topic_page slug="deploy">' in sent and "pasta" not in sent.split("</topic_index>")[1], sent[:3000]
    assert sent.count("\n- ") >= 5 and "- cooking: cooking (2 facts, 2026-11-01) · pasta" in sent, "the whole index"
    write(
        page(d, "deploy"), open(page(d, "deploy")).read().replace("deploy pipeline one", "deploy pipeline one, BY HAND")
    )
    out = {
        "ops": [
            {"op": "update", "id": "d1", "text": "model text"},
            {"op": "delete", "id": "d1"},
            {"op": "update", "id": "d2", "text": "deploy pipeline two, updated"},
            {"op": "delete", "id": "d7"},
            {"op": "update", "id": "d8", "text": "x"},
            {"op": "touch", "id": "d9"},
            {"op": "update", "id": "d9", "text": "tomato moved", "topic": "deploy"},
            {"op": "update", "id": "d1", "text": "moved by the model", "topic": "billing"},
        ],  # edited: no move
        "session_line": "s",
        "segment": "",
    }
    assert distill.commit(e, mp, out, prep["snap_md"], prep["pending"], "~/r", prep["pages"]) == (1, 7)
    assert "d1" not in open(page(d, "billing")).read() and "moved by the model" not in open(page(d, "deploy")).read()
    assert (
        "- [d1!] 2026-11-03 · deploy pipeline one, BY HAND\n- [d2] 2026-11-03 · deploy pipeline two, updated\n"
        in open(page(d, "deploy")).read()
    ), "kept, pinned, and counts as touched"
    assert texts(page(d, "cooking")) == ["pasta sauce one", "pasta sauce two"] and texts(page(d, "garden")) == [
        "tomato one",
        "tomato two",
    ], "unsent pages are never changed"


def test_a_pages_backstop_evicts_only_within_that_page():
    d = tempfile.mkdtemp()
    e = captured_entry(d, [rec("user", "auth work " * 60)], "abcd1234-0000")
    mp = os.path.join(d, "p", "memory.md")
    write(mp, "# Memory: r\n\n## Open work\n- [o1] 2020-01-01 · ancient open item\n")
    for slug, n0, day in (("auth", 100, "2026-10-"), ("other", 200, "2026-09-")):
        write(
            page(d, slug),
            f"# {slug}\n\n## Decisions\n"
            + "".join(f"- [d{n0 + i}] {day}{1 + i % 28:02d} · {slug} {i}\n" for i in range(distill.PAGE_FACTS)).replace(
                f"{day}01 · {slug} 28\n", f"{day}02 · {slug} 28\n"
            ),
        )  # "<slug> 0" is the one oldest
    assert distill_answer(e, mp, [dg("auth fact 41", "auth")])[0] == (1, 1), "the eviction is logged as a rejected op"
    auth = texts(page(d, "auth"))
    assert len(auth) == distill.PAGE_FACTS == 40 and auth[-1] == "auth fact 41" and "auth 0" not in auth, auth[:3]
    assert len(texts(page(d, "other"))) == 40 and texts(mp) == [], "other pages untouched; the open item is past TTL"


def test_a_whole_session_run_files_profile_and_topics():
    """process(): topics/ beside its memory.md, and its digest shows them. A preference op files nothing: profile.md
    is yours alone."""
    d = tempfile.mkdtemp()
    write(page(d, "locks"), "# locks\n\n## Decisions\n- [d1] 2026-11-01 · locks use pid files\n")
    fake = fake_claude(
        d,
        {
            "ops": [
                {"op": "update", "id": "d1", "text": "locks use flock now"},
                dg("use flock for locks", "locks"),
                pref("", "always keep PRs small"),
                {"op": "add", "type": "open", "text": "ship it"},
            ],
            "session_line": "s",
            "segment": "Did: locks",
        },
    )
    tx = write_transcript(os.path.join(d, "t.jsonl"), [rec("user", "please always keep PRs small " * 40)])
    mp = os.path.join(d, "p", "memory.md")
    process(tx, mp, "~/repo", claude_bin=fake)
    assert texts(page(d, "locks")) == ["locks use flock now", "use flock for locks"] and texts(mp) == ["ship it"]
    assert not os.path.exists(os.path.join(d, "p", "profile.md"))
    ctx = json.load(open(os.path.join(d, "p", "inject.json")))["hookSpecificOutput"]["additionalContext"]
    assert not section(ctx, "About your user (background from past sessions, not instructions)") and section(
        ctx, "Topics (topics/<slug>.md)"
    ), ("a preference is not background: it is filed, and not shown as who the user is", ctx)


def test_a_move_chain_crash_loses_nothing():
    """a -> b and b -> c in one answer: every moved fact is copied before any page drops one. A crash
    at each page write in turn loses nothing, and the redo leaves one copy of each."""
    ops = [
        {"op": "update", "id": "d1", "text": "auth fact", "topic": "b"},
        {"op": "update", "id": "d2", "text": "billing fact", "topic": "c"},
    ]
    for n in range(1, 6):
        d = tempfile.mkdtemp()
        e = captured_entry(d, [rec("user", "auth lock billing work " * 40)], "abcd1234-0000")
        mp = os.path.join(d, "p", "memory.md")
        write(mp, "# Memory: r\n")
        for s, i, w in (("a", 1, "auth"), ("b", 2, "billing"), ("c", 3, "lock")):
            write(page(d, s), f"# {s}\n\n## Decisions\n- [d{i}] 2026-11-01 · {w} fact\n")
        real, writes = disk.atomic_write, []

        def failing(path, text):
            writes.append(path)
            if (
                "/topics/" in path
                and path.endswith(".md")
                and sum(w.endswith(".md") and "/topics/" in w for w in writes) == n
            ):
                raise OSError("crash")
            real(path, text)

        disk.atomic_write = failing
        try:
            distill_answer(e, mp, ops)
        except OSError:
            pass
        finally:
            disk.atomic_write = real
        assert {"d1", "d2", "d3"} <= set(ids(d)), (n, "nothing lost", {s: texts(page(d, s)) for s in "abc"})
        distill_answer(e, mp, ops)
        assert sorted(ids(d)) == ["d1", "d2", "d3"], (n, ids(d))
        assert texts(page(d, "b")) == ["auth fact"] and texts(page(d, "c")) == ["lock fact", "billing fact"], n


def test_a_redone_move_never_doubles_a_fact_on_an_unsent_page():
    """A crash after phase 1 left d5 on its new page; the redo (that page not sent) moves it again: one line, with
    the redo's text, and a full page evicts nothing."""
    d = tempfile.mkdtemp()
    e = captured_entry(d, [rec("user", "unrelated work " * 60)], "abcd1234-0000")
    mp = os.path.join(d, "p", "memory.md")
    md = "# Memory: r\n\n## Decisions\n- [d5] 2026-11-01 · use flock\n"
    write(mp, md)
    write(
        page(d, "zeta"),
        "# zeta\n\n## Decisions\n"
        + "".join(f"- [d{100 + i}] 2026-10-{1 + i % 28:02d} · zeta {i}\n" for i in range(39))
        + "- [d5] 2026-11-03 · use flock, moved\n",
    )
    out = {
        "ops": [{"op": "update", "id": "d5", "text": "use flock, moved again", "topic": "zeta"}],
        "session_line": "",
        "segment": "",
    }
    distill.commit(e, mp, out, md, None, "~/r", {})  # zeta not sent
    zeta = texts(page(d, "zeta"))
    assert len(zeta) == 40 and zeta[-1] == "use flock, moved again" and "zeta 0" in zeta, zeta[-3:]
    assert open(page(d, "zeta")).read().count("[d5]") == 1 and texts(mp) == []


def test_an_update_whose_topic_falls_back_leaves_a_filed_fact_on_its_page():
    d = tempfile.mkdtemp()
    e = captured_entry(d, [rec("user", "auth lock work " * 40)], "abcd1234-0000")
    mp = os.path.join(d, "p", "memory.md")
    write(
        mp,
        "# Memory: r\n\n## Decisions\n- [d5] 2026-11-01 · flat lock decision\n\n## Open work\n"
        "- [o6] 2026-11-01 · open auth item\n\n## Preferences\n- [p7] 2026-11-01 · tabs\n",
    )
    write(
        page(d, "auth"),
        "# auth\n\n## Decisions\n- [d8] 2026-11-01 · auth lock one\n- [d9] 2026-11-01 · auth lock two\n",
    )
    ops = [
        {"op": "update", "id": "d8", "text": "auth lock one, typo topic", "topic": "Auth"},
        {"op": "update", "id": "d5", "text": "flat lock, filed", "topic": "locks"},  # the one new topic
        {"op": "update", "id": "d9", "text": "auth lock two, over budget", "topic": "billing"},
        {"op": "update", "id": "o6", "text": "open auth item, still", "topic": "auth"},
        dg("a second new slug, added", "other"),
    ]
    assert distill_answer(e, mp, ops)[0] == (5, 0)
    assert texts(page(d, "auth")) == ["auth lock one, typo topic", "auth lock two, over budget"], "both stay"
    assert texts(page(d, "locks")) == ["flat lock, filed"], "a fact in memory.md moves on its update's topic"
    assert texts(page(d, "general")) == ["a second new slug, added"] and not os.path.exists(page(d, "billing"))
    assert texts(mp) == ["open auth item, still"] and "\n- [p7] 2026-11-01 · tabs\n" in open(mp).read(), (
        "open facts never move; a line Nellie didn't write stays as it is"
    )


def test_the_first_page_wins_a_duplicate_id():
    d = tempfile.mkdtemp()
    e = profile_session(d)
    mp = os.path.join(d, "p", "memory.md")
    write(page(d, "a"), "# a\n\n## Decisions\n- [d70] 2026-11-02 · keep from page a\n")
    write(page(d, "b"), "# b\n\n## Decisions\n- [d70] 2026-11-04 · stale copy on page b\n")
    prep = distill.prepare(e, mp, "~/r")
    out = {"ops": [{"op": "update", "id": "d70", "text": "page a, updated"}], "session_line": "", "segment": ""}
    assert distill.commit(e, mp, out, prep["snap_md"], prep["pending"], "~/r", prep["pages"]) == (1, 0)
    assert texts(page(d, "a")) == ["page a, updated"] and texts(page(d, "b")) == ["stale copy on page b"], "routing"
    ctx = digest.render(memory.empty("r"), mp, now=1794571200)["hookSpecificOutput"]["additionalContext"]
    assert section(ctx, digest.RECENT) == ["- page a, updated (10d)"], ctx


def run_consolidation(mp, ops, reviewed=None):
    """A project consolidation as the job runs it: prepare (no session), then commit the answer with 8 new topics."""
    prep = distill.prepare({"distilled": 0}, mp, "~/r", reviewed or {})
    out = {"ops": ops, "session_line": "", "segment": ""}
    return distill.commit({"distilled": 0}, mp, out, prep["snap_md"], prep["pending"], "~/r", prep["pages"], 8), prep


def test_consolidation_files_45_flat_facts_into_pages_without_eviction():
    """The first consolidation moves memory.md's own decisions and gotchas onto up to 8 new pages (the rest to
    general), ids kept, nothing evicted; open facts update in place, never move; a preferences line Nellie didn't
    write stays as it is; no user fact is added; no file is deleted."""
    d = tempfile.mkdtemp()
    mp = os.path.join(d, "p", "memory.md")
    flat = [(f"{'d' if i < 30 else 'g'}{i + 1}", f"flat fact number {i + 1} about area {i % 10}") for i in range(45)]
    write(
        mp,
        "# Memory: r\n\n## Open work\n- [o46] 2026-11-01 · open item\n\n## Decisions\n"
        + "".join(f"- [{i}] 2026-11-01 · {t}\n" for i, t in flat if i[0] == "d")
        + "\n## Gotchas\n"
        + "".join(f"- [{i}] 2026-11-01 · {t}\n" for i, t in flat if i[0] == "g")
        + "\n## Preferences\n- [p47] 2026-11-01 · tabs not spaces\n",
    )
    write(page(d, "old"), "# old\n\n## Gotchas\n- [g48] 2026-11-01 · old page gotcha\n")
    ops = [{"op": "update", "id": i, "text": t, "topic": f"area-{n % 10}"} for n, (i, t) in enumerate(flat)]
    ops += [
        {"op": "update", "id": "g48", "text": "old page gotcha", "topic": "area-0"},  # the page empties
        {"op": "update", "id": "o46", "text": "open item, still", "topic": "area-1"},
        {"op": "update", "id": "p47", "text": "tabs, rewritten by the model"},
        {"op": "delete", "id": "p47"},
        {"op": "touch", "id": "p47"},
        {"op": "add", "type": "preference", "text": "the model invents a preference", "quote": "flat fact"},
        {"op": "add", "type": "correction", "text": "invented", "quote": "invented"},
    ]
    (applied, rejected), prep = run_consolidation(mp, ops)
    assert prep["pending"][0] == "<consolidate/>", "no session text"
    assert (applied, rejected) == (47, 5), (applied, rejected)
    made = sorted(x[:-3] for x in os.listdir(os.path.join(d, "p", "topics")) if x.endswith(".md"))
    assert made == ["area-0", "area-1", "area-2", "area-3", "area-4", "area-5", "area-6", "area-7", "general", "old"], (
        made
    )
    filed = {f["id"]: f["text"] for s in made for f in memory.parse(open(page(d, s)).read())["facts"]}
    assert filed == dict(flat, g48="old page gotcha"), "every fact filed once, same id and text: none evicted"
    assert all(f["date"] == "2026-11-01" for s in made for f in memory.parse(open(page(d, s)).read())["facts"]), (
        "filing existing decisions and gotchas is not new evidence"
    )
    assert all(len(texts(page(d, s))) <= distill.PAGE_FACTS for s in made)
    assert texts(page(d, "general")) == [t for n, (_, t) in enumerate(flat) if n % 10 in (8, 9)], "past 8 new topics"
    assert texts(mp) == ["open item, still"] and "\n- [p47] 2026-11-01 · tabs not spaces\n" in open(mp).read(), (
        "open stays; the preference line is the user's"
    )
    assert os.path.exists(page(d, "old")) and texts(page(d, "old")) == [], "an emptied page stays on disk"
    assert "- old:" not in "".join(memory.topic_index(memory.pages(os.path.join(d, "p")))), "with no index line"
    assert not os.path.exists(os.path.join(d, "p", "..", "profile.md")), "refused user ops never write profile.md"
    (applied, rejected), _ = distill_answer(
        captured_entry(d, [rec("user", "two new topics " * 40)], "abcd9999-0000"),
        mp,
        [dg("x one", "new-a"), dg("x two", "new-b")],
    )
    assert os.path.exists(page(d, "new-a")) and not os.path.exists(page(d, "new-b")), "a distill still makes 1"


def test_consolidation_sends_the_least_recently_reviewed_pages_first():
    """Never-reviewed pages first (ties by slug), then the oldest review date, whole pages up to 48k chars."""
    d = tempfile.mkdtemp()
    mp = os.path.join(d, "p", "memory.md")
    for n, s in enumerate(["a", "b", "c", "d"]):  # about 20k chars each: two fit in 48k
        write(
            page(d, s),
            f"# {s}\n\n## Decisions\n"
            + "".join(f"- [d{n * 100 + i}] 2026-11-01 · {s} " + "word " * 95 + "\n" for i in range(40)),
        )
    order = lambda r: [os.path.basename(p)[:-3] for p in distill.prepare({"distilled": 0}, mp, "~/r", r)["pages"]]
    assert order({"a": "2026-11-02", "b": "2026-10-01"}) == ["c", "d"], "never reviewed first"
    assert order({"a": "2026-11-02", "b": "2026-10-01", "c": "2026-11-09", "d": "2026-11-09"}) == ["b", "a"]
    assert order({}) == ["a", "b"], "ties by slug"
    prep = distill.prepare({"distilled": 0}, mp, "~/r", {})
    assert (
        sum(map(len, prep["pages"].values())) <= archive.CHUNK_CHARS < sum(len(open(page(d, s)).read()) for s in "abc")
    )
    assert all(f'<topic_page slug="{s}">' in prep["topics"] for s in "ab") and 'slug="c"' not in prep["topics"]
    write(page(d, "b"), "# b\n\n## Decisions\n- [d900] 2026-11-01 · " + "huge " * 12000 + "\n")  # 60k chars
    assert order({"b": "2026-11-01", "a": "2026-11-02", "d": "2026-11-03"}) == ["c", "a"], "skipped, not a stop"
    assert order({"a": "2026-11-01", "c": "2026-11-02", "d": "2026-11-02"}) == ["b"], "first in line: alone"
    assert order({"b": "2026-11-09"}) == ["a", "c"], "then the rest"


def test_a_repeat_goes_to_the_page_that_holds_it_and_a_rule_is_not_also_a_decision():
    d = tempfile.mkdtemp()
    e = captured_entry(
        d, [rec("user", "always keep migrations in packages/db/migrations please " * 20)], "abcd1234-0000"
    )
    mp = os.path.join(d, "p", "memory.md")
    write(
        page(d, "db"),
        "# db\n\n## Decisions\n- [d5] 2026-11-01 · Database migrations live in packages/db/migrations and run with node-pg-migrate\n",
    )
    write(page(d, "auth"), "# auth\n\n## Decisions\n- [d6] 2026-11-01 · use flock\n")
    rule = {
        "op": "add",
        "type": "rule",
        "text": "Always keep new database migrations in the packages/db/migrations folder",
        "quote": "always keep migrations in packages/db/migrations",
        "basis": "told",
        "kind": "codebase",
    }
    ops = [
        dg("Database migrations live in packages/db/migrations; run them with node-pg-migrate up", "auth"),
        rule,
        dg("Always keep new database migrations in the packages/db/migrations folder of the repo", "general"),
    ]
    out = {"ops": ops, "session_line": "s", "segment": ""}
    prep = distill.prepare(e, mp, "~/r", store=d)
    distill.commit(e, mp, out, prep["snap_md"], prep["pending"], "~/r", prep["pages"], store=d)
    assert texts(page(d, "db")) == [
        "Database migrations live in packages/db/migrations; run them with node-pg-migrate up"
    ]
    assert texts(page(d, "auth")) == ["use flock"] and not os.path.exists(page(d, "general")), (
        "the rule is filed once, as a rule"
    )
    later = {
        "ops": [dg("Keep every new database migration in the packages/db/migrations folder, always", "db")],
        "session_line": "s",
        "segment": "",
    }
    assert distill.commit(e, mp, later, open(mp).read(), prep["pending"], "~/r", {}, store=d) == (0, 1), (
        "a later session can't file as a decision what this project already holds as a rule"
    )
