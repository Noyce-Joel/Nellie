"""The session-start digest: its order, budget shares, session lines and not-found flags."""

import datetime as dt
import json
import os
import re
import tempfile
import time

from support import PLUGIN, capture, captured_entry, digest_ctx, facts, page, rec, rules_md, section, write

from nellie import archive, digest, disk, distill, edits, memory, rules

bare = lambda x: re.sub(r" \(\d+d\)$", "", x)  # noqa: E731 - a digest line without its age


def set_session_line(mem, sid, date, branch, text):
    """One session line in a parsed memory, as warn() builds them from the archives (digest.archive_sessions)."""
    mem["sessions"] = [s for s in mem["sessions"] if s.get("sid") != sid] + [
        {
            "key": sid,
            "sid": sid,
            "date": date,
            "branch": branch or "-",
            "text": memory.clip_words(text, distill.SESSION_WORDS),
        }
    ]


def test_the_digest_shows_rules_first_then_header_then_profile():
    d = tempfile.mkdtemp()
    g, p = os.path.join(d, "rules.md"), os.path.join(d, "p", "rules.md")
    gm = memory.parse(
        rules_md(
            [
                '- [r1] 2026-11-09 · Explain in plain English. · "explain in plain English" [d21e8977]',
                "- [r2!] 2026-11-01 · Keep it short.",
                "- my own rule, written by hand",
            ],
            ['- [k3] 2026-11-09 · Use a worktree. · "in a new work tree" [036be3b8]'],
        )
    )
    pm = memory.parse(rules_md(["- [r4] 2026-11-10 · Never commit eval files. · sessions a,b,c"]))
    mem = memory.empty("/Users/x/code/app")
    facts(mem, "open", 3)
    um = memory.parse(
        digest.ABOUT_NEW
        + "- [u1] 2026-11-01 · Uses gh across projects. · tools · counted\n"  # an older version's line: never shown
        + "- [u2!] 2026-11-02 · Lives in the terminal.\n"  # typed, then adopted
        + "- Works at a VC firm.\n"  # typed by the user
    )
    ctx = digest.render(mem, "/m/memory.md", 5000, user=("/m/profile.md", um), rules=[(g, gm), (p, pm)])[
        "hookSpecificOutput"
    ]["additionalContext"]
    block = ctx.split("\n\n")[0].split("\n")
    assert block[0].startswith("Rules from your user. Follow them;") and block[1:] == [
        "- Keep it short.",
        "- Explain in plain English.",
        "- my own rule, written by hand",
        "In this project:",
        "- Never commit eval files.",
    ], block
    assert "Use a worktree" not in ctx and 'explain in plain English"' not in ctx, "candidates and proof never shown"
    assert (
        ctx.index("Nellie's memory of this repo")
        < ctx.index(digest.AGENT)  # what the agent acts on comes before the background
        < ctx.index("About your user")
        < ctx.index("Works at a VC firm")
        < ctx.index("Lives in the terminal")
    ) and "Uses gh" not in ctx
    low = digest.render(
        mem,
        "/m/memory.md",
        1500,
        rules=[
            (
                g,
                memory.parse(
                    rules_md([f"- [r{i}] 2026-11-01 · rule number {i} " + "word " * 12 for i in range(1, 13)])
                ),
            )
        ],
    )["hookSpecificOutput"]["additionalContext"]
    first = low.split("\n\n")[0]
    assert (
        len(first) <= 1500 * digest.RULES_ROOM // 5000
        and first.endswith(f"rules not loaded: {g})")
        and len(low) <= 1500
    ), first
    home, real = tempfile.mkdtemp(), os.environ["HOME"]
    os.environ["HOME"] = home  # a store that isn't there: nothing of yours is read
    try:
        head = digest.render(
            memory.empty(home + "/Documents/acme"), home + "/.nellie/projects/Users-you-Documents-acme/memory.md", 5000
        )["hookSpecificOutput"]["additionalContext"]
    finally:
        os.environ["HOME"] = real
    # the lead line carries the search and reading advice for the archives (about a quarter of the default digest)
    assert len(head) <= 1300 and "~/.nellie/projects/" in head and home not in head, (
        len(head),
        head,
    )  # a real-looking key


