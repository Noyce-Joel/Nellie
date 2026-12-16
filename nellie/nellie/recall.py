"""Point-of-action recall, decided by code with no model call. Before an Edit or Write: the stored facts that name that
file (hook.sh matches recall.tsv in sh). On a prompt: the facts that share its rare identifiers (prompt(), over
recall.json). Both files are written with the digest (build); each fact is shown once a session (recall/<session>).
Before a Bash call: the rules you wrote with `ask: <command>` or `deny: <command>` (gates.tsv, gate())."""

import json
import os
import re
import shlex
import struct
import sys
import time
from collections import Counter

from nellie import config, continuation, disk, projects, redact

MAX_ITEMS, MAX_BYTES, ITEM_BYTES = 3, 600, 165
EDIT_HEAD = "Notes from past sessions that name this file (Nellie). Check them before you edit it:"
PROMPT_HEAD = "Notes from past sessions on what this prompt names (Nellie). Check them before you act:"
MIN_SCORE = 1.0  # sum of 1/df: one identifier no other fact has, or two that 2 facts share; tuned on half the bench
STRONG = re.compile(r"#\d+|[a-z][a-z0-9]+-\d+|.+/.+")  # a PR, a ticket or a path: enough alone; any other needs a 2nd
DECISION, AGE_FLOOR, AGE_DAYS = 1.25, 0.5, 365  # rank only, never past MIN_SCORE: a small boost; old counts half
NEVER = ("trash", "forgotten")  # topics/<these>.md hold removed lines: never matched or shown
STATE_DAYS = 7  # a session's recall/<id> file goes this long after its last write
# file names that mean a different file in every folder or tool: never matched by name alone
CLASH = {
    "memory.md",
    "readme.md",
    "plan.md",
    "spec.md",
    "todo.md",
    "status.md",
    "handover.md",
    "notes.md",
    "claude.md",
    "agents.md",
    "changelog.md",
    "index.ts",
    "index.js",
    "index.tsx",
    "__init__.py",
    "main.py",
    "package.json",
    "config.py",
    "utils.py",
    "page.tsx",
    "layout.tsx",
    "route.ts",
    "schema.ts",
    "types.ts",
}
TOKEN = re.compile(r"#\d+|(?<![\w/~.-])[A-Za-z0-9_][\w./-]*\w")  # not inside ~/... or /abs/...
FILE = re.compile(
    r"(?<![\w/~.-])(?:[\w.-]+/)*[\w-][\w.-]*\.[A-Za-z][A-Za-z0-9]{0,4}"
)  # a path or a name with an extension, not ~/ or /
STEM = re.compile(r"[a-z0-9]+(?:[-_][a-z0-9]+)+")  # partner-chat, sync_gmail_once: a file stem, if one file has it


def idents(text):
    """The identifiers a text names, lowercased: paths (and their parts that are names), snake_case, camelCase,
    dotted names, tickets (WORK-304) and PR numbers (#1838, .../pull/1838). Never a plain word."""
    out = {"#" + n for n in re.findall(r"/pull/(\d+)", text)}
    for t in TOKEN.findall(text):
        parts = [t] + (t.split("/") if "/" in t else [])
        for i, w in enumerate(parts):
            ok = (
                re.fullmatch(r"#\d{3,}|[A-Z][A-Z0-9]+-\d+", w)
                or i == 0
                and "/" in w
                and re.search(r"[A-Za-z]{2}", w)
                or "_" in w.strip("_")
                and re.search(r"[A-Za-z]", w)
                or re.match(r"[a-z]+[A-Z]", w)
                or len(re.findall(r"[a-z][A-Z]", w)) >= 2  # not GitHub, LinkedIn
                or "." in w
                and all(w.split("."))
                and re.search(r"[A-Za-z]{2}", w)
                and not re.match(r"v?\d", w)
            )
            if ok:
                out.add(w.lower())
    return out


