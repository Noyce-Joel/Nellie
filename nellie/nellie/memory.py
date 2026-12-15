"""memory.md, rules.md, profile.md and topics/*.md: one line format, parsed and rendered round-trip safe.

Hand edits stick: settle() reads what you changed since Nellie's last write and keeps it."""

import datetime as dt
import glob
import os
import re
from collections import Counter

from nellie import disk, redact, transcripts

TYPES = {
    "open": ("o", "Open work"),
    "decision": ("d", "Decisions"),
    "gotcha": ("g", "Gotchas"),
    "rule": ("r", "Rules"),
    "candidate": ("k", "Candidates"),  # rule, candidate: rules.md only
    "about": ("u", "About you"),  # about: profile.md only; no model op of a session can write one
    "overview": ("v", "Overview"),
}  # overview: memory.md only; a line is "<Field>: <text>"
MEMORY_TYPES = (
    "overview",
    "open",
)  # memory.md's headings: decisions and gotchas live in topics/, sessions in sessions/
PREFIX_TYPE = {v[0]: k for k, v in TYPES.items()}
HEADING_TYPE = {v[1]: k for k, v in TYPES.items()}
MAX_WORDS = 30
MAX_OPEN = 40
OPEN_TTL_DAYS = 21
CLOSED_DAYS = 3
COMMENT = "<!-- Nellie. Edit freely; keep the [id] and [session] tags. Untagged lines are kept as-is. -->"
MEMORY_NOTE = "<!-- Decisions and gotchas: topics/. Past sessions: sessions/. -->"
STOP = set(
    "this that with from have will when what were been into they them then than also only should would could "
    "there their which about after before because does done make made need using used".split()
)


FACT_LINE = re.compile(r"^- \[([a-z])(\d+)(!?)\] (\d{4}-\d{2}-\d{2}) · (.*)$")  # `!`: pinned by the user


def empty(project):
    lines = [f"# Memory: {project}", COMMENT, MEMORY_NOTE]
    for heading in [TYPES[t][1] for t in MEMORY_TYPES]:
        lines += ["", f"## {heading}"]
    return {"project": project, "facts": [], "sessions": [], "lines": [("raw", x) for x in lines + [""]]}


def parse(md, project=""):
    """memory.md -> facts, and every line in order, so memory.render(memory.parse(x)) == x. "sessions" is left empty:
    the session log is sessions/ (archive_sessions)."""
    mem, seen = {"project": project, "facts": [], "sessions": [], "lines": []}, set()
    for line in md.split("\n"):
        if line.startswith("# Memory: "):
            mem["project"] = line[len("# Memory: ") :]
        f = FACT_LINE.match(line)
        if f and f.group(1) in PREFIX_TYPE and f.group(1) + f.group(2) not in seen:
            fact = {
                "id": f.group(1) + f.group(2),
                "type": PREFIX_TYPE[f.group(1)],
                "date": f.group(4),
                "text": f.group(5),
            }
            if f.group(3):
                fact["pin"] = True
            mem["facts"].append(fact)
            mem["lines"].append(("fact", fact["id"]))
            seen.add(fact["id"])
        else:  # headings, comments, blank and hand-written lines, an older version's too: kept as-is
            mem["lines"].append(("raw", line))
    return mem


def _fact_line(f):
    return f"- [{f['id']}{'!' * bool(f.get('pin'))}] {f['date']} · {f['text']}"