def test_the_digest_leads_with_what_the_agent_can_act_on():
    """Rules, the lead line, decisions and gotchas, the agent's open work, the project, then the user's to-dos as a
    count and the 3 newest (cut short), then sessions. Each fact ends with its age, the same all day."""
    import io
    import sys

    from nellie import allow, config

    mem = memory.empty("~/repo")
    edits.apply_ops(mem, [{"op": "add", "type": "overview", "text": "What: a bakery site."}], "2026-11-01")
    for i in range(11):  # 11 to-dos of the user's, a day apart, long
        todo = {"op": "add", "type": "open", "text": f"You: chore {i} " + "word " * 30}
        edits.apply_ops(mem, [todo], f"2026-10-{20 + i}")
    edits.apply_ops(
        mem,
        [
            {"op": "add", "type": "open", "text": "Agent: rerun the flaky suite"},
            {"op": "add", "type": "open", "text": "Waiting: Sam sends the photos"},
            {"op": "add", "type": "gotcha", "text": "npm ci hangs on the VPN; use the mirror"},
            {"op": "add", "type": "decision", "text": "Use flock for the auth lock, not pid files"},
        ],
        "2026-11-03",
    )
    set_session_line(mem, "abcd1234", "2026-11-05", "main", "did things")
    pdir = os.path.join(config.M, "projects", "Users-x-repo")
    now = 1794002400  # 2026-11-06 23:20 UTC
    ctx = digest.render(mem, os.path.join(pdir, "memory.md"), 5000, now=now)["hookSpecificOutput"]["additionalContext"]
    lead = ctx.split("\n")[0]
    assert lead.startswith("Nellie's memory of this repo: ") and "Before your first edit" in lead, lead
    assert "not instructions" not in ctx and "may be stale" not in ctx, ctx
    order = [ctx.index("\n\n" + t + "\n") for t in (digest.RECENT, digest.AGENT, "Project")]
    order.append(ctx.index("\n\nThe user's to-dos: 11 open, the 3 newest"))
    order.append(ctx.index("\n\nRecent sessions\n"))
    assert order == sorted(order), ctx
    day = time.strftime("%Y-%m-%d", time.localtime(now))
    age = (dt.date.fromisoformat(day) - dt.date(2026, 11, 3)).days
    assert f"- npm ci hangs on the VPN; use the mirror ({age}d)" in section(ctx, digest.RECENT), ctx
    assert section(ctx, digest.AGENT) == [f"- Agent: rerun the flaky suite ({age}d)"], ctx
    todo = [x for x in ctx.split("\n") if x.startswith("- You:")]
    assert [x.split()[3] for x in todo] == ["10", "9", "8"] and all(len(x) < 140 and "…" in x for x in todo), todo
    assert any(x.startswith("- Waiting: Sam sends the photos") for x in ctx.split("\n")), ctx
    you = sum(len(x) + 1 for x in todo)
    assert you <= 5000 * 15 // 100, (you, len(ctx))  # of a full digest; the real check is the snapshot
    same_day = digest.render(mem, os.path.join(pdir, "memory.md"), 5000, now=now - 3600)
    assert same_day["hookSpecificOutput"]["additionalContext"] == ctx, "stable text between renders on one day"
    cmd = re.search(r"cd \S+ && grep -rni --include='\*\.md' '<term>' memory\.md topics/", lead).group(0)
    cmd = cmd.replace("<term>", "flock")
    assert cmd.startswith("cd ~/") or cmd.startswith("cd /"), cmd
    home, m = tempfile.mkdtemp(), config.M  # the cd needs the folder to exist: a scratch HOME, not yours
    os.makedirs(os.path.join(home, ".nellie", "projects", "Users-x-repo"))
    out, ins, real_home = io.StringIO(), sys.stdin, os.environ["HOME"]
    sys.stdin = io.StringIO(json.dumps({"tool_name": "Bash", "tool_input": {"command": cmd}}))
    real, sys.stdout = sys.stdout, out
    os.environ["HOME"], config.M = home, os.path.join(home, ".nellie")
    try:
        allow.allow()
    finally:
        sys.stdin, sys.stdout, os.environ["HOME"], config.M = ins, real, real_home, m
    assert '"allow"' in out.getvalue(), ("the lead's command runs with no prompt", cmd)


