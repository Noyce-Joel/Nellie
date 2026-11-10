"""memory.md: parse and render byte for byte, model ops, pins, caps, duplicates and closing open work."""

import os
import re
import tempfile

from support import FAKE_KEY, captured_entry, rec, section, write

from nellie import digest, disk, distill, edits, memory, rules


def test_apply_ops():
    mem = memory.empty("~/repo")
    a, r = edits.apply_ops(
        mem,
        [
            {"op": "add", "type": "open", "text": "finish admin endpoint " + "word " * 60},
            {"op": "add", "type": "gotcha", "text": "npm test hangs; use test:ci"},
            {"op": "add", "type": "bogus", "text": "x"},
            {"op": "delete", "id": "d99"},
        ],
        "2026-11-01",
    )
    assert (a, r) == (2, 2)
    o = next(f for f in mem["facts"] if f["type"] == "open")
    assert len(o["text"].split()) == memory.MAX_WORDS and o["text"].endswith("…") and o["id"] == "o1", (
        "one endless sentence"
    )
    edits.apply_ops(
        mem,
        [
            {"op": "update", "id": "o1", "text": "admin endpoint done except tests"},
            {"op": "touch", "id": "g2"},
            {"op": "add", "type": "decision", "text": f"use {FAKE_KEY}"},
        ],
        "2026-11-02",
    )
    assert mem["facts"][0]["text"] == "admin endpoint done except tests" and mem["facts"][1]["date"] == "2026-11-02"
    assert FAKE_KEY not in memory.render(mem), "model output is redacted before storing"
    edits.apply_ops(mem, [{"op": "delete", "id": "o1"}], "2026-11-03")
    assert "o1" not in [f["id"] for f in mem["facts"]] and "[o1]" not in memory.render(mem)


def test_memory_roundtrip_is_byte_exact():
    md = (
        "# Memory: ~/repo\n<!-- my own comment -->\n\n## Open work\n- [o1] 2026-11-01 · ship it\n"
        "- a hand-written note\n\n## My own notes\nfree text, kept in place\n"
        "- [g2] 2026-11-02 · a gotcha I filed under my own heading\n\n## Decisions\n\n## Recent sessions\n"
        "- 2026-11-01 main · a session line with no id\n- 2026-11-02 main [abcd1234] · a session line with its id"
    )
    assert memory.render(memory.parse(md)) == md, "no trailing newline, custom heading, comment: all kept"
    assert memory.render(memory.parse(md + "\n")) == md + "\n", "a trailing newline is kept too"
    mem = memory.parse(md)
    edits.apply_ops(mem, [{"op": "add", "type": "open", "text": "write the tests"}], "2026-11-03")
    out = memory.render(mem)
    assert out.replace("- [o3] 2026-11-03 · write the tests\n", "", 1) == md, out
    assert out.index("ship it") < out.index("write the tests") < out.index("a hand-written note")
    fresh = memory.render(memory.empty("~/new"))
    assert memory.render(memory.parse(fresh)) == fresh and "## Overview\n\n## Open work\n" in fresh
    assert "## Recent sessions" not in fresh and "## Decisions" not in fresh, "overview and open work only"


def test_a_line_nellie_did_not_write_is_kept_as_it_is():
    """A line Nellie didn't write is kept as it is (decisions and gotchas in memory.md itself, a preferences list, a
    session log, a rule with a note for its proof): it is never converted or dropped, but kept byte for byte."""
    d = tempfile.mkdtemp()
    e = captured_entry(d, [rec("user", "work on the lock " * 60)], "abcd1234-0000")
    mp, rp = os.path.join(d, "p", "memory.md"), os.path.join(d, "p", disk.RULES_MD)
    md = (
        "# Memory: r\n"
        + memory.COMMENT
        + "\n\n## Decisions\n- [d1] 2026-11-01 · use flock, not a pid file\n\n## Gotchas\n\n"
        "## Preferences\n- [p2] 2026-11-01 · tabs\n\n## Recent sessions\n- 2026-11-01 main [aaaa1111] · nellie wrote this\n"
    )
    rules_text = rules.RULES_NEW.replace(
        "## Rules\n", "## Rules\n- [r3] 2026-11-01 · Keep bullets short. · from my notes\n"
    )
    for p, text in ((mp, md), (rp, rules_text)):
        write(p, text)
        write(disk.last_written_path(p), text)
    distill.commit(e, mp, {"ops": [], "session_line": "s", "segment": ""}, md)
    rules.commit(d, [], {}, "2026-11-03", ("p", rp))
    assert open(mp).read() == md and open(rp).read() == rules_text, (open(mp).read(), open(rp).read())


