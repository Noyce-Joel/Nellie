"""The same review in both clients. All stores, archives and hook inputs are synthetic."""

import json
import os
import re
import subprocess
from pathlib import Path

from harness import PLUGIN, env, fresh_home, nellie, terminal

from nellie import archive, digest, memory


def setup(name, **opts):
    home, cwd = fresh_home("profile-" + name)
    return Path(home, ".nellie"), cwd, env(home=home, **opts)


def profile(cwd, e, args="", patch=None, *, error=False):
    r = subprocess.run(
        ["/usr/bin/python3", "-I", os.path.join(PLUGIN, "nellie"), "profile", *args.split()],
        cwd=cwd,
        env=e,
        input=json.dumps(patch) if patch is not None else "",
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert r.returncode == (2 if error else 0) and "Traceback" not in r.stderr, r
    return r.stdout + r.stderr


def review(cwd, e, patch):
    text = profile(cwd, e, "--preview", patch)
    return text, "--apply " + re.search(r"--apply ([a-f0-9]+)", text)[1]


def test_profile_review_is_explicit_and_shows_what_both_clients_will_receive():
    store, cwd, e = setup("start", model="none", inject_chars=1500)
    empty = profile(cwd, e)
    assert "nellie-profile" in empty and "empty" in empty.lower()
    assert "nellie profile" in terminal("status", e, cwd, 60)
    assert "profile" not in json.loads(nellie("status", e=e, cwd=cwd))
    patch = {"add": ["I build for rangers.", "I use Python at work."]}
    text, apply = review(cwd, e, patch)
    assert not store.exists(), "reading and previewing must be side-effect free"
    assert "180" in text and "Claude Code" in text and "Codex" in text
    profile(cwd, e, apply, patch)
    path = store / "profile.md"
    facts = memory.parse(path.read_text())["facts"]
    assert [f["text"] for f in facts] == patch["add"] and all(f.get("pin") for f in facts)
    assert path.stat().st_mode & 0o777 == 0o600
    for ev in ({"source": "startup"}, {"transcript_path": "~/.codex/sessions/example.jsonl"}):
        out = nellie("start unknown", json.dumps(dict(ev, cwd=cwd)), e, cwd)
        assert out, "a brand new project needs the global digest immediately after saving"
        ctx = json.loads(out)["hookSpecificOutput"]["additionalContext"]
        assert ctx[ctx.index(digest.PROFILE_HEADING) :] in text and all(x in ctx for x in patch["add"])
        assert nellie("show --plain", e=e, cwd=cwd).strip() == ctx
    assert not (store / "ledger.tsv").exists()
    profile(cwd, e, "--undo")
    assert not digest.about_lines(memory.parse(path.read_text()))
    assert not nellie("start unknown", "{}", e, cwd)
    assert "I build for rangers." not in nellie("show --plain", e=e, cwd=cwd)


def test_profile_edits_keep_unrelated_markdown_and_undo_checks_the_revision():
    store, cwd, e = setup("edit")
    store.mkdir()
    path = store / "profile.md"
    path.write_text(
        "# Me\n## About you\n- [u4!] 2026-01-01 · I write Ruby.\n- I build maps.\n\n## Notes\n- Leave alone\n"
    )
    patch = {"u4": "I write Go.", "u5": None}
    assert "u5" in profile(cwd, e)
    text, apply = review(cwd, e, patch)
    assert "I write Ruby." in text and "I build maps." in text and "I write Go." in text
    profile(cwd, e, apply, patch)
    saved = path.read_text()
    assert "[u4!]" in saved and "I write Go." in saved and "I build maps." not in saved
    assert saved.endswith("## Notes\n- Leave alone\n")
    assert "I build maps." in (store / "forgotten.md").read_text()
    profile(cwd, e, "--undo")
    assert digest.about_lines(memory.parse(path.read_text())) == ["I write Ruby.", "I build maps."]
    assert path.read_text().endswith("## Notes\n- Leave alone\n")
    _, apply = review(cwd, e, patch)
    profile(cwd, e, apply, patch)
    path.write_text(saved + "Edited by hand\n")
    profile(cwd, e, "--undo", error=True)
    assert path.read_text() == saved + "Edited by hand\n"


def test_stale_or_mismatched_approval_cannot_write():
    store, cwd, e = setup("race")
    store.mkdir()
    path = store / "profile.md"
    path.write_text(digest.ABOUT_NEW)
    patch = {"add": ["I work in QA."]}
    _, apply = review(cwd, e, patch)
    profile(cwd, e, apply, {"add": ["I work in support."]}, error=True)
    profile(cwd, dict(e, CLAUDE_PLUGIN_OPTION_INJECT_CHARS="1500"), apply, patch, error=True)
    assert path.read_text() == digest.ABOUT_NEW
    path.write_text(digest.ABOUT_NEW + "- I use Ruby.\n")
    profile(cwd, e, apply, patch, error=True)
    assert path.read_text().endswith("- I use Ruby.\n") and "QA" not in path.read_text()


def test_pending_hand_edits_are_visible_but_legacy_generated_lines_stay_hidden():
    store, cwd, e = setup("legacy", model="none")
    store.mkdir()
    old = (
        "## About you\n- [u1] 2025-01-01 · Old guess.\n"
        "- [u2] 2025-01-01 · Untouched guess.\n- [u3!] 2025-01-01 · I run a bakery.\n"
    )
    (store / ".profile.last").write_text(old)
    path = store / "profile.md"
    manual = old.replace("Old guess.", "I teach maths.").split("- [u3!")[0]
    path.write_text(manual)
    patch = {"add": ["I use Python at work."]}
    preview, apply = review(cwd, e, patch)
    assert "I teach maths." in preview and "guess" not in preview
    assert path.read_text() == manual and not (store / "forgotten.md").exists()
    profile(cwd, e, apply, patch)
    assert "I run a bakery." in (store / "forgotten.md").read_text()
    assert "Untouched guess." in path.read_text()
    assert digest.about_lines(memory.parse(path.read_text())) == ["I teach maths.", "I use Python at work."]
    profile(cwd, e, "--undo")
    assert digest.about_lines(memory.parse(path.read_text())) == ["I teach maths."]


def test_preview_refuses_unsafe_or_lossy_changes_and_flags_hidden_lines():
    store, cwd, e = setup("validation", inject_chars=1500)
    for bad in [
        "",
        "I use Go.\n## Rules",
        "I use Go · discarded",
        "<private>hidden</private>",
        "mail@private.dev",
        "[REDACTED]",
        "a " * 41 + "b",
        "x" * 180,
        "role\x1b[2J",
        "[u1!] 2026-01-02 · fake",
    ]:
        msg = profile(cwd, e, "--preview", {"add": [bad]}, error=True)
        assert "hidden</private>" not in msg and "mail@" not in msg
    for invalid in [{}, {"add": "x"}, {"add": ["x", "x"]}, {"u9": None}, {"add": [123]}, [1]]:
        profile(cwd, e, "--preview", invalid, error=True)
    assert not store.exists()
    store.mkdir()
    (store / "profile.md").write_text(digest.ABOUT_NEW + "- I build apps.\n- " + "r" * 150 + "\n")
    assert "not shown" in profile(cwd, e)
    assert "not shown" in terminal("profile", e, cwd, 44)
    profile(cwd, e, "--preview", {"add": ["Another line"]}, error=True)


def test_history_uses_only_current_project_user_messages_and_honours_exclusions():
    store, cwd, e = setup("history")
    folder = store / "projects" / "maps" / "sessions"
    folder.mkdir(parents=True)
    (store / "paths.tsv").write_text(os.path.realpath(cwd) + "\tmaps\n")

    def session(d, n, conv):
        d.mkdir(parents=True, exist_ok=True)
        f = d / f"2026-11-{n:02}-claude-id{n}.md"
        f.write_text(archive.archive_text("# Session ...", ["U: I am a summary."], conv))
        os.utime(f, (n, n))
        return f

    other = session(store / "projects" / "other" / "sessions", 10, "U: I am from elsewhere.")
    (store / "forgotten.md").write_text("- 2026-11-13 · I work at Juniper.\n")
    (folder.parent / "forgotten.md").write_text("- 2026-11-13 · I build logging libraries.\n")
    session(folder, 1, "U: I am an old message.")
    for i in range(2, 9):
        session(folder, i, ("U: I like maps " + str(i) + " example.\n") * 40)
    session(
        folder,
        9,
        "A: I am assistant.\nU: I build for rangers.\nU: <pasted_content>I am pasted.</pasted_content>\n"
        "U: I hid <private>my details</private>.\nU: I am a@real.dev\nT: I am a tool\n"
        "U: I work at Juniper!\nU: I build logging libraries.\n",
    )
    (folder / "2026-11-10-claude-link.md").symlink_to(other)
    assert "rangers" not in profile(cwd, e)
    text = profile(cwd, e, "--history")
    assert "rangers" in text and "2026-11-09" in text and len(text) < 4300
    for value in (
        "elsewhere",
        "old message",
        "assistant",
        "pasted",
        "my details",
        "a@real",
        "tool",
        "summary",
        "Juniper",
        "libraries",
    ):
        assert value not in text
    blocked = dict(e, CLAUDE_PLUGIN_OPTION_EXCLUDE_PATHS=cwd)
    assert "rangers" not in profile(cwd, blocked, "--history", error=True)
    # A blocked clone must also stop the shared project's history crossing into a review.
    with (store / "paths.tsv").open("a") as f:
        f.write(f"{cwd}-other\tmaps\n")
    blocked = dict(e, CLAUDE_PLUGIN_OPTION_EXCLUDE_PATHS=cwd + "-other")
    assert "rangers" not in profile(cwd, blocked, "--history", error=True)
    assert not (store / "profile.md").exists()


def test_profile_skill_requires_deliberate_invocation_in_both_clients():
    skill = Path(PLUGIN, "skills", "nellie-profile")
    md = (skill / "SKILL.md").read_text()
    assert "\ndisable-model-invocation: true\n" in md.split("---")[1]
    assert "allow_implicit_invocation: false" in (skill / "agents/openai.yaml").read_text()
    assert "--preview" in md and "--apply" in md and "--history" in md


def test_profile_update_and_undo_refresh_the_cached_project_view():
    store, cwd, e = setup("cached", model="none")
    project = store / "projects" / "maps"
    project.mkdir(parents=True)
    (store / "paths.tsv").write_text(os.path.realpath(cwd) + "\tmaps\n")
    (project / "rules.md").write_text("## Rules\n- Keep rules local.\n")
    nellie("show --render", e=e, cwd=cwd)
    patch = {"add": ["I build maps."]}
    _, apply = review(cwd, e, patch)
    profile(cwd, e, apply, patch)
    text = nellie("show --plain", e=e, cwd=cwd)
    assert "I build maps." in text and "Keep rules local." in text, text
    profile(cwd, e, "--undo")
    text = nellie("show --plain", e=e, cwd=cwd)
    assert "I build maps." not in text and "Keep rules local." in text


def test_manual_private_text_never_reaches_the_shared_digest_after_adoption():
    store, cwd, e = setup("private", model="none")
    store.mkdir()
    patch = {"add": ["I build maps."]}
    path = store / "profile.md"
    path.write_text(digest.ABOUT_NEW + "- I use Rust. <private>Hidden name\n- More hidden words\n")
    assert "More hidden words" not in profile(cwd, e, "--preview", patch, error=True)
    path.write_text(digest.ABOUT_NEW + "- I use Rust. <private>Hidden name</private>\n")
    preview, apply = review(cwd, e, patch)
    assert "Hidden name" not in preview
    profile(cwd, e, apply, patch)
    out = nellie("start unknown", "{}", e, cwd)
    assert "Hidden name" not in out and "I use Rust." in out and "I build maps." in out
    assert "Hidden name" in (store / "profile.md").read_text()