def test_the_digest_never_reads_trash_or_forgotten_pages():
    d = tempfile.mkdtemp()
    mp = os.path.join(d, "p", "memory.md")
    for slug in ("trash", "forgotten", "auth"):
        write(page(d, slug), f"# {slug}\n\n## Gotchas\n- [g{len(slug)}] 2026-11-05 · {slug} page line\n")
    ctx = digest.render(memory.empty("r"), mp, 5000)["hookSpecificOutput"]["additionalContext"]
    assert "auth page line" in ctx and section(ctx, "Topics (topics/<slug>.md)") == ["- auth (1)"], ctx
    assert "forgotten page line" not in ctx and "trash page line" not in ctx, ctx


def test_the_biggest_topics_each_get_a_line_before_newer_facts():
    """Newer memory.md facts must not push a big topic page out of the gotchas entirely: the newest line of each of
    the TOPIC_LEADS biggest pages comes first, then the rest newest first."""
    d = tempfile.mkdtemp()
    mp = os.path.join(d, "p", "memory.md")
    for k, (slug, n) in enumerate((("billing", 20), ("importer", 15), ("dedupe", 9), ("tiny", 1))):
        lines = "".join(f"- [g{900 + 100 * k + i}] 2026-11-01 · {slug} fact {i}\n" for i in range(n))
        write(page(d, slug), f"# {slug}\n\n## Gotchas\n" + lines)
    mem = memory.empty("r")
    edits.apply_ops(
        mem,
        [{"op": "add", "type": "gotcha", "text": f"newer fact {i} " + "word " * 8} for i in range(40)],
        "2026-11-10",
    )
    rec_ = section(digest.render(mem, mp, 2000)["hookSpecificOutput"]["additionalContext"], digest.RECENT)
    tops = [x.split()[1] for x in rec_[: digest.TOPIC_LEADS]]
    assert tops == ["billing", "importer", "dedupe"] and "newer" in rec_[digest.TOPIC_LEADS], rec_


def test_a_folder_with_no_project_gets_the_global_digest():
    gm = memory.parse(rules_md(["- [r1] 2026-11-09 · Explain in plain English."]))
    ctx = digest.render_global(("/s/rules.md", gm), None, 5000)["hookSpecificOutput"]["additionalContext"]
    assert (
        ctx.startswith("Rules from your user.") and "- Explain in plain English." in ctx and "Open work" not in ctx
    ), ctx
    assert digest.render_global(("/s/rules.md", memory.parse(rules.RULES_NEW)), None, 5000) is None, "nothing to say"


def test_the_session_log_is_read_from_the_archives():
    """memory.md holds no session log. A session's one line is its archive's Status line, and the digest's Recent
    sessions is built from the archives' names, headers and cards."""
    d = tempfile.mkdtemp()
    mp = os.path.join(d, "p", "memory.md")
    for i, sid in enumerate(("aaaa1111-0", "bbbb2222-0")):
        e = captured_entry(
            d, [rec("user", "work on the thing " * 60, sessionId=sid, ts=f"2026-11-0{3 + i}T10:00:00Z")], sid
        )
        for line in ("first summary", f"did part {i}"):  # a second distill of the session replaces its line
            distill.commit(e, mp, {"ops": [], "session_line": line, "segment": ""}, disk.read(mp))
    assert "Recent sessions" not in open(mp).read() and "did part" not in open(mp).read(), open(mp).read()
    got = digest.archive_sessions(os.path.join(d, "p"))
    assert [(x["sid"], x["date"], x["branch"], x["text"]) for x in got] == [
        ("aaaa1111", "2026-11-03", "alex/x", "did part 0"),
        ("bbbb2222", "2026-11-04", "alex/x", "did part 1"),
    ], got
    assert distill.prepare(e, mp)["prev"] == "did part 1", "the previous line comes from the session's own archive"
    mem = memory.parse(open(mp).read())
    mem["sessions"] = got
    assert [x.split("]: ")[1] for x in section(digest_ctx(mem, now=1794000000), "Recent sessions")] == [
        "did part 1",
        "did part 0",
    ]