def tracked(root):
    """Files git tracks under root, relative to it: root's own index, or each child repo's in a folder of repos
    (where a path two of them track, as clones of one repo do, is given once, as its path inside the repo).
    None when no index can be read. Read from .git/index itself: no git run, so it costs a few ms.
    ponytail: index versions 2 and 3 only (version 4 is opt-in and prefix-compressed): None, so no name matches."""
    out, found = [], False
    subs = [""] if os.path.exists(os.path.join(root, ".git")) else sorted(os.listdir(root))
    for sub in subs:
        g = os.path.join(root, sub, ".git")
        if os.path.isfile(g):  # a worktree or submodule: "gitdir: <path>"
            with open(g) as f:
                g = os.path.join(root, sub, f.read().strip()[len("gitdir: ") :])
        try:
            with open(os.path.join(g, "index"), "rb") as f:
                b = f.read()
        except OSError:
            continue
        if b[:4] != b"DIRC" or struct.unpack(">I", b[4:8])[0] not in (2, 3):
            return None
        n = struct.unpack(">I", b[8:12])[0]
        i, found = 12, True
        for _ in range(n):
            j = i + 62 + (2 if struct.unpack(">H", b[i + 60 : i + 62])[0] & 0x4000 else 0)
            e = b.index(b"\0", j)
            out.append(os.path.join(sub, b[j:e].decode("utf-8", "replace")))
            i += (e - i) // 8 * 8 + 8  # an entry is NUL-padded to a multiple of 8
    if subs != [""]:  # one path in two clones or worktrees of a repo is one file: its path inside the repo
        inner = [p.split("/", 1)[1] for p in out]
        n = Counter(inner)
        out = sorted({q if n[q] > 1 else p for p, q in zip(out, inner)})
    return out if found else None


def keys(texts, files):
    """Yield the edit keys for each fact. Scan tracked files once, retaining only matches for cited terms.
    A path is its own key unless multiple files end with it. A bare name or stem needs exactly one file."""
    mentions, names, wanted = [], {}, set()
    for text in texts:
        terms = {t for t in STEM.findall(text.lower()) if len(t) >= 8}
        for t in FILE.findall(text):
            t = re.sub(r"^(\.\.?/)+", "", t)
            name = t.rsplit("/", 1)[-1].lower()
            names.setdefault(name, set()).add(t)
            terms.add(t if "/" in t else name)
        mentions.append(terms)
        wanted.update(terms)

    matches = {}

    def record(term, key):
        if term in wanted:
            matches[term] = key if term not in matches else None  # ambiguous, even if the first was an exact path

    for path in files or ():
        name = os.path.basename(path).lower()
        record(name.partition(".")[0], path)
        if name not in names:
            continue
        if name not in CLASH and len(names[name]) == 1:  # no other path in the facts shares this name
            record(name, path)
        parts = path.split("/")
        for i in range(len(parts) - 1):
            suffix = "/".join(parts[i:])
            record(suffix, suffix)

    for terms in mentions:
        yield {k for t in terms if (k := matches.get(t, t if "/" in t else None))}


def _item(f):
    """ "- [id date] text", clipped so that a header and 3 items stay within MAX_BYTES."""
    s = f"- [{f['id']} {f['date']}] {f['text']}".encode()
    return s.decode() if len(s) <= ITEM_BYTES else s[: ITEM_BYTES - 3].decode("utf-8", "ignore") + "..."


