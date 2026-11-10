"""Helpers and constants the unit checks share: fake transcripts, a fake claude -p, file helpers."""

import json
import os
import stat

from nellie import archive, digest, disk, distill, edits, llm, memory, rules

# repo/tests/unit/support.py -> repo/nellie, the plugin folder
PLUGIN = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "nellie")

FAKE_KEY = "sk-ant-" + "A1b2C3d4" * 4


def capture(entry, transcript, sessions_dir, excludes=()):
    """capture_text then capture_commit, for checks with no concurrent writer. Returns True if there were new lines."""
    return archive.capture_commit(entry, *archive.capture_text(entry, transcript, excludes), sessions_dir)


def distill_step(entry, memory_path, claude_bin=None, model="haiku", ledger_path=None, project=""):
    """prepare, call and commit in one go, for checks with no concurrent writer: one model call over this
    session's oldest pending text (<= 48k chars), committed at once. Raises on a failed call."""
    prep = distill.prepare(entry, memory_path, project)
    out, res = distill.call(prep, claude_bin, model)
    applied, rejected = distill.commit(
        entry, memory_path, out, prep["snap_md"], prep["pending"], project, prep["pages"]
    )
    if ledger_path:  # every call is logged at once
        llm.log_call(ledger_path, entry, res, prep, applied, rejected)
    return applied, rejected


def process(
    transcript,
    memory_path,
    project=None,
    ledger_path=None,
    claude_bin=None,
    model="haiku",
    offset=0,
    budget=5000,
    entry=None,
):
    """A whole session through the same core units the plugin's jobs use turn by turn: capture one transcript from
    `offset`, distill everything pending (one committed call per <= 48k piece), and write inject.json beside
    memory_path, with profile.md and topics/ there too. `entry` (a dict, updated in place) carries the session's state
    between calls; without one, an existing archive file counts as distilled.
    Returns the new transcript offset. Raises on a failed call; what was committed before it stays."""
    entry = {} if entry is None else entry
    if not entry:
        entry.update(archive.new_entry(None, ""), cap_offset=offset)
    pdir = os.path.dirname(memory_path)
    capture(entry, transcript, os.path.join(pdir, "sessions"))
    project = project or entry.get("cwd") or ""
    while True:
        step = archive.next_step(entry, final=True)
        if step == "none":
            break
        if step == "advance":
            archive.advance(entry)
        else:
            distill_step(entry, memory_path, claude_bin, model, ledger_path, project)
    md, up = disk.read(memory_path), os.path.join(pdir, disk.USER_MD)
    mem = memory.parse(md, project) if md else memory.empty(project)
    mem["sessions"] = digest.archive_sessions(pdir)  # as warn() does: the session log is the archives' Status lines
    disk.atomic_write(
        os.path.join(pdir, "inject.json"),
        json.dumps(digest.render(mem, memory_path, budget, user=(up, memory.parse(disk.read(up)))), ensure_ascii=False),
    )
    return entry["cap_offset"]


def rec(type_, content, **kw):
    r = {
        "type": type_,
        "message": {"content": content},
        "timestamp": kw.pop("ts", "2026-11-03T10:00:00Z"),
        "cwd": "/repo",
        "gitBranch": "alex/x",
        "sessionId": "s1",
    }
    r.update(kw)
    return json.dumps(r)


def fake_claude(d, structured, fail_from=None):
    """Stand-in for `claude -p`: call n saves its stdin to d/stdin.n and prints `structured`; calls >= fail_from fail."""
    out = {
        "is_error": False,
        "structured_output": structured,
        "usage": {"input_tokens": 5, "output_tokens": 7},
        "total_cost_usd": 0.001,
    }
    p = os.path.join(d, "claude")
    with open(p, "w") as f:
        f.write("#!/bin/sh\nn=$(ls '%s' | grep -c '^stdin\\.')\ncat > '%s/stdin.'$n\n" % (d, d))
        if fail_from is not None:
            f.write("[ $n -ge %d ] && { echo boom >&2; exit 1; }\n" % fail_from)
        f.write("printf '%%s' '%s'\n" % json.dumps(out))
    os.chmod(p, stat.S_IRWXU)
    return p


def write_transcript(path, lines):
    with open(path, "w") as f:
        f.write("\n".join(lines) + "\n")
    return path


def captured_entry(d, lines, sid="s1"):
    """A session entry whose transcript has been captured into the archive (no model call). Records left on rec()'s
    default session id get this session's id, as a real transcript's own records have."""
    own = []
    for line in lines:
        try:
            r = json.loads(line)
        except (ValueError, RecursionError):
            own.append(line)
            continue
        own.append(json.dumps(dict(r, sessionId=sid) if sid and r.get("sessionId") == "s1" else r))
    tx = write_transcript(os.path.join(d, f"{sid or 's1'}.jsonl"), own)
    e = archive.new_entry(sid, "repo-key")
    capture(e, tx, os.path.join(d, "p", "sessions"))
    return e


def rules_md(lines=(), cands=()):
    return rules.RULES_NEW.replace("## Rules\n", "## Rules\n" + "".join(x + "\n" for x in lines)).replace(
        "## Candidates\n", "## Candidates\n" + "".join(x + "\n" for x in cands)
    )


def q(sid, quote):
    return {"session": sid, "quote": quote}


def digest_ctx(mem, budget=4000, live=(), now=None):
    return digest.render(mem, "/m/memory.md", budget, live, now)["hookSpecificOutput"]["additionalContext"]


def facts(mem, kind, n, words=6, day="2026-11-05"):
    edits.apply_ops(mem, [{"op": "add", "type": kind, "text": f"{kind} {i} " + "word " * words} for i in range(n)], day)


def section(ctx, title):
    """The lines of one digest section."""
    rest = ctx.split("\n\n" + title + "\n", 1)
    return rest[1].split("\n\n")[0].split("\n") if len(rest) == 2 else []


def profile_session(d, sid="abcd1234-0000"):
    """A captured batch in which the same words come from the user, the agent, a tool call, a tool result, a tool error,
    a subagent report and a tagged entry; only the plain U: entry is the user's own."""
    return captured_entry(
        d,
        [
            rec("user", "from now on keep\nPRs   small and focused, please"),  # one U: entry, wrapped and spaced
            rec("assistant", "I will always run the linter first"),
            rec(
                "assistant",
                [{"type": "tool_use", "name": "Bash", "input": {"command": "echo prefer tabs over spaces"}}],
            ),
            rec("user", [{"type": "tool_result", "content": "the doc says: always rebase on master"}]),
            rec("user", [{"type": "tool_result", "content": "E-OUT: never squash commits", "is_error": True}]),
            rec("user", "<task-notification>subagent: the user prefers dark mode</task-notification>"),
            rec("user", "<bash-stdout>always deploy on fridays</bash-stdout>"),
        ],
        sid,
    )


def texts(path):
    return [f["text"] for f in memory.parse(open(path).read())["facts"]]


def page(d, slug):
    return os.path.join(d, "p", "topics", f"{slug}.md")


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


def distill_answer(e, mp, ops, segment=""):
    """prepare, then commit `ops` as the model's answer, as the plugin does; returns (applied, rejected), prep."""
    prep = distill.prepare(e, mp, "~/r")
    out = {"ops": ops, "session_line": "s", "segment": segment}
    return distill.commit(e, mp, out, prep["snap_md"], prep["pending"], "~/r", prep["pages"]), prep