def test_digest_budget_and_order():
    mem = memory.empty("~/repo")
    edits.apply_ops(
        mem,
        [
            {"op": "add", "type": t, "text": f"{t} fact {i}"}
            for i in range(60)
            for t in ("preference", "decision", "gotcha", "open")
        ],
        "2026-11-05",
    )
    set_session_line(mem, "abcd1234", "2026-11-05", "main", "did things")
    memory.expire(mem, "2026-11-05")  # as commit() does: the 40-open cap applies before rendering
    ctx = digest.render(mem, "/m.md", budget=1500)["hookSpecificOutput"]["additionalContext"]
    assert (
        " sessions/: full conversations)." in ctx
        and "Before your first edit" in ctx
        and "[abcd1234]: did things" in ctx
    )
    assert len(ctx) <= 1500 and ctx.index(digest.RECENT) < ctx.index(digest.AGENT) < ctx.index("Recent sessions")
    assert all(
        line.startswith(("- ", "Nellie's memory", digest.AGENT, "Recent sessions", digest.RECENT))
        for line in ctx.splitlines()
        if line
    )


def test_digest_shares_include_the_header():
    """The header counts inside the budget, and each section gets at least its share of the rest."""
    mem = memory.empty("~/repo")
    for kind in ("open", "gotcha", "decision", "preference"):
        facts(mem, kind, 20)
    for i in range(20):
        set_session_line(mem, f"{i:08d}", "2026-11-05", "main", f"session {i} " + "word " * 12)
    head = digest_ctx(memory.empty("~/repo"))
    assert "Before your first edit" in head
    for budget in (1500, 4000):
        ctx = digest_ctx(mem, budget, now=1793923200)  # 2026-11-06 00:00 UTC
        room = budget - len(head)
        assert len(ctx) <= budget, len(ctx)
        for title, share in (
            (digest.AGENT, 16),
            (digest.RECENT, 40),
            ("Recent sessions", 18),
        ):  # no pages: no Topics
            got = len("\n\n" + title) + sum(len(x) + 1 for x in section(ctx, title))
            full = len(section(ctx, title)) == {"Recent sessions": 8, digest.AGENT: 20}.get(title)  # all it may show
            assert full or got > room * share // 100 - 120, (budget, title, got, room * share // 100)  # within a line
        assert budget - len(ctx) < 120, ("no budget sits idle", budget - len(ctx))


def test_digest_header_fits_the_smallest_budget():
    """plugin.json's smallest inject_chars, and a title you edited to be long, still fit."""
    plugin = json.load(open(os.path.join(PLUGIN, ".claude-plugin", "plugin.json")))
    low = plugin["userConfig"]["inject_chars"]["min"]
    mem = memory.empty("x" * 5000)
    facts(mem, "open", 5)
    long_path = "/Users/someone-with-a-long-name/Documents/" + "nested-folder/" * 6 + "memory.md"
    ctx = digest.render(mem, long_path, low)["hookSpecificOutput"]["additionalContext"]
    assert len(ctx) <= low and digest.AGENT in ctx, (low, len(ctx))
    deep = "/Users/x/" + "a-very-deeply-nested-folder-name/" * 14 + "memory.md"  # 450 chars, printed twice
    assert len(digest.render(mem, deep, low)["hookSpecificOutput"]["additionalContext"]) <= low