def test_a_pin_mark_is_read_and_kept_in_every_file():
    """The parse keeps a pin; the commit rules decide what a pin forbids. `!` after the id, in any file."""
    md = (
        "# Memory: r\n\n## Open work\n- [o4!] 2026-11-01 · pinned open line\n- [o5] 2026-11-01 · plain open line\n\n"
        "## Decisions\n- [d3!] 2026-11-02 · pinned decision\n\n## Rules\n- [r6!] 2026-11-03 · Keep it short. · from my notes\n\n"
        "## Recent sessions\n"
    )
    mem = memory.parse(md)
    assert memory.render(mem) == md, "byte-exact with pins"
    pins = {f["id"]: f.get("pin", False) for f in mem["facts"]}
    assert pins == {"o4": True, "o5": False, "d3": True, "r6": True}, pins
    edits.apply_ops(
        mem,
        [
            {"op": "update", "id": "o4", "text": "pinned open line, reworded"},
            {"op": "touch", "id": "d3"},
            {"op": "add", "type": "open", "text": "new line", "pin": True},
        ],
        "2026-11-04",
    )
    out = memory.render(mem)
    assert "- [o4!] 2026-11-01 · pinned open line\n" in out and "- [d3!] 2026-11-04 · pinned decision" in out, (
        "a pinned line is locked against a model update; a touch still dates it"
    )
    assert "- [o7] 2026-11-04 · new line" in out, "a model op never pins"
    plain = "# Memory: r\n\n## Open work\n- [o1] 2026-11-01 · a line with no pin\n"
    assert memory.render(memory.parse(plain)) == plain and "pin" not in memory.parse(plain)["facts"][0]


def test_expiry_and_cap():
    mem = memory.empty("r")
    mem["facts"] = [
        {"id": "o1", "type": "open", "date": "2026-10-01", "text": "stale"},
        {"id": "o2", "type": "open", "date": "2026-10-20", "text": "fresh"},
    ]
    memory.expire(mem, "2026-11-05")
    assert [f["id"] for f in mem["facts"]] == ["o2"]
    flat = [
        {"id": f"{t[0]}{i}", "type": t, "date": "2026-01-01", "text": t}
        for i, t in enumerate(["decision", "gotcha"] * 30)
    ]  # in memory.md itself, older than any open fact
    mem["facts"] = flat + [
        {"id": f"o{i}", "type": "open", "date": f"2026-10-{15 + i % 15:02d}", "text": "o"} for i in range(100, 160)
    ]
    memory.expire(mem, "2026-11-05")
    assert [f for f in mem["facts"] if f["type"] != "open"] == flat, (
        "decisions and gotchas in memory.md are never evicted by the cap"
    )
    opens = [f for f in mem["facts"] if f["type"] == "open"]
    assert len(opens) == memory.MAX_OPEN == 40 and min(f["date"] for f in opens) >= "2026-10-17", (
        "the oldest-touched go"
    )
    assert memory.render(mem).count("- [o") == memory.MAX_OPEN


def test_a_fact_is_never_cut_mid_sentence():
    """A plain cut at 30 words can end a fact mid-sentence, before its fix: a fact ends where a sentence does."""
    two = (
        "The plugin suite once failed on a flaky test and passed when re-run alone. "
        + "Pipe the output to a log " * 8
        + "now."
    )
    assert (
        memory.clip_words(two, 30, True) == "The plugin suite once failed on a flaky test and passed when re-run alone."
    )
    run_on = "word " * 28 + "and the fix is to quote every path. Then more words follow here."
    assert (
        memory.clip_words(run_on, 30, True).endswith("quote every path.")
        and len(memory.clip_words(run_on, 30, True).split()) == 36
    )
    assert memory.clip_words("word " * 40, 30, True) == ("word " * 40).strip(), (
        "one sentence under 45 words is kept whole"
    )
    assert memory.clip_words("word " * 60, 30, True) == ("word " * 30).strip() + "…", (
        "an endless one is cut, and says so"
    )
    assert memory.clip_words("a b. " * 30, 30) == ("a b. " * 15).strip(), "session lines and rules keep the plain cut"
    mem = memory.empty("r")
    edits.apply_ops(mem, [{"op": "add", "type": "gotcha", "text": two}], "2026-11-05")
    assert mem["facts"][0]["text"].endswith("re-run alone.")