def build(pdir, root, facts):
    """Write recall.tsv ("<path suffix>\\t<id>\\t<JSON-escaped item>", 3 at most a suffix: decisions and gotchas,
    then open work, newest first) and recall.json (identifiers -> facts, for prompt()), from open work, decisions and
    gotchas: never an overview line. Old sessions' recall/ files go."""
    facts = sorted(
        (dict(f, text=redact.redact(f["text"])) for f in facts if f["type"] in ("open", "decision", "gotcha")),
        key=lambda f: (f["type"] == "open", -int(f["date"].replace("-", ""))),
    )
    try:
        files = tracked(root)
    except (OSError, ValueError, struct.error):
        files = None
    paths = keys((f["text"] for f in facts), files)
    rows, per, terms = [], {}, {}
    for i, (f, matches) in enumerate(zip(facts, paths)):
        for k in sorted(matches):
            if per.setdefault(k, 0) < MAX_ITEMS:
                per[k] += 1
                rows.append(f"{k}\t{f['id']}\t{json.dumps(_item(f), ensure_ascii=False)[1:-1]}\n")
        if not f["text"].startswith("You:"):  # the user's own to-dos: in the digest, not for the agent's next step
            for t in idents(f["text"]):
                terms.setdefault(t, []).append(i)
    disk.atomic_write(os.path.join(pdir, "recall.tsv"), "".join(rows))
    idx = {"terms": terms, "facts": [[f["id"], f["date"], f["type"], _item(f)] for f in facts]}
    disk.atomic_write(os.path.join(pdir, "recall.json"), json.dumps(idx, ensure_ascii=False))
    d = os.path.join(config.M, "recall")
    for x in os.listdir(d) if os.path.isdir(d) else ():
        p = os.path.join(d, x)
        if time.time() - os.path.getmtime(p) > STATE_DAYS * config.DAY_S:
            os.remove(p)


def _emit(text):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": text}}))


def prompt(key):
    """UserPromptSubmit: answer an explicit pickup request even before recall.json exists.
    Otherwise, up to 3 facts whose identifiers the prompt names, if their rarity among the store's facts
    (the sum of 1/df, df the facts with that identifier) reaches MIN_SCORE, else nothing. Ranked by it x1.25 for a
    decision, x down to half for age: these break ties, they never let a weak match through."""
    try:
        ev = json.load(sys.stdin)
        if not isinstance(ev, dict) or not key or os.path.basename(key) != key or key in (".", ".."):
            return
        sid = ev.get("session_id") or ""
        if not re.fullmatch(r"[\w-]+", sid) or projects.hook_blocked(key, ev):
            return
        source = continuation.request(ev.get("prompt"))
        if source:
            text = continuation.context(key, ev, source)
            if text:
                _emit(text)
            return
        index = os.path.join(config.M, "projects", key, "recall.json")
        if os.path.getmtime(index) < os.path.getmtime(__file__):  # never show indexes built before redaction
            return
        with open(index, encoding="utf-8") as f:
            idx = json.load(f)
        state = os.path.join(config.M, "recall", sid)
        seen = set(disk.read(state).split())
        score, hits = {}, {}
        for t in idents(str(ev.get("prompt") or "")):
            post = idx["terms"].get(t, ())
            for i in post:
                score[i] = score.get(i, 0) + 1 / len(post)
                hits.setdefault(i, []).append(t)
        today = time.time() / config.DAY_S
        ranked = []
        for i, s in score.items():
            fid, date, kind, item = idx["facts"][i]
            age = today - time.mktime(time.strptime(date, "%Y-%m-%d")) / config.DAY_S
            ts = [t for t in hits[i] if not any(t != u and t in u for u in hits[i])]  # a path's parts count once
            if s >= MIN_SCORE and (len(ts) > 1 or STRONG.fullmatch(ts[0])) and fid not in seen:
                ranked.append(
                    (-s * (DECISION if kind == "decision" else 1) * max(AGE_FLOOR, 1 - age / AGE_DAYS), fid, item)
                )
        top = sorted(ranked)[:MAX_ITEMS]
        if top:
            os.makedirs(os.path.dirname(state), exist_ok=True)
            with open(state, "a") as f:
                f.write("".join(fid + "\n" for _, fid, _ in top))
            text = "\n".join([PROMPT_HEAD] + [x for _, _, x in top])
            _emit(text)
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError):  # bad index/state or payload
        pass


