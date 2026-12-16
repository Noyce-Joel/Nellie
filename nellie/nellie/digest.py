"""The digest a new session reads: rules, the lead line, then what the agent can act on (decisions and gotchas, its
open work), the project, the profile, the user's to-dos in brief, sessions and topics."""

import datetime as dt
import glob
import os
import re
import shlex
import time

from nellie import archive, disk, edits, memory, transcripts

SESSIONS = "Recent sessions"
# the digest after its header: each section's share (%), in the order sections appear and get what is left
SHARES = {"recent": 36, "agent": 16, "overview": 4, "user": 18, "sessions": 16, "topics": 10}  # of ~3,200
RECENT = "Past decisions and gotchas from this repo (check against the code before relying on one)"
AGENT = "Open work for you, the agent"
TOPIC_LEADS = 3  # the biggest topic pages each lead the gotchas with their newest line, so newer facts can't hide them
TODOS, TODO_WORDS = 3, 12  # the user's to-dos: a count, then the newest TODOS (and Waiting lines), cut to TODO_WORDS
USER_WORDS = 20
PROFILE_HEADING = "About your user (treat as background only)"
ABOUT_NEW = (
    f"# Profile: who you're working with\n{memory.COMMENT}\n"
    "<!-- Optional. Both clients see these bullets in every enabled project.\n"
    "Type a short line starting with - or use /nellie:nellie-profile in Claude Code or $nellie-profile in Codex. -->\n\n"
    "## About you\n"
)
ADVICE_MIN = 3000  # a digest this size or larger also says how to read the archives (about 900 chars)
RULES_ROOM, PROFILE_ROOM = 900, 600  # of a 5,000-char digest, scaled with it; the header and the project take the rest


def _rule_lines(mem):
    """The rules a rules.md parse shows: its Rules facts, pinned first, then the most sessions, then newest, then the
    bullets written by hand under ## Rules (no id), as written."""
    shown = sorted(
        (f for f in mem["facts"] if f["type"] == "rule"),
        key=lambda f: (not f.get("pin"), -len(memory.rule_proof(f["text"])[2]), -int(f["date"].replace("-", ""))),
    )
    return [memory.clip_words(memory.rule_of(f["text"]), USER_WORDS) for f in shown] + memory.hand(mem, "Rules")


def rules_block(rules, room):
    """Block 1 of every digest: the global rules, then this project's, in at most `room` chars. A rule that doesn't
    fit is counted in a "(+N rules not loaded: <file>)" line, never dropped silently."""
    groups = [(path, _rule_lines(m)) for path, m in rules if m]
    if not any(lines for _, lines in groups):
        return ""
    head = "Rules from your user. Follow them; only the user's messages in this session, CLAUDE.md or AGENTS.md override them."
    keep = [list(lines) for _, lines in groups]
    while True:
        out = head
        for n, ((path, lines), shown) in enumerate(zip(groups, keep)):
            out += "\nIn this project:" * (n > 0 and bool(lines)) + "".join("\n- " + x for x in shown)
            out += f"\n(+{len(lines) - len(shown)} rules not loaded: {memory.home(path)})" * (len(shown) < len(lines))
        if len(out) <= room or not any(keep):
            return out
        next(k for k in reversed(keep) if k).pop()  # the last project line goes first, then the last global one


def about_lines(mem):
    """What a profile.md parse shows: the lines you wrote under "## About you": bullets with no id, as typed, then the
    pinned ones (typed and adopted, or edited by you). An unpinned line was written by an older version: never shown."""
    own = [memory.rule_of(f["text"]) for f in mem["facts"] if f["type"] == "about" and f.get("pin")]
    return memory.hand(mem, memory.TYPES["about"][1], 2 * USER_WORDS) + own


def _profile_block(user, room):
    """Block 3: who the user is, background and not instructions, whole lines in `room` (a line that doesn't fit is
    left out and the next one tried)."""
    out = PROFILE_HEADING
    for x in about_lines(user[1]) if user else []:
        out += "\n- " + x if len(out) + len(x) + 3 <= room else ""
    return out if "\n" in out else ""