def test_open_work_says_who_owes_the_next_step():
    """An open line starts with You, Agent or Waiting (the model's `owner`); an update keeps it; the digest
    shows what waits on the user first and a line whose PR has merged last."""
    mem = memory.empty("r")
    ops = [
        {"op": "add", "type": "open", "text": "rerun the sweep", "owner": "agent"},
        {"op": "add", "type": "open", "text": "review and merge webapp PR #12", "owner": "you"},
        {"op": "add", "type": "open", "text": "Sam reconnects the extension", "owner": "waiting"},
        {"op": "add", "type": "open", "text": "You: pick a header", "owner": "you"},
        {"op": "add", "type": "open", "text": "an old line with nobody named"},
        {"op": "add", "type": "decision", "text": "use flock", "owner": "you"},
    ]
    assert edits.apply_ops(mem, ops, "2026-11-05") == (6, 0)
    got = [f["text"] for f in mem["facts"]]
    assert got == [
        "Agent: rerun the sweep",
        "You: review and merge webapp PR #12",
        "Waiting: Sam reconnects the extension",
        "You: pick a header",
        "an old line with nobody named",
        "use flock",
    ], got
    edits.apply_ops(
        mem,
        [
            {"op": "update", "id": "o2", "text": "merge webapp PR #12 after CI"},
            {"op": "update", "id": "o1", "text": "approve the sweep rerun", "owner": "you"},
        ],
        "2026-11-06",
    )
    assert [f["text"] for f in mem["facts"]][:2] == [
        "You: approve the sweep rerun",
        "You: merge webapp PR #12 after CI",
    ]
    status = lambda line: " (#12 merged 2026-11-06)" if "#12" in line else ""  # noqa: E731
    ctx = digest.render(mem, "/m/memory.md", 4000, status=status)["hookSpecificOutput"]["additionalContext"]
    todo = next(b for b in ctx.split("\n\n") if b.startswith("The user's to-dos: 3 open; 1 waiting")).split("\n")
    shown = [re.sub(r" \(\d+d\)", "", x)[2:] for x in todo[1:]]
    assert shown == [
        "You: approve the sweep rerun",
        "You: pick a header",
        "You: merge webapp PR #12 after CI (#12 merged 2026-11-06)",
        "Waiting: Sam reconnects the extension",
    ], shown
    assert [re.sub(r" \(\d+d\)", "", x) for x in section(ctx, digest.AGENT)] == ["- an old line with nobody named"]
    tight = digest.render(mem, "/m/memory.md", 580, status=status)["hookSpecificOutput"][
        "additionalContext"
    ]  # lead +60 chars
    assert "#12 after CI" not in tight and "- Merged or closed since: #12." in tight, tight