def render(mem):
    """Lines in their original order. A new fact goes after the last fact of its type in its section; a missing heading
    is appended at the end."""
    lines = mem.get("lines") or empty(mem["project"])["lines"]
    facts, placed = {f["id"]: f for f in mem["facts"]}, {ref for kind, ref in lines if kind == "fact"}
    new = {}
    for f in mem["facts"]:
        if f["id"] not in placed:
            new.setdefault(TYPES[f["type"]][1], []).append(_fact_line(f))
    anchor, section = {}, None
    for i, (kind, ref) in enumerate(lines):
        if kind == "raw" and ref.startswith("## "):
            section = ref[3:].strip()
            anchor.setdefault(section, i)
        elif section in new and kind == "fact" and facts.get(ref, {}).get("type") == HEADING_TYPE.get(section):
            anchor[section] = i
    out = []
    for i, (kind, ref) in enumerate(lines):
        if kind == "raw":
            out.append(ref)
        elif ref in facts:
            out.append(_fact_line(facts[ref]))
        for heading in [h for h, at in anchor.items() if at == i and h in new]:
            out += new.pop(heading)
    tail = [x for heading, items in new.items() for x in ["", f"## {heading}"] + items]
    if tail:
        out = out[:-1] + tail + [""] if out and out[-1] == "" else out + tail
    return "\n".join(out)