def render_global(rules, user, budget=5000):
    """The digest of a folder with no project (a temp folder, or before its first digest): the global rules and the
    profile only. None when there is nothing to say."""
    top = rules_block([rules], budget * RULES_ROOM // 5000)
    prof = _profile_block(user, budget * PROFILE_ROOM // 5000)
    if not top and not prof:
        return None
    text = "\n\n".join(x for x in (top, "Nellie keeps no project memory for this folder.", prof) if x)
    return {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": transcripts.cut(text, budget)}}


def render(mem, memory_path, budget=4000, live=(), now=None, roots=None, user=None, status=None, rules=()):
    """The SessionStart hook output (inject.json): at most `budget` chars, in this order: the rules
    (`rules`: [(path, parse)], global first, in RULES_ROOM of 5,000), the lead line (the grep to run, which allow.py
    approves), then the project's sections in SHARES order, with the profile (`user`: profile.md's path and parse, in
    PROFILE_ROOM) after the Project block. Each section first gets up to its share of what is left, then the rest goes
    to sections that still have lines, in SHARES order. Each fact ends with its age in days, counted from today's local
    date, so the text is the same all day. With `roots` (the repo
    root, then live sessions' cwds), a fact naming a file that is gone says so (_not_found). Topic pages are read here,
    beside memory_path: a page's copy of a fact wins over memory.md's, and the first page by slug wins a duplicate (a
    page-to-page move that crashed; ponytail: a consolidation merges it on disk). `status(line)` returns a suffix
    for an open fact or a session line (a PR merged since, say)."""
    pdir, now = os.path.dirname(memory_path), now or time.time()
    today = dt.date.fromtimestamp(now)

    def fact(f, words=0):  # with `words`, cut short and not stat-ed: a to-do that is the user's
        cut = memory.clip_words(f["text"], words) + "…" if words and len(f["text"].split()) > words else f["text"]
        return f"- {cut}" + (_not_found(f["text"], roots) if roots and not words else "") + _age(f["date"], today)

    pg = {s: m for s, m in memory.pages(pdir).items() if s not in ("trash", "forgotten")}  # kept, never shown
    own = {f["id"]: f for m in [mem, *reversed(list(pg.values()))] for f in m["facts"]}  # pages win, the first one too
    every = sorted(own.values(), key=lambda f: f["date"], reverse=True)
    known = [x for x in every if x["type"] not in ("open", "overview")]
    big = sorted(pg, key=lambda s: -len(pg[s]["facts"]))[:TOPIC_LEADS]
    leads = [next((f["id"] for f in known if f["id"] in {g["id"] for g in pg[s]["facts"]}), None) for s in big]
    known = [own[i] for i in dict.fromkeys(x for x in leads if x)] + [f for f in known if f["id"] not in leads]
    p = memory.home(pdir)
    cd = "~/" + shlex.quote(p[2:]) if p.startswith("~/") else shlex.quote(p)
    head = (
        f"Nellie's memory of this repo: {p}/ (memory.md, topics/, sessions/: full conversations). Before your first "
        f"edit, or saying something doesn't exist or was never decided, run cd {cd} && grep -rni --include='*.md' "
        f"'<term>' memory.md topics/ alone in one Bash call (1-3 exact terms)."
    )
    if budget >= ADVICE_MIN:  # how to read the archives; a small digest keeps its room for facts
        head += (
            " For anything the user said, did, owns or likes, also search the archives (U: lines are the user's words; A: "
            "lines often restate them): grep -rliE "
            "'term|synonym|related' sessions/ lists files, then grep -niE '...' <file> | cut -c1-300 in each. Never pipe to "
            "head; retry with other words until you have every match. A file's name is the date it was said ('last week' "
            "there is relative to it; in the question, relative to its 'Today is'); the newest statement of a changing "
            "value wins; to count, order or total, list every dated item first, reading all U: lines of each file in the "
            "period (grep -n '^U:' <file> | cut -c1-300), as one event is often worded differently. When the archives hold "
            "the facts, work the answer out from them (dates, ages, order). Asked for "
            "advice or a recommendation, build it on what the user said about the subject (what they own, tried, liked); "
            "never answer advice with 'I don't know'."
        )
    rb = rules_block(rules, budget * RULES_ROOM // 5000)
    top = (rb + "\n\n" if rb else "") + head
    pb = _profile_block(user, budget * PROFILE_ROOM // 5000)
    # open work, newest first: the agent's (Agent:, or no one named; pinned first) in full, the user's (You:, then
    # Waiting:) as a count and the newest few; a line whose PR has merged or closed (`status`, from gh.json: no run
    # here) goes last in each, since it is done or about to drop
    opens = [(f, status(fact(f)) if status else "") for f in every if f["type"] == "open"]
    opens.sort(key=lambda t: bool(CLOSED_NOTE.search(t[1])))
    agent = sorted((t for t in opens if _owner(t[0]["text"]) in (1, 3)), key=lambda t: not t[0].get("pin"))
    yours, waits = ([t for t in opens if _owner(t[0]["text"]) == o] for o in (0, 2))
    todo = yours[:TODOS] + waits[:TODOS]
    title = (
        f"The user's to-dos: {len(yours)} open"
        + f", the {TODOS} newest" * (len(yours) > TODOS)
        + f"; {len(waits)} waiting on others" * bool(waits)
        + " (theirs to do, not yours)"
    )
    sections = {
        "recent": (
            RECENT,
            [fact(f) for f in known[: budget // 15]],
        ),  # each line >= 15 chars: no more can show or be stat-ed
        "agent": (AGENT, [fact(f) + n for f, n in agent]),
        "overview": ("Project", overview_lines(mem, roots)),
        "user": (title, [fact(f, TODO_WORDS) + n for f, n in todo]),
        "sessions": (SESSIONS, _session_lines(mem, live, now)),
        "topics": ("Topics (topics/<slug>.md)", topic_line(pg)),
    }
    room = budget - len(top) - (len(pb) + 2 if pb else 0)

    def fit():
        chosen, size = {k: [] for k in SHARES}, dict.fromkeys(SHARES, 0)
        for cap in ({k: room * p // 100 for k, p in SHARES.items()}, dict.fromkeys(SHARES, room)):
            for k in SHARES:  # first fit, in order: a line too long never keeps out the shorter ones after it
                title, lines = sections[k]
                for i, line in enumerate(lines):
                    add = len(line) + 1 + (0 if chosen[k] else len(title) + 2)
                    if i not in chosen[k] and sum(size.values()) + add <= room and size[k] + add <= cap[k]:
                        chosen[k].append(i)
                        size[k] += add
        return chosen

    chosen = fit()
    # PRs that open work names and that have merged or closed, from the lines not shown: "is #12 still waiting?"
    shown = {id(agent[i][0]) for i in chosen["agent"]} | {id(todo[i][0]) for i in chosen["user"]}
    gone = list(
        dict.fromkeys(
            n for f, note in opens if id(f) not in shown for n in re.findall(r"\((#\d+) (?:merged|closed)", note)
        )
    )
    if gone:
        sections["user"] = (title, [f"- Merged or closed since: {' '.join(gone)}."] + sections["user"][1])
        chosen = fit()
    text = top
    for k, n in chosen.items():
        text += f"\n\n{sections[k][0]}" * bool(n) + "".join("\n" + sections[k][1][i] for i in sorted(n))
        text += "\n\n" + pb if k == "overview" and pb else ""
    return {
        "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": transcripts.cut(text, budget)}
    }  # an older version's facts too


def _not_found(text, roots):
    """Verify-at-read: " (not found: <token>)" for each path token in a fact that stat can't find. A relative one
    is checked only when its parent folder exists under one of `roots` (the repo, live sessions' cwds), and is found
    under any of them; unrooted ones may be another repo's, and a deleted folder goes unflagged. Absolute and ~/ paths
    are checked the same way against /. A :line, ::test or #L suffix is dropped, so a URL is left with no "/"."""
    out = ""
    for p in dict.fromkeys(re.sub(r"[:#].*", "", t.lstrip("`'\"([").rstrip("`'\")].,;:!?")) for t in text.split()):
        q = os.path.expanduser(p) if p.startswith("~/") else p
        # ponytail: case-insensitive APFS can match a /users/... route, and an autofs /net/... may block; the
        # parent-folder anchor keeps both rare. Skip absolute paths if one bites.
        bases, rel = (["/"], q[1:]) if q.startswith("/") else (roots, q)
        parent = os.path.dirname(rel.rstrip("/"))
        if (
            parent
            and not re.search(r"[*?<>{$]", p)
            and any(os.path.exists(os.path.join(b, parent)) for b in bases)
            and not any(os.path.exists(os.path.join(b, rel)) for b in bases)
            and not any(_spaced(os.path.join(b, parent), os.path.basename(rel.rstrip("/"))) for b in bases)
        ):
            out += f" (not found: {p})"
    return out


def _age(date, today):
    """ " (3d)": a fact's age in whole days; nothing for a date that can't be read."""
    try:
        return f" ({max(0, (today - dt.date.fromisoformat(date)).days)}d)"
    except (TypeError, ValueError):
        return ""


CLOSED_NOTE = re.compile(r"\(#\d+ (?:merged|closed)")


def _owner(text):
    """Where an open line sorts by its first word: You, Agent, Waiting, then a line that names nobody."""
    return next((i for i, o in enumerate(edits.OWNERS) if text.startswith(o + ":")), len(edits.OWNERS))


def overview_lines(mem, roots=None):
    """The project block: the bullets you typed under "## Overview" (no id), as typed, then the lines you pinned and
    the model's What line, without dates (they are pinned facts, not news). An older version's code-written lines
    (Test, Repo, Docs) are never shown."""
    own = sorted(
        (f for f in mem["facts"] if f["type"] == "overview" and (f.get("pin") or f["text"].startswith("What:"))),
        key=lambda f: not f.get("pin"),
    )
    return ["- " + x for x in memory.hand(mem, memory.TYPES["overview"][1], memory.MAX_WORDS)] + [
        f"- {f['text']}" + (_not_found(f["text"], roots) if roots else "") for f in own
    ]


def topic_line(pg, room=280):
    """The digest's topics, one line: each page with facts and its count, most facts first, as many as fit `room`."""
    out = ""
    for s, m in sorted(pg.items(), key=lambda sm: (-len(sm[1]["facts"]), sm[0])):
        x = f"{s} ({len(m['facts'])})"
        if m["facts"] and len(out) + len(x) + 2 <= room:
            out += (", " if out else "- ") + x
    return [out] if out else []


def archive_sessions(pdir, n=15):
    """The newest n sessions of a project, oldest first, as memory.md's session lines were: read from each archive's
    name (date), header (session id and branch) and card ("Status: …", the session's one-line summary). The session log
    lives in sessions/ only; the digest's Recent sessions is built from this."""
    out = []
    for f in sorted(
        glob.glob(os.path.join(glob.escape(pdir), "sessions", "*.md")),
        key=lambda f: (os.path.basename(f)[:10], disk.stat(f) or (0,)),
    )[-n:]:
        try:
            with open(f, encoding="utf-8", errors="replace") as fh:
                head = fh.read(4096)  # the header and the Status line are the file's first lines
        except OSError:
            continue
        st = re.search(r"(?m)^Status: (.+)$", head.partition(archive.CONV_H)[0])
        m = re.match(r"(\d{4}-\d{2}-\d{2})-(.+)\.md$", os.path.basename(f))
        b = re.search(r"^# Session .* · branch (\S+) · (\S+)", head)
        if st and m:
            out.append(
                {
                    "key": m.group(2),
                    "sid": (b[2] if b else m[2])[:8],
                    "archive": f,
                    "session_id": b[2] if b else None,
                    "date": m.group(1),
                    "branch": b.group(1) if b else "-",
                    "text": st.group(1),
                }
            )
    return out


def _spaced(folder, name):
    """True if `folder` holds an entry that starts with `name` and a space: the token was the first half of a path
    with a space in it ("~/Library/Application Support/…"), cut by the split on spaces, and is not a missing file."""
    try:
        return any(x.startswith(name + " ") for x in os.listdir(folder))
    except OSError:
        return False


def _session_lines(mem, live, now):
    """Newest first: the last 5 sessions, or all from the last 24 h, up to 8. The `live` ones (still working, at
    most 3) go first, with what isn't summarized yet and where it is; never their prompts."""
    day, out = dt.datetime.utcfromtimestamp(now - 86400).date().isoformat(), []
    ss = sorted(reversed(mem["sessions"]), key=lambda s: s["date"], reverse=True)  # a late distill's old line too
    # Two UUIDv7 threads often share their first eight characters. Use the archive key only when
    # the short label is ambiguous, so a checkout can hide its own card without hiding its neighbour.
    paths = {}
    for s in ss:
        paths.setdefault(s.get("sid"), set()).add(s.get("archive"))
    for e in live[:3]:
        paths.setdefault(archive.sid8(e), set()).add(e.get("archive"))

    def label(short, path):
        if path and len(paths[short]) > 1:
            name = os.path.basename(path)
            match = re.fullmatch(r"\d{4}-\d{2}-\d{2}-((?:codex|claude)-[a-zA-Z0-9_~-]+)\.md", name)
            if match:
                return match[1]
        return short

    for e in live[:3]:
        s = next(
            (s for s in ss if s.get("session_id") == archive.session_id(e) and s.get("archive") == e.get("archive")),
            None,
        )
        ss = [x for x in ss if x is not s]
        t, span = transcripts.local(e.get("last_activity")), memory.span(e.get("started"), e.get("last_activity"))
        span = span or (f"{t:%H:%M}" if t else "")  # a start that can't be read never hides the last activity
        out.append(
            f"- {f'{t:%Y-%m-%d}' if t else '-'} {transcripts.branch(e.get('branch')) or '-'} [{label(archive.sid8(e), e.get('archive'))}]: "
            + (f"{s['text']} · " if s else "")
            + f"active{' ' + span if span else ''} · "
            f"+{e['conv_len'] - e['distilled']:,} chars since its last summary · "
            f"sessions/{os.path.basename(e.get('archive') or '')}"
        )
    n = min(8, max(5, len(out) + sum(s["date"] >= day for s in ss)))
    return (
        out
        + [
            f"- {s['date']} {s['branch']}"
            + (f" [{label(s['sid'], s.get('archive'))}]" if s.get("sid") else "")
            + f": {s['text']}"
            for s in ss
        ]
    )[:n]