def test_a_fact_said_again_replaces_the_stored_one():
    """Duplicates are stopped at write time. Open work: a shared PR number or ticket key and a third of the
    words. Any fact: 70% of the shorter one's terms, 5 at least. Never a pinned line; never across types."""
    mem = memory.empty("r")
    edits.apply_ops(
        mem,
        [
            {
                "op": "add",
                "type": "open",
                "text": "Publications tab merged as webapp #1791; follow-up #1794 has the generic legend",
            },
            {"op": "add", "type": "open", "text": "Decide whether Sam classifies only likely founders"},
        ],
        "2026-11-01",
    )
    a, r = edits.apply_ops(
        mem,
        [
            {
                "op": "add",
                "type": "open",
                "text": "Publications follow-up webapp #1794 is merged; check the legend on prod",
            },
            {"op": "add", "type": "open", "text": "webapp #1794 needs a second reviewer"},
            {"op": "add", "type": "open", "text": "Rerun the tenure finding without interns"},
        ],
        "2026-11-03",
    )
    opens = [(f["id"], f["date"], f["text"]) for f in mem["facts"]]
    assert (
        (a, r) == (3, 0)
        and len(opens) == 4
        and opens[0] == ("o1", "2026-11-03", "Publications follow-up webapp #1794 is merged; check the legend on prod")
    ), opens
    page = memory.parse(
        "# auth\n\n## Decisions\n- [d5] 2026-11-01 · Lockfile under ~/.nellie uses flock, never a pid file, because stale pids survive a crash\n"
        "- [d6!] 2026-11-01 · Rate limiter fails open when Redis is unreachable and counts limiter_fail_open_total\n"
    )
    edits.apply_ops(
        page,
        [
            {
                "op": "add",
                "type": "decision",
                "text": "The lockfile under ~/.nellie uses flock and never a pid file: stale pids survive a crash",
            },
            {
                "op": "add",
                "type": "decision",
                "text": "Rate limiter fails open if Redis is unreachable; it counts limiter_fail_open_total",
            },
            {
                "op": "add",
                "type": "gotcha",
                "text": "Lockfile under ~/.nellie uses flock, never a pid file, because stale pids survive a crash",
            },
            {"op": "add", "type": "decision", "text": "Use flock"},
            {"op": "add", "type": "decision", "text": "use flock"},
        ],
        "2026-11-04",
        floor=6,
    )
    got = [(f["id"], f["text"][:24]) for f in page["facts"]]
    assert got == [
        ("d5", "The lockfile under ~/.ne"),
        ("d6", "Rate limiter fails open "),
        ("d7", "Rate limiter fails open "),
        ("g8", "Lockfile under ~/.nellie"),
        ("d9", "use flock"),
    ], ("a pin, another type and a short fact never merge; the same words do", got)


def test_open_work_closes_3_days_after_its_prs():
    """An open line goes 3 days after every PR it names has merged or closed, if nothing
    touched it since. A pin locks its wording and does not keep it. One PR still open, a touch after the close, or
    day 2: it stays."""
    md = (
        "# Memory: r\n\n## Open work\n- [o1] 2026-11-06 · You: merge webapp #11\n- [o2!] 2026-11-06 · You: merge webapp #12, my wording\n"
        "- [o3] 2026-11-06 · You: merge #11 and #13\n- [o4] 2026-11-08 · Agent: rerun the sweep now #11 is merged\n"
        "- [o5] 2026-11-06 · You: decide the header\n"
    )
    when = {"#11": "2026-11-07", "#12": "2026-11-07", "#13": None}

    def closed(text):
        refs = re.findall(r"#\d+", text)
        return max(when[x] for x in refs) if refs and all(when.get(x) for x in refs) else None

    early, late = memory.parse(md), memory.parse(md)
    memory.expire(early, "2026-11-09", closed)
    assert [f["id"] for f in early["facts"]] == ["o1", "o2", "o3", "o4", "o5"], "day 2: nothing goes yet"
    memory.expire(late, "2026-11-10", closed)
    assert [f["id"] for f in late["facts"]] == ["o3", "o4", "o5"], [f["id"] for f in late["facts"]]
    full = memory.empty("r")
    edits.apply_ops(
        full,
        [
            {"op": "add", "type": "open", "text": f"item number {i} #{i}" + (" merge #11" if i < 3 else "")}
            for i in range(100, 142)
        ],
        "2026-11-09",
    )
    when.update({f"#{i}": "2026-11-09" for i in range(100, 103)})
    memory.expire(full, "2026-11-09", closed)
    assert len(full["facts"]) == memory.MAX_OPEN and not any("merge #11" in f["text"] for f in full["facts"][:2]), (
        "at the cap, lines whose PRs have closed go before a line that is still work"
    )
    d = tempfile.mkdtemp()
    mp = os.path.join(d, "p", "memory.md")
    write(mp, md)
    write(disk.last_written_path(mp), md)
    assert distill.close_open(mp, closed, "2026-11-09") == 0 and open(mp).read() == md, (
        "nothing to close: the file is not written"
    )
    assert (
        distill.close_open(mp, closed, "2026-11-10") == 2
        and "[o1]" not in open(mp).read()
        and "[o3]" in open(mp).read()
    )
    assert distill.close_open(mp, closed, "2027-01-01") == 0 and "[o5]" in open(mp).read(), (
        "outside a distill only the closing rule runs: the 21-day rule waits for the project's next session"
    )
    assert not os.path.exists(os.path.join(d, "p", "forgotten.md")), "closing is not forgetting: no tombstone"