def clip_words(text, n=MAX_WORDS, whole=False):
    """The first n words, redacted. With `whole` (a project fact), never cut mid-sentence: the cut falls on the last
    sentence end past the first third of those words, else the text runs on to its next sentence end, or its own end,
    within n * 3 // 2 words; a sentence longer than that is cut at n words and ends with "…"."""
    words = redact.redact(" ".join(str(text).split())).split()
    if not whole or len(words) <= n:
        return " ".join(words[:n])
    ends = [i + 1 for i, w in enumerate(words[: n * 3 // 2]) if w.rstrip("\"')`")[-1:] in (".", "!", "?")]
    cut = (
        max([i for i in ends if n // 3 < i <= n] or [0])
        or min([i for i in ends if i > n] or [0])
        or (len(words) if len(words) <= n * 3 // 2 else 0)
    )
    return " ".join(words[:cut]) if cut else " ".join(words[:n]) + "…"


def rule_of(text):
    """The rule a rules.md line states; the rest of its text is proof."""
    return text.split(" · ")[0]


def rule_proof(text):
    """A rules.md line's text -> (rule, [(quote, session)], [ids of every session that backed it], [tags])."""
    rule, *parts = text.split(" · ")  # ponytail: a quote holding " · " splits; quotes are cut to plain words first
    quotes, sids, tags = [], [], []
    for x in parts:
        m = re.fullmatch(r'"(.*)" \[([0-9a-zA-Z_~-]{1,140})\]', x)
        if m:
            quotes.append((m.group(1), m.group(2)))
        elif x.startswith("sessions "):
            sids = [y for y in x[9:].split(",") if y]
        elif x:
            tags.append(x)
    return rule, quotes, list(dict.fromkeys(sids + [q[1] for q in quotes])), tags


def proof_text(rule, quotes, sids, tags):
    """rule_proof's inverse: the newest 2 quotes, every session id (at most 12), then the tags."""
    return " · ".join(
        [rule]
        + [f'"{q}" [{s}]' for q, s in quotes[-2:]]
        + ([f"sessions {','.join(sids[-12:])}"] if sids and len(sids) > len(quotes[-2:]) else [])
        + tags
    )


BRIEF = re.compile(r"(?:Background|Task) \(from the session that started this one\)")  # written by an agent
PASTED = re.compile(r"(?s)<pasted_content[^>]*>.*?(?:</pasted_content>|\Z)")  # someone else's words


def user_words(text):
    """The batch's own U: entries, whitespace-normalised; never one starting with a <tag> (a <task-notification>
    subagent report carries tool and web text), nor a session's brief from the one that started it (an
    agent wrote it), nor text pasted into a message."""
    return [
        " ".join(PASTED.sub("", e[3:]).split())
        for e in re.split(r"\n(?=\S)", text)
        if e.startswith("U: ") and e[3:].strip()[:1] != "<" and not BRIEF.match(e[3:].lstrip())
    ]


def terms(text):
    """Lowercase words of 4+ chars, minus stopwords, counted: the one tokeniser for page scores and the topic index."""
    return Counter(w for w in re.findall(r"[a-z][a-z0-9_]{3,}", str(text).lower()) if w not in STOP)


def pages(pdir):
    """This project's topic pages, {slug: parse}, in slug order."""
    return {
        os.path.basename(p)[:-3]: parse(disk.read(p))
        for p in sorted(glob.glob(os.path.join(glob.escape(pdir), "topics", "*.md")))
    }


def topic_index(pg, n=8):
    """One line per page that has facts: slug, title (its first heading), fact count, last-touched date, top n terms."""
    return [
        f"- {s}: "
        + next((r[2:] for k, r in m["lines"] if k == "raw" and r.startswith("# ")), s)
        + f" ({len(m['facts'])} facts, {max(f['date'] for f in m['facts'])})"
        + "".join(f" · {w}" for w, _ in terms(" ".join(f["text"] for f in m["facts"])).most_common(n))
        for s, m in pg.items()
        if m["facts"]
    ]


def expire(mem, today, closed=None, ttl=True):
    """Open work only: a line untouched for OPEN_TTL_DAYS goes; so does one every PR of which has merged or closed
    (`closed(text)` -> the latest close date, or None) 3 days ago or more, if nothing touched it since. A pin never exempts a line from that: it locks the wording, the work is still done. It does exempt it from
    the other two: the OPEN_TTL_DAYS rule, and the cap, where the newest MAX_OPEN stay, lines whose PRs are all
    closed dropping first. `ttl` False (close_open): the closing rule only,
    since `today` is then the clock's date and not a session's: a project nobody has opened for a month keeps its
    open work until its next session."""
    t = dt.date.fromisoformat(today)
    cutoff, late = (t - dt.timedelta(days=OPEN_TTL_DAYS)).isoformat(), (t - dt.timedelta(days=CLOSED_DAYS)).isoformat()
    done = lambda f: closed(f["text"]) if closed and f["type"] == "open" else None  # noqa: E731
    why = mem.setdefault("gone", {})  # for the trash (edits.to_trash)
    for f in mem["facts"]:
        if f["type"] == "open" and (done(f) or "9") <= late and f["date"] <= done(f):
            why[f["id"]] = ("closed", None)
        elif f["type"] == "open" and ttl and f["date"] < cutoff and not f.get("pin"):
            why[f["id"]] = ("expire", None)
    mem["facts"] = [f for f in mem["facts"] if why.get(f["id"]) not in (("closed", None), ("expire", None))]
    over = sorted(
        (f for f in reversed(mem["facts"]) if f["type"] == "open"),  # same date: keep the later additions
        key=lambda f: (bool(f.get("pin")), not done(f), f["date"]),
        reverse=True,
    )[MAX_OPEN:]
    why.update((f["id"], ("open-cap", None)) for f in over if not f.get("pin"))
    mem["facts"] = [f for f in mem["facts"] if f.get("pin") or not any(f is x for x in over)]


def home(p):
    """A path with the home folder written as ~: shorter in every digest."""
    h = os.path.expanduser("~")
    return "~" + p[len(h) :] if p == h or p.startswith(h + "/") else p


def hand(mem, heading, n=None):
    """The bullets typed by hand (no id) under "## <heading>", in order: as typed, or redacted and cut to n words."""
    section, out = None, []
    for kind, ref in mem.get("lines") or []:
        if kind == "raw" and ref.startswith("## "):
            section = ref[3:].strip()
        elif kind == "raw" and section == heading and ref.startswith("- ") and ref[2:].strip():
            out.append(clip_words(ref[2:], n) if n else ref[2:].strip())
    return out


def span(start, end):
    s, e = transcripts.local(start), transcripts.local(end)
    return (f"{s:%H:%M}–{e:%H:%M}" if s.date() == e.date() else f"{s:%m-%d %H:%M}–{e:%m-%d %H:%M}") if s and e else ""


def clip_card(text, n):
    out, left = [], n
    for line in redact.redact(str(text)).splitlines():
        words = line.split()[:left]
        if words:
            out.append(" ".join(words))
            left -= len(words)
    return "\n".join(out)
