"""A distill end to end: prepare, the model call and commit, edits made meanwhile, and the overview lines."""

import glob
import json
import os
import stat
import tempfile

from support import (
    FAKE_KEY,
    capture,
    captured_entry,
    distill_answer,
    distill_step,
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

from nellie import archive, digest, disk, distill, edits, memory


def test_process_with_fake_claude():
    d = tempfile.mkdtemp()
    fake = fake_claude(
        d,
        {
            "ops": [{"op": "add", "type": "open", "text": "ship PR"}],
            "session_line": "built core",
            "segment": "Did: built core\nKeywords: core, library " + FAKE_KEY,
        },
    )
    tx = write_transcript(
        os.path.join(d, "t.jsonl"),
        [
            rec("user", "please " + "build the core library " * 40 + FAKE_KEY),
            rec("user", [{"type": "tool_result", "content": "pytest: 15 passed " + FAKE_KEY}]),
            rec("assistant", "ok", ts="2026-11-04T09:00:00Z"),
        ],
    )
    mp, lp = os.path.join(d, "p", "memory.md"), os.path.join(d, "ledger.tsv")
    off = process(tx, mp, "~/repo", lp, claude_bin=fake)
    assert off == os.path.getsize(tx)
    md = open(mp).read()
    assert "- [o1] 2026-11-03 · ship PR" in md and "built core" not in md, md
    assert "Status: built core" in open(glob.glob(os.path.join(d, "p", "sessions", "*.md"))[0]).read()
    assert (
        "[s1]: built core"
        in json.load(open(os.path.join(d, "p", "inject.json")))["hookSpecificOutput"]["additionalContext"]
    )
    sent = open(os.path.join(d, "stdin.0")).read()
    assert FAKE_KEY not in sent, "payload is redacted"
    assert "ship PR" in json.load(open(os.path.join(d, "p", "inject.json")))["hookSpecificOutput"]["additionalContext"]
    assert open(lp).read().count("\n") == 1
    arc = os.path.join(d, "p", "sessions", "2026-11-04-claude-s1.md")
    txt = open(arc).read()
    assert "## Card\nStatus: built core\n- " in txt and "\n  Did: built core\n  Keywords: core, library" in txt, txt
    assert FAKE_KEY not in txt and stat.S_IMODE(os.stat(arc).st_mode) == 0o600
    assert "R: pytest: 15 passed" in txt and "15 passed" not in sent, "tool output goes to the archive only"
    head = txt.splitlines()[0]
    assert head.startswith("# Session 2026-11-0") and "–2026-11-0" in head, head  # start and end, crossing midnight
    assert process(tx, mp, "~/repo", lp, claude_bin=fake, offset=off) == off  # nothing new: no call
    assert open(lp).read().count("\n") == 1
    with open(tx, "a") as f:  # resumed session: same file, a short new prompt
        f.write(rec("user", "one more thing", ts="2026-11-05T09:00:00Z") + "\n")
    process(tx, mp, "~/repo", lp, claude_bin=fake, offset=off)
    txt = open(arc).read()
    assert txt.splitlines()[0].split("–")[0] == head.split("–")[0], "resume keeps the start time"
    assert txt.count("Status: ") == 1 and txt.count("  Did: built core") == 2, "one status, one segment per distill"
    assert txt.index("build the core") < txt.index("one more thing")
    resumed = open(os.path.join(d, "stdin.1")).read()
    assert "U: one more thing" in resumed, "a short tail with a prompt is distilled"
    assert "build the core library" not in resumed, "text already distilled is not sent again"
    assert "[s1]" not in open(mp).read() and open(lp).read().count("\n") == 2, "the session's line is its archive's"
    assert os.listdir(os.path.dirname(arc)) == ["2026-11-04-claude-s1.md"]


def test_each_call_commits_and_a_retry_resumes_after_it():
    d = tempfile.mkdtemp()
    seg = {"ops": [{"op": "add", "type": "open", "text": "x"}], "session_line": "s", "segment": "Did: x"}
    first_ok = fake_claude(d, seg, fail_from=1)
    tx = write_transcript(os.path.join(d, "t.jsonl"), [rec("user", f"chunk{i} " + "word " * 800) for i in range(15)])
    mp, lp = os.path.join(d, "p", "memory.md"), os.path.join(d, "ledger.tsv")
    entry = {}
    try:
        process(tx, mp, "~/repo", lp, claude_bin=first_ok, entry=entry)
        raise AssertionError("the second call should fail")
    except RuntimeError:
        pass
    assert "[o1]" in open(mp).read(), "the first call's ops are committed at once"
    assert 0 < entry["distilled"] < entry["conv_len"] and open(lp).read().count("\n") == 1
    d2 = tempfile.mkdtemp()
    ok = fake_claude(d2, seg)
    process(tx, mp, "~/repo", lp, claude_bin=ok, entry=entry)
    retry = open(os.path.join(d2, "stdin.0")).read()
    assert "chunk14" in retry and "chunk0 " not in retry, "the retry starts after the committed piece"
    assert entry["distilled"] == entry["conv_len"] and not os.path.exists(os.path.join(d2, "stdin.1"))


def test_commit_keeps_edits_made_during_the_call():
    d = tempfile.mkdtemp()
    e = captured_entry(d, [rec("user", "decide the lock " * 60)], "abcd1234-0000")
    mp = os.path.join(d, "p", "memory.md")
    os.makedirs(os.path.dirname(mp), exist_ok=True)
    before = (
        "# Memory: r\n\n## Decisions\n- [d1] 2026-11-01 · use flock\n\n## Gotchas\n- [g2] 2026-11-01 · npm test hangs\n"
        "- [g3] 2026-10-01 · old gotcha\n\n## Recent sessions\n"
    )
    with open(mp, "w") as f:
        f.write(before)
    with open(disk.last_written_path(mp), "w") as f:
        f.write(before)
    snapshot = open(mp).read()
    with open(mp, "w") as f:  # the user edits while the model runs
        f.write(
            before.replace("use flock", "use flock, not a pid file").replace("old gotcha", "old gotcha, still true")
        )
    out = {
        "ops": [
            {"op": "update", "id": "d1", "text": "use sqlite"},
            {"op": "delete", "id": "g2"},
            {"op": "delete", "id": "g3"},
        ],
        "session_line": "chose the lock",
        "segment": "Decided: lock",
    }
    distill.commit(e, mp, out, snapshot)
    md = open(mp).read()
    assert "use flock, not a pid file" in md and "use sqlite" not in md, (
        "an op on a fact edited during the call is dropped"
    )
    assert "npm test hangs" not in md, "ops on unchanged facts still apply"
    assert "old gotcha, still true" in md, "the edited fact survives a delete op"
    assert "[g3!] 2026-11-03 · old gotcha, still true" in md and "[d1!] 2026-11-03 · use flock, not a pid file" in md, (
        "a hand-edited fact counts as touched, and is pinned"
    )
    assert "chose the lock" not in md and "Status: chose the lock" in open(e["archive"]).read(), (
        "the line is the archive's"
    )


def test_a_hand_edit_never_backdates_a_fact():
    d = tempfile.mkdtemp()
    old_session = captured_entry(d, [rec("user", "catching up an old idle session " * 30, ts="2026-10-01T10:00:00Z")])
    mp = os.path.join(d, "p", "memory.md")
    os.makedirs(os.path.dirname(mp), exist_ok=True)
    md = "# Memory: r\n\n## Open work\n- [o1] 2026-11-05 · ship it\n\n## Recent sessions\n"
    for path in (mp, disk.last_written_path(mp)):
        with open(path, "w") as f:
            f.write(md)
    with open(mp, "w") as f:
        f.write(md.replace("ship it", "ship it on Friday"))
    distill.commit(
        old_session,
        mp,
        {"ops": [{"op": "touch", "id": "o1"}], "session_line": "caught up", "segment": ""},
        open(mp).read(),
    )
    assert "- [o1!] 2026-11-05 · ship it on Friday" in open(mp).read(), "a fact's date never moves backwards"


def test_previous_session_line_is_redacted_before_sending():
    d = tempfile.mkdtemp()
    e = captured_entry(d, [rec("user", "more work " * 80, sessionId="abcd1234-0000")], "abcd1234-0000")
    mp = os.path.join(d, "p", "memory.md")
    with open(mp, "w") as f:
        f.write("# Memory: r\n")
    write(
        e["archive"],
        open(e["archive"]).read().replace(archive.CARD_H, archive.CARD_H + f"Status: used {FAKE_KEY} by hand\n"),
    )
    fake = fake_claude(d, {"ops": [], "session_line": "s", "segment": ""})
    distill_step(e, mp, fake)
    sent = open(os.path.join(d, "stdin.0")).read()
    assert "<previous_session_line>used [REDACTED]" in sent and FAKE_KEY not in sent, sent[:400]


def test_a_memory_save_during_the_archive_rewrite_is_kept():
    d = tempfile.mkdtemp()
    e = captured_entry(d, [rec("user", "decide the lock " * 60)], "abcd1234-0000")
    mp = os.path.join(d, "memory.md")
    md = "# Memory: r\n\n## Decisions\n- [d1] 2026-11-01 · use flock\n\n## Recent sessions\n"
    for p in (mp, disk.last_written_path(mp)):
        with open(p, "w") as f:
            f.write(md)
    real = disk.atomic_write

    def save_meanwhile(path, text):  # you save memory.md while Nellie rewrites a big archive
        real(path, text)
        if path == e["archive"]:
            with open(mp, "w") as f:
                f.write(md.replace("use flock", "use flock, not a pid file"))

    disk.atomic_write = save_meanwhile
    try:
        distill.commit(e, mp, {"ops": [], "session_line": "chose the lock", "segment": "Decided: lock"}, md)
    finally:
        disk.atomic_write = real
    assert "use flock, not a pid file" in open(mp).read(), open(mp).read()


def test_a_failed_memory_write_leaves_the_batch_redoable():
    """The archive first, memory.md last."""
    d = tempfile.mkdtemp()
    e = profile_session(d)
    mp = os.path.join(d, "p", "memory.md")
    out = {"ops": [{"op": "add", "type": "open", "text": "split the PR"}], "session_line": "s", "segment": "Did: x"}
    real, order = disk.atomic_write, []

    def failing(path, text):
        order.append(path)
        if path == mp:
            raise OSError("disk full")
        real(path, text)

    disk.atomic_write = failing
    try:
        distill.commit(e, mp, out, "", None, "~/r")
        raise AssertionError("memory.md's write should fail")
    except OSError:
        pass
    finally:
        disk.atomic_write = real
    assert order == [e["archive"], mp], order
    assert not os.path.exists(mp) and e["distilled"] == 0
    distill.commit(e, mp, out, "", None, "~/r")  # the batch, redone
    assert texts(mp) == ["split the PR"], "nothing lost or doubled"
    assert e["distilled"] == e["conv_len"]


def test_hand_written_card_and_session_lines_survive_two_distills():
    """Hand-written card and session lines are kept through two distills."""
    d = tempfile.mkdtemp()
    e = captured_entry(d, [rec("user", "first part " * 60)], "abcd1234-0000")
    mp = os.path.join(d, "p", "memory.md")
    write(mp, "# Memory: r\n\n## Recent sessions\n- 2026-11-01 main · my own untagged note\n")
    arc = open(e["archive"]).read()
    write(e["archive"], arc.replace(archive.CARD_H, archive.CARD_H + "my hand-written card line\n"))
    distill_answer(e, mp, [], "Did: first")
    with open(os.path.join(d, "s1.jsonl"), "a") as f:
        f.write(rec("user", "second part " * 60, sessionId="abcd1234-0000") + "\n")
    capture(e, os.path.join(d, "s1.jsonl"), os.path.join(d, "p", "sessions"))
    distill_answer(e, mp, [], "Did: second")
    card = archive.split_archive(open(e["archive"]).read())[1]
    assert "my hand-written card line" in card and card.count("  Did: ") == 2, card
    assert "- 2026-11-01 main · my own untagged note\n" in open(mp).read(), open(mp).read()


def test_the_distill_sees_what_github_says_and_never_stores_it():
    d = tempfile.mkdtemp()
    e = captured_entry(d, [rec("user", "carry on with the review " * 30)], "abcd1234-0000")
    mp = os.path.join(d, "p", "memory.md")
    md = "# Memory: r\n\n## Overview\n\n## Open work\n- [o1] 2026-11-01 · You: merge webapp PR #12\n- [o2] 2026-11-01 · Agent: rerun\n"
    write(mp, md)
    status = lambda line: " (#12 merged 2026-11-02)" if "#12" in line else ""  # noqa: E731
    prep = distill.prepare(e, mp, "~/r", status=status)
    assert (
        prep["snap_md"] == md
        and "- [o1] 2026-11-01 · You: merge webapp PR #12 (#12 merged 2026-11-02)\n" in prep["shown_md"]
    )
    fake = fake_claude(
        d,
        {
            "ops": [{"op": "update", "id": "o1", "text": "PR #12 (#12 merged 2026-11-02) is in; deploy it"}],
            "session_line": "s",
            "segment": "",
        },
    )
    out, _ = distill.call(prep, fake)
    assert "(#12 merged 2026-11-02)" in open(os.path.join(d, "stdin.0")).read(), "the model's view carries the note"
    assert distill.commit(e, mp, out, prep["snap_md"], prep["pending"], "~/r", prep["pages"]) == (1, 0), (
        "the guard is the file's text"
    )
    assert "- [o1] 2026-11-03 · You: PR #12 is in; deploy it\n" in open(mp).read(), open(mp).read()


def test_the_overview_shows_what_you_typed_and_the_what_line_only():
    """An older version wrote Test, Repo and Docs lines by code: they stay on disk and are never shown. A line you
    typed, one you pinned and the model's What line are."""
    mp = os.path.join(tempfile.mkdtemp(), "memory.md")
    md = (
        "# Memory: r\n\n## Overview\n- typed by me\n- [v1] 2026-11-03 · Test: pnpm test\n"
        "- [v2] 2026-11-03 · Repo: github.com/acme/site, default branch main.\n- [v3!] 2026-11-03 · Docs: see HACKING.md\n"
        "- [v4] 2026-11-03 · What: A bakery site.\n\n## Open work\n"
    )
    ctx = digest.render(memory.parse(md), mp, 4000)["hookSpecificOutput"]["additionalContext"]
    assert section(ctx, "Project") == ["- typed by me", "- Docs: see HACKING.md", "- What: A bakery site."], ctx


def test_what_the_project_is_is_asked_once():
    """The one overview line a model writes. It is asked for (repo facts in the input, `overview` in the schema)
    only while the overview has no What line and no line of yours; one add is taken; it is never rewritten."""
    d = tempfile.mkdtemp()
    e = captured_entry(d, [rec("user", "fix the quote limiter " * 40)], "abcd1234-0000")
    mp = os.path.join(d, "p", "memory.md")
    facts = "folder: freightline\nfiles: package.json, turbo.json\nREADME.md starts:\n# freightline\nQuotes for freight lanes."
    prep = distill.prepare(e, mp, "~/r", facts=facts)
    assert prep["facts"] == facts
    fake = fake_claude(
        d,
        {
            "ops": [
                {
                    "op": "add",
                    "type": "overview",
                    "text": "What: a pnpm and Turborepo monorepo of freight quote services.",
                },
                {"op": "add", "type": "overview", "text": "a second line"},
            ],
            "session_line": "s",
            "segment": "",
        },
    )
    out, _ = distill.call(prep, fake)
    sent = open(os.path.join(d, "stdin.0")).read()
    schema = (
        open(os.path.join(d, "args.0")).read()
        if os.path.exists(os.path.join(d, "args.0"))
        else json.dumps(distill.SCHEMA_WHAT)
    )
    assert (
        "<repo_facts>\nfolder: freightline" in sent
        and '"overview"' in schema
        and "overview" not in json.dumps(distill.SCHEMA)
    )
    assert distill.commit(e, mp, out, prep["snap_md"], prep["pending"], "~/r", prep["pages"]) == (1, 1)
    assert (
        "## Overview\n- [v1] 2026-11-03 · What: a pnpm and Turborepo monorepo of freight quote services.\n"
        in open(mp).read()
    )
    again = distill.prepare(e, mp, "~/r", facts=facts)
    assert again["facts"] == "" and "<repo_facts>" not in json.dumps(again), "answered: never asked again"
    mem = memory.parse(open(mp).read())
    assert edits.apply_ops(
        mem,
        [
            {"op": "update", "id": "v1", "text": "something else"},
            {"op": "delete", "id": "v1"},
            {"op": "touch", "id": "v1"},
            {"op": "update", "id": "v1", "type": "overview", "text": "x y"},
        ],
        "2026-11-09",
    ) == (0, 4), "a model never rewrites the overview"
    counted = memory.parse(
        "# Memory: r\n\n## Overview\n- [v2] 2026-11-03 · Repo: github.com/acme/site.\n\n## Open work\n"
    )
    assert edits.apply_ops(
        counted, [{"op": "update", "id": "v2", "type": "overview", "text": "A bakery site."}], "2026-11-09"
    ) == (1, 0)
    assert [f["text"] for f in counted["facts"]] == ["Repo: github.com/acme/site.", "What: A bakery site."], (
        "asked what the project is, an answer wrapped as an update of the Repo line is a new What line; Repo is untouched"
    )
    long_ = memory.empty("r")  # the line says what the project is; layout and work in progress belong to topic pages
    edits.apply_ops(
        long_,
        [
            {
                "op": "add",
                "type": "overview",
                "text": "A Django gym class booking app in Python, managed with uv. It is moving "
                "from SQLite to Postgres, with docker compose for the local database on port 5433.",
            }
        ],
        "2026-11-09",
    )
    assert [f["text"] for f in long_["facts"]] == ["What: A Django gym class booking app in Python, managed with uv."]
    assert (
        "<= 15 words" in distill.SYSTEM_PROMPT
        and "never add a decision or gotcha that only repeats one" in distill.SYSTEM_PROMPT
    )
    typed = "# Memory: r\n\n## Overview\n- my own description\n\n## Open work\n"
    write(mp, typed)
    assert distill.prepare(e, mp, "~/r", facts=facts)["facts"] == "", "you described it: not asked"
    write(mp, "# Memory: r\n\n## Overview\n- [v2] 2026-11-03 · Test: pnpm test.\n\n## Open work\n")
    assert distill.prepare(e, mp, "~/r", facts=facts)["facts"] == facts, "a counted line is not a description"


def test_catching_up_cannot_rewrite_move_touch_or_delete_a_newer_choice():
    d = tempfile.mkdtemp()
    mp = os.path.join(d, "p", "memory.md")
    newer = "Use port 4000 for local preview builds during integration testing."
    old = newer.replace("4000", "3000")
    write(mp, "# Memory: repo\n\n## Open work\n- [o2] 2026-12-13 · You: Verify port 4000.\n")
    pg = page(d, "preview")
    write(pg, f"## Decisions\n- [d1] 2026-12-13 · {newer}\n")
    e = captured_entry(d, [rec("user", old, ts="2026-11-15T09:00:00Z")])
    prep = distill.prepare(e, mp)
    # A new turn arrives before the call over the older excerpt returns.
    tx = os.path.join(d, "s1.jsonl")
    with open(tx, "a") as f:
        f.write(rec("user", "Switch to 5000", ts="2026-12-14T09:00:00Z") + "\n")
    capture(e, tx, os.path.join(d, "p", "sessions"))
    ops = [
        dict(op="add", type="decision", text=old, topic="other"),
        dict(op="update", id="d1", text=old, topic="other"),
        dict(op="update", id="d1", text=old),
        dict(op="touch", id="d1"),
        dict(op="delete", id="d1"),
        dict(op="delete", id="o2"),
    ]
    assert distill.commit(e, mp, {"ops": ops}, prep["snap_md"], prep["pending"], sent_pages=prep["pages"]) == (0, 6)
    assert texts(pg) == [newer] and "2026-12-13" in disk.read(pg)
    assert "4000" in disk.read(mp) and not os.path.exists(page(d, "other"))
    assert not os.path.exists(os.path.join(d, "p", disk.TRASH))
    assert distill_answer(e, mp, [dict(op="update", id="d1", text="Switch to 5000")])[0] == (1, 0)
    assert "[d1] 2026-12-14 · Switch to 5000" in disk.read(pg)


def test_old_chunk_in_a_multiday_log_does_not_inherit_the_latest_date():
    d = tempfile.mkdtemp()
    e = captured_entry(
        d,
        [
            rec("user", "work " * 800, ts="2026-11-15T09:00:00Z"),
            rec("user", "today", ts="2026-12-14T09:00:00Z"),
        ],
    )
    mp = os.path.join(d, "p", "memory.md")
    new = "Use port 4000 for local preview builds during integration testing."
    write(mp, f"## Decisions\n- [d1] 2026-12-13 · {new}\n")
    pending = archive.pending_text(e, 200)
    assert "today" not in pending[0]
    out = {"ops": [dict(op="add", type="decision", text=new.replace("4000", "3000"), topic="preview")]}
    assert distill.commit(e, mp, out, disk.read(mp), pending) == (0, 1)
    assert not os.path.exists(page(d, "preview"))
    assert archive.source_day(e, archive.pending_text(e)[1]) == "2026-12-14"