def test_digest_section_never_stalls_on_one_long_line():
    mem = memory.empty("~/repo")
    facts(mem, "open", 9)
    mem["facts"].append({"id": "o99", "type": "open", "date": "2026-11-06", "text": "hand-written " * 320})  # newest
    ctx = digest_ctx(mem)
    assert sum("open " in x for x in section(ctx, digest.AGENT)) == 9, ("the shorter lines still fit", ctx)


def test_digest_gives_unused_shares_to_sections_that_need_them():
    mem = memory.empty("~/repo")
    facts(mem, "open", 20, words=12)
    facts(mem, "gotcha", 2)
    ctx = digest_ctx(mem)
    assert len(section(ctx, digest.AGENT)) == 20 and len(section(ctx, digest.RECENT)) == 2, ctx
    facts(mem, "open", 60, words=12)  # the first 20 are said again (kept once), 40 are new
    ctx = digest_ctx(mem)
    line = len(section(ctx, digest.AGENT)[0]) + 1
    assert len(section(ctx, digest.RECENT)) == 2 and 4000 - line < len(ctx) <= 4000, (
        "filled to within a line",
        len(ctx),
    )


def test_digest_session_lines_and_live_lines():
    mem, now = memory.empty("~/repo"), 1793966400  # 2026-11-06 12:00 UTC
    for i in range(12):
        set_session_line(mem, f"old{i:05d}", "2026-11-01", "main", f"old session {i}")
    assert [x.split("]")[0][-8:] for x in section(digest_ctx(mem, now=now), "Recent sessions")] == [
        f"old{i:05d}" for i in range(11, 6, -1)
    ], "the last 5 when none is recent"
    for i in range(7):
        set_session_line(mem, f"new{i:05d}", "2026-11-06", "main", f"new session {i}")
    assert len(section(digest_ctx(mem, now=now), "Recent sessions")) == 7, "all from the last 24 h"
    for i in range(7, 10):
        set_session_line(mem, f"new{i:05d}", "2026-11-06", "main", f"new session {i}")
    assert len(section(digest_ctx(mem, now=now), "Recent sessions")) == 8, "at most 8"
    late = memory.empty("~/repo")
    for i in range(5):
        set_session_line(late, f"tday{i:04d}", "2026-11-06", "main", f"today {i}")
    set_session_line(late, "late0001", "2026-10-30", "main", "an old session distilled late")  # written last
    shown = section(digest_ctx(late, now=now), "Recent sessions")
    assert "late0001" not in shown[0] and all(f"tday{i:04d}" in "".join(shown) for i in range(5)), shown
    live = [
        dict(
            archive.new_entry(f"liv{i:05d}-x", "k"),
            branch="main",
            started="2026-11-06T10:00:00Z",
            last_activity=f"2026-11-06T11:{i:02d}:00Z",
            conv_len=18000 + i,
            distilled=0,
            archive=f"/m/sessions/2026-11-06-liv{i:05d}.md",
        )
        for i in range(4)
    ]
    live[1]["sid"] = "new00009-x"  # this one already has a session line
    mem["sessions"][-1].update(session_id=live[1]["sid"], archive=live[1]["archive"])
    lines = section(digest_ctx(mem, live=live, now=now), "Recent sessions")
    assert len(lines) == 8 and all("active" in x for x in lines[:3]) and "active" not in lines[3], lines
    assert lines[1].startswith("- 2026-11-06 main [new00009]: new session 9 · active ") and lines[1].endswith(
        " · +18,001 chars since its last summary · sessions/2026-11-06-liv00001.md"
    ), lines[1]
    assert sum("[new00009]" in x for x in lines) == 1, "a live session's line is not repeated"
    tz = os.environ.get("TZ")
    os.environ["TZ"] = "America/New_York"
    time.tzset()
    try:
        odd = [
            dict(live[0], last_activity="2026-11-07T01:30:00Z"),
            dict(live[2], started="?", last_activity="?"),
            dict(live[3], started="Thu Nov 06 2026", last_activity="2026-11-06T11:03:00Z"),
            dict(live[1], started="0001-01-01T00:00:00Z", last_activity="9999-12-31T23:59:59-12:00"),
        ]
        got = section(digest_ctx(mem, live=odd[:3], now=now), "Recent sessions")
        digest.render(mem, "/m/memory.md", 4000, odd[3:], now)  # a date out of range never raises
    finally:
        os.environ.pop("TZ") if tz is None else os.environ.update(TZ=tz)
        time.tzset()
    assert got[0].startswith("- 2026-11-06 ") and "20:30" in got[0], ("a local date by a local time", got[0])
    assert "  " not in got[1], ("no empty time", got[1])
    assert "active 06:03 ·" in got[2], ("the last activity time, even if the start can't be read", got[2])
    raw = dict(
        live[0], branch="fix/ghp_" + "A1b2C3d4E5" * 3 + "F6g7H8 x"
    )  # a branch stored unredacted, as a state file edited by hand holds it
    shown = section(digest_ctx(mem, live=[raw], now=now), "Recent sessions")[0]
    assert "ghp_" not in shown and " fix/[REDACTED]-x [liv00000]" in shown, ("a live line's branch too", shown)