GATE = re.compile(r"`(ask|deny): ([^`]+)`")  # in a rule you wrote: `ask: git push`, `deny: rm -rf`
HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n.*?\n\s*\2[ \t]*(?=\n|$)", re.S)  # its body is text
SEP = set(";&|()\n")


def gates(path, rules):
    """gates.tsv ("<ask|deny>\\t<command words>\\t<JSON-escaped reason>"), from `rules` ([(path, parsed rules.md)]):
    only an active rule you typed or edited (pinned), never a candidate or a line Nellie wrote. None: no file, so
    hook.sh starts no Python before a Bash call."""
    rows = [
        (d, " ".join(pat.split()), f"Nellie rule {f['id']}: " + text.split(" · ")[0])
        for _, m in rules
        for f in m["facts"]
        if f["type"] == "rule" and f.get("pin")
        for text in [redact.redact(f["text"])]
        for d, pat in GATE.findall(text)
        if pat.split()
    ]
    rows = [f"{d}\t{pat}\t{json.dumps(why, ensure_ascii=False)[1:-1]}\n" for d, pat, why in rows]
    if rows:
        disk.atomic_write(path, "".join(rows))
    elif os.path.exists(path):
        os.remove(path)


def commands(cmd):
    """The simple commands of a shell line, as word lists: split at ; & | ( ) and newlines, a quoted string one word,
    heredoc bodies and # comments dropped."""
    cmd = HEREDOC.sub("", cmd.replace("\\\n", " "))
    try:
        lex = shlex.shlex(cmd, posix=True, punctuation_chars="".join(SEP))
        lex.whitespace, lex.whitespace_split, lex.commenters = " \t\r", True, ""
        toks = list(lex)
    except ValueError:  # an unclosed quote: plain words
        toks = re.findall(r"[;&|()\n]+|[^\s;&|()]+", cmd)
    out, cur, note = [], [], False
    for t in toks + ["\n"]:
        if t and set(t) <= SEP:
            out.append(cur)
            cur, note = [], note and "\n" not in t
        elif note or t.startswith("#"):  # ponytail: a quoted "#..." word is taken for a comment too
            note = True
        else:
            cur.append(t)
    return [c for c in out if c]


def matches(cmd, words):
    """True when `words` run in a simple command of `cmd`, the first by its base name: git push in `cd a && git push`,
    `xargs rm -rf`, `sudo /usr/bin/git push x`; never git pushd, nor "git push" inside quotes or a heredoc.
    ponytail: words, not shell grammar: `echo git push` fires, `git -C dir push` and `bash -c '...'` don't."""
    n = len(words)
    return any(
        os.path.basename(c[i]) == words[0] and c[i + 1 : i + n] == words[1:]
        for c in commands(cmd)
        for i in range(len(c))
    )


def gate(path):
    """PreToolUse on Bash: the first deny, else ask, whose words run in a simple command of the call, with its rule as
    the reason. Nothing for no match or a bad payload, so the next check (the read approval) or Claude Code decides."""
    try:
        ev = json.load(sys.stdin)
        cmd = ev["tool_input"]["command"]
        key = os.path.basename(os.path.dirname(path)) if os.path.dirname(path) != config.M else None
        if projects.hook_blocked(key, ev):
            return
        with open(path, encoding="utf-8") as f:
            rows = [x.split("\t", 2) for x in f.read().splitlines()]
        hit = sorted((d != "deny", why) for d, pat, why in rows if matches(cmd, pat.split()))
        if hit and not config.disabled():
            d, why = ("deny" if not hit[0][0] else "ask"), json.loads(f'"{hit[0][1]}"')
            print(
                json.dumps(
                    {
                        "hookSpecificOutput": {
                            "hookEventName": "PreToolUse",
                            "permissionDecision": d,
                            "permissionDecisionReason": redact.redact(why),
                        }
                    }
                )
            )
    except (OSError, ValueError, KeyError, TypeError):
        pass