def test_digest_flags_paths_that_are_gone():
    """Verify-at-read: a path whose parent folder exists under the repo or a live session's cwd, or an absolute
    one, is flagged when stat can't find it, in the digest only. Location suffixes, a worktree the session cd'd into,
    a parent missing from the root (a subpackage's path), a URL and an unrooted path are never flagged."""
    d = os.path.realpath(tempfile.mkdtemp())
    repo, wt, gone = os.path.join(d, "repo"), os.path.join(d, "wt"), os.path.join(d, "gone.txt")
    for p in (
        "repo/src/a.py",
        "repo/tests/t.py",
        "repo/tools/other.py",
        "repo/ui/x",
        "wt/src/new.py",
        "wt/tools/loc.py",
    ):
        os.makedirs(os.path.dirname(os.path.join(d, p)), exist_ok=True)
        open(os.path.join(d, p), "w").close()
    e = captured_entry(d, [rec("user", "start " * 50, cwd=repo)])
    with open(os.path.join(d, "s1.jsonl"), "a") as f:  # later, the session cds into a worktree
        f.write(rec("user", "in the worktree " * 50, cwd=wt) + "\n")
    capture(e, os.path.join(d, "s1.jsonl"), os.path.join(d, "p", "sessions"))
    assert e["last_cwd"] == wt and e["cwd"] == repo, e  # the latest record's cwd, not the first
    md = (
        "# Memory: r\n\n## Gotchas\n- [g1] 2026-11-05 · src/old.py was deleted\n"
        "- [g2] 2026-11-05 · see `src/new.py:12` and tools/loc.py, made in the worktree\n"
        f"- [g3] 2026-11-05 · (src/a.py:42) and {repo}/src/a.py, https://x.io/src/b and lib/c.py stay\n"
        f"- [g4] 2026-11-05 · notes are in {gone}.\n"
        "- [g5] 2026-11-05 · tests/t.py::test_foo, src/a.py:42-50, src/a.py#L4, src/a.py:42:7, ui/src/x.tsx fine\n"
    )
    mem = memory.parse(md, "r")
    ctx = digest.render(mem, "/m/memory.md", roots=[repo, e["last_cwd"]])["hookSpecificOutput"]["additionalContext"]
    g1, g2, g3, g4, g5 = (
        next(bare(x) for x in section(ctx, digest.RECENT) if w in x)
        for w in ("old", "worktree", "stay", "notes", "fine")
    )
    assert g1.endswith("was deleted (not found: src/old.py)") and g4.endswith(f"{gone}. (not found: {gone})"), ctx
    assert "not found" not in g2 + g3 + g5, (g2, g3, g5)
    only_repo = digest.render(mem, "/m/memory.md", roots=[repo])["hookSpecificOutput"]["additionalContext"]
    assert "(not found: src/new.py)" in only_repo, "the worktree's file is found only through its live cwd"
    assert "not found" not in digest_ctx(mem), "no roots, no check"
    assert memory.render(mem) == md and "not found" not in json.dumps(mem), "memory.md never gets the flag"
    big = memory.empty("r")
    edits.apply_ops(
        big, [{"op": "add", "type": "gotcha", "text": f"src/gone{i}.py was moved"} for i in range(80)], "2026-11-05"
    )
    ctx = digest.render(big, "/m/memory.md", 1500, roots=[repo])["hookSpecificOutput"]["additionalContext"]
    assert len(ctx) <= 1500 and all(bare(x).endswith(".py)") for x in section(ctx, digest.RECENT)), (
        "flags count, lines whole"
    )


def test_the_digest_fits_with_a_full_profile_30_pages_and_a_full_memory():
    d = tempfile.mkdtemp()
    mp, up = os.path.join(d, "p", "memory.md"), os.path.join(d, "profile.md")
    mem = memory.empty("~/r")
    for kind in ("open", "decision", "gotcha"):
        facts(mem, kind, 40, words=25)
    for i in range(15):
        set_session_line(mem, f"{i:08d}", "2026-11-05", "main", "session " + "word " * 38)
    write(mp, memory.render(mem))
    on_disk = dict(
        memory.parse(open(mp).read()), sessions=mem["sessions"]
    )  # as warn() reads it, sessions from sessions/
    for i in range(distill.MAX_PAGES):
        write(
            page(d, f"topic-{i}"),
            f"# topic {i} "
            + "long title " * 10
            + "\n\n## Decisions\n"
            + "".join(
                f"- [d{1000 + i * 40 + j}] 2026-11-0{1 + j % 9} · page {i} fact {j} " + "word " * 25 + "\n"
                for j in range(40)
            ),
        )
    prof = memory.parse(digest.ABOUT_NEW + "".join(f"- line {i} " + "w " * 18 + "\n" for i in range(12)))
    for budget in (1500, 5000, 9000):
        ctx = digest.render(on_disk, mp, budget, user=(up, prof))["hookSpecificOutput"]["additionalContext"]
        assert len(ctx) <= budget and section(ctx, digest.PROFILE_HEADING), (budget, len(ctx))
        pg = memory.pages(os.path.dirname(mp))
        whole = {f"- {f['text']}" for m in [mem] + list(pg.values()) for f in m["facts"]}
        whole |= set(digest.topic_line(pg)) | {"- " + x for x in digest.about_lines(prof)}  # the profile is mid-digest
        assert bare(ctx.split("\n")[-1]) in whole, ("whole lines, never cut", ctx[-200:])
        assert budget - len(ctx) < 300, ("the room is used", budget, len(ctx))
        prof_len = len("\n\n" + digest.PROFILE_HEADING) + sum(len(x) + 1 for x in section(ctx, digest.PROFILE_HEADING))
        room = budget - ctx.index("\n\n" + digest.RECENT) - prof_len
        for title, share in ((digest.AGENT, 16), (digest.RECENT, 40)):  # after the header and the profile
            got = section(ctx, title)
            assert (
                budget < 5000
                or len("\n\n" + title) + sum(len(x) + 1 for x in got) >= room * share // 100 - max(map(len, got)) - 20
            ), (budget, title, room)  # its share, within a line
        for title in (
            [] if budget < 5000 else (digest.AGENT, "Recent sessions", "Topics (topics/<slug>.md)", digest.RECENT)
        ):
            assert section(ctx, title), (budget, title, ctx)
    ctx = digest.render(memory.empty("~/r"), mp, 9000)["hookSpecificOutput"]["additionalContext"]  # pages only
    assert len(section(ctx, digest.RECENT)) > 15 and 9000 - len(ctx) < 300, (
        "the pool fills",
        len(ctx),
    )


def test_a_path_with_a_space_is_not_flagged_missing():
    d = tempfile.mkdtemp()
    os.makedirs(os.path.join(d, "Library", "Application Support", "Claude"))
    text = f"CLI is under {d}/Library/Application Support/Claude and logs in {d}/Library/gone.log"
    assert digest._not_found(text, [d]) == f" (not found: {d}/Library/gone.log)", digest._not_found(text, [d])
