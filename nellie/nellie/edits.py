"""Changes to a memory file: the model's ops applied, your hand edits kept (settle), what you deleted kept gone
(tombstones), and the one write every change goes through (commit_file), which bins what it drops (trash.md)."""

import datetime as dt
import glob
import os
import re
import sys
import unicodedata

from nellie import disk, memory

TOMB_LINE = re.compile(r"^- (\d{4}-\d{2}-\d{2}) · (.+)$")
FORGOTTEN_NEW = "# Lines you deleted. Nellie never adds these again. Delete a line here to allow it.\n"
TRASH_NEW = (
    "# Lines Nellie took out or rewrote: date · why [by replacement id or session] · file · the old line.\n"
    "# Never shown or sent to a model. To restore one, copy the old line back into its file.\n"
)
RECENT_TRASH_BYTES = 256 << 10
RETIRED = re.compile(
    r"(?m)^- \d{4}-\d\d-\d\d · (?:completed|cancelled) on (\d{4}-\d\d-\d\d) by \S+ · memory\.md · "
    r"- \[o(\d{1,12})\] \d{4}-\d\d-\d\d · (.+)$"
)

ANCHOR = re.compile(r"#\d+\b|\b[A-Z]{2,}-\d+\b")  # a PR number, a ticket key
NOTE = re.compile(
    r" \((?:#\d+ (?:merged \d{4}-\d\d-\d\d|closed unmerged)|[0-9a-f]{7,40} pushed)\)"
)  # pr_status's notes
OWNERS = ("You", "Agent", "Waiting")


def _owner(text):
    name, colon, _ = text.partition(":")
    return name if colon and name in OWNERS else None


def same_owner(f, op):
    """A model cannot turn an open id into another type or another person's task via either owner or text."""
    who = _owner(f["text"])
    return op.get("type") in (None, "open") and (
        not who or op.get("owner") in (None, who.lower()) and _owner(str(op.get("text") or "").strip()) in (None, who)
    )


def repeats(text, facts):
    """Owned tasks must match exactly. Otherwise: the same words; or the two share 70% of the shorter one's terms()
    (5 terms at least); or, for legacy unowned tasks, a PR number or ticket key and a third of them. Never a pinned fact.
    ponytail: word overlap, not meaning; two facts on one subject that differ in a few words would merge, so the bar
    is high and short facts never match."""
    t, a = set(memory.terms(text)), set(ANCHOR.findall(text))
    for f in facts:
        if f.get("pin"):
            continue
        if f["type"] == "open" and (_owner(text) or _owner(f["text"])):
            if text == f["text"]:
                return f
            continue  # different actions or repos can share even the same PR number
        u = set(memory.terms(f["text"]))
        share = len(t & u) / min(len(t), len(u)) if t and u else 0
        if (
            text.lower() == f["text"].lower()
            or min(len(t), len(u)) >= 5
            and share >= 0.7
            or f["type"] == "open"
            and a & set(ANCHOR.findall(f["text"]))
            and share >= 0.34
        ):
            return f
    return None


def gone(mem, f, why, by=None):
    """Note why `f` leaves `mem` or loses its text (to_trash() files it); `why` None: its text is kept elsewhere (a move)."""
    mem.setdefault("gone", {})[f["id"]] = (why, by)


def _finished(task, quote):
    """Match a direct past-tense report to the whole action, including each qualifier, path and number.
    Deliberately narrow: shared keywords, or even a shared PR number, do not establish completion."""

    def words(text):
        return [w for w in text.replace("`", "").split() if w not in ("a", "an", "the", "The")]

    def past(verb):
        irregular = {"run": "ran", "rerun": "reran", "send": "sent", "write": "wrote", "build": "built"}
        verb = verb.lower()
        if re.search("[^aeiou]y$", verb):
            return verb[:-1] + "ied"
        return irregular.get(verb, verb.removesuffix("e") + "ed")

    want = words(task)
    passive = re.fullmatch(r"(.+) (?:is|are|was|were|has been|have been) (\w+(?: and \w+)?)", quote)
    active = re.sub(r"(?i)^(?:i|we)(?: have|['’]ve)? (?:already |just )?", "", quote)
    said = words(passive[2] + " " + passive[1] if passive else active)
    return (
        len(want) >= 2
        and len(want) == len(said)
        and all(
            past(a) == b.lower() if i == 0 or want[i - 1] in ("and", "then") else a == b
            for i, (a, b) in enumerate(zip(want, said))
        )
    )


def _confirmed(original, op, excerpt):
    """Match a whole sentence from the last exchange. Read its context even if the quote omits a qualification."""
    owner, _, task = original["text"].partition(": ")
    cancel, quote = op["op"] == "delete", op.get("quote")
    role = "U" if cancel else {"You": "U", "Agent": "A"}.get(owner)
    if not role or not isinstance(quote, str) or not quote.strip():
        return False
    entries = re.split(r"\n(?=\S)", excerpt)
    start = next((i for i in reversed(range(len(entries))) if entries[i].startswith(role + ": ")), None)
    if start is None or any(not x.startswith("A: ") for x in entries[start + 1 :]):
        return False
    row = entries[start]
    if role == "U" and not memory.user_words(row):
        return False
    statement = " ".join(row[3:].split())
    quote, task = quote.strip().rstrip(".!"), task.rstrip(".!")
    if cancel:
        if statement.rstrip(".!") != quote:
            return False
        match = re.fullmatch(r"(?i)(?:please )?(?:cancel|drop|remove|delete|forget) (?:task )?(.+)", quote)
        match = match or re.fullmatch(r"(?i)(?:task )?(.+) is (?:obsolete|no longer needed)", quote)
        return bool(match and match[1] == original["id"])  # two owners can have the same task
    # An arbitrary later sentence can retract a report without any recognizable negation.
    whole = statement.rstrip(".!") == quote
    statement = re.sub(r"(?i)(?<=[.!]) No (?:issues|errors)(?: found)?[.!]?$", "", statement)
    if whole:
        quote = statement.rstrip(".!")
    if re.split(r"(?<=[.!?])\s+", statement)[-1].rstrip(".!") != quote:
        return False
    turns = " ".join([statement] + [x[3:] for x in entries[start + 1 :]])
    if re.search(
        r"(?i)\?|<pasted_content|\[(?:private|redacted)\]|\b(?:not|never|no|if|but|except|still|unless|"
        r"skip\w*|fail\w*|partial\w*|incomplete|pending|reopen\w*|actually|correction|wrong|again|"
        r"undo|undone|revert\w*|rolled back|broken|remaining|scratch that|take that back)\b|n['’]t\b",
        turns,
    ):
        return False
    return _finished(task, quote)


def retire(mem, op, original, today, excerpt, sid):
    """Close only an unchanged open item, after updates. A weekly tidy has no evidence except exact duplicates."""
    if original.get("pin") or original["date"] > today or original not in mem["facts"]:
        return False
    cancel = op["op"] == "delete"
    if sid is None:
        if not cancel or sum(f["text"] == original["text"] for f in mem["facts"] if f["type"] == "open") < 2:
            return False
    elif not _confirmed(original, op, excerpt):
        return False
    # The trash row's first date controls retention. Record the evidence day separately for out-of-order summaries.
    why = "cancelled" if cancel else "completed"
    gone(mem, original, f"{why} on {today}" if sid else "consolidate-delete", sid)
    mem["facts"].remove(original)
    return True


def recent_tasks(path, today):
    """On allocation only, reserve recent retired ids for restoration. A newer retirement also rules out a
    catch-up add of precisely the same owned task. Same-day or subsequent sessions can reopen it."""
    try:
        with open(os.path.join(_folder(path), disk.TRASH), "rb") as f:
            size = f.seek(0, os.SEEK_END)
            f.seek(max(0, size - RECENT_TRASH_BYTES - 1))
            tail = f.read(RECENT_TRASH_BYTES + 1)
    except FileNotFoundError:
        return 0, set()
    if size > RECENT_TRASH_BYTES:
        tail = tail.partition(b"\n")[2]  # discard a partial row
    floor, retired = 0, set()
    for day, num, text in RETIRED.findall(tail.decode("utf-8", errors="replace")):
        floor = max(floor, int(num))
        if day > today:
            retired.add(text)
    return floor, retired


def to_trash(before, after, why, key=str):
    """Append to the trash.md of its file's folder every line of `before` ([(path, fact)], as a commit read them)
    whose text (`key` of it) is not in `after` (the texts about to be written): today, `why` ({id: (why, by)}, gone();
    "removed" if no path said), the file and the old line, verbatim. Called before the write: a crash between leaves a
    line in both places, never in neither."""
    rows = {}
    for p, f in before:
        w, by = why.get(f["id"], ("removed", None))
        if w and key(f["text"]) not in after:
            d = _folder(p)
            rows.setdefault(os.path.join(d, disk.TRASH), []).append(
                f"- {disk.utc_today()} · {w}{' by ' + by if by else ''} · {os.path.relpath(p, d)} · {memory._fact_line(f)}\n"
            )
    for tp, new in rows.items():
        disk.atomic_write(tp, (disk.read(tp) or TRASH_NEW) + "".join(new))


def cap(mem, n, kind=None):
    """Drops the oldest-touched facts (of `kind`, if given) beyond the newest n; returns how many went. Never a pinned
    one: it is yours, and takes one of the n places. For equal dates, retain the later additions first."""
    mine = [f for f in mem["facts"] if kind in (None, f["type"])]
    pins = sum(bool(f.get("pin")) for f in mine)
    old = sorted((f for f in reversed(mine) if not f.get("pin")), key=lambda f: f["date"], reverse=True)[
        max(0, n - pins) :
    ]
    mem["facts"] = [f for f in mem["facts"] if f not in old]
    for f in old:
        gone(mem, f, "cap")
    return len(old)


def apply_ops(mem, ops, today, guard=None, floor=0, tombs=(), src="distill", retired=()):
    """Apply model ops in place. Code, not the model, enforces ids and the word limit. `guard` maps each fact id to
    the text the model saw: an update or delete of a fact whose text has changed since (a hand edit made while the
    model ran) is dropped, and so is one of a pinned fact, always. New ids start above `floor`. An add or update whose
    text would bring back one of `tombs` (the lines you deleted, tombstones()) is refused and logged. What a delete,
    update or twin takes is noted for the trash as `src`-delete and so on (gone()); a delete with "moved" (distill's
    move, the text its new page holds) only if that text differs. Older evidence cannot supersede or remove a
    newer fact. Weekly tidying preserves the dates of decisions and gotchas. Returns (applied, rejected)."""
    by_id = {f["id"]: f for f in mem["facts"]}
    nums = [int(f["id"][1:]) for f in mem["facts"] if f["id"][1:].isdigit()]
    next_n = max(nums + [floor]) + 1
    applied = rejected = 0
    for op in ops or []:
        op = op if isinstance(op, dict) else {}
        kind, f, text = op.get("op"), by_id.get(op.get("id")), op.get("text", "")
        text, kept = NOTE.sub("", str(text)), f["text"].split(": ")[0] if f and f["type"] == "open" else ""
        if (
            kind in ("add", "update")
            and "open" in (op.get("type"), f and f["type"])
            and text
            and not text.startswith(tuple(o + ":" for o in OWNERS))
        ):  # who owes the next step, first
            who = str(op.get("owner") or "").capitalize() if kind == "add" or op.get("owner") else kept
            text = f"{who}: {text}" if who in OWNERS else text
        if op.get("type") == "overview" or f and f["type"] == "overview":  # the one model line: "What", added once
            if (
                op.get("type") != "overview"
                or kind not in ("add", "update")
                or not text
                or any(x["type"] == "overview" and x["text"].startswith("What:") for x in mem["facts"])
            ):
                rejected += 1  # a model never rewrites or deletes an overview line
                continue
            kind, f = (
                "add",
                None,
            )  # asked what the project is, some answers come as an "update" of another line: a new one
            # what it is, not its decisions
            text = "What: " + memory.clip_words(re.sub(r"(?i)^what:\s*", "", text), 15, True)
        text = memory.clip_words(text, memory.MAX_WORDS, True)
        if kind == "add" and op.get("type") == "open" and text in retired:
            rejected += 1
            continue
        hit = tombstoned(text, tombs) if tombs and kind in ("add", "update") and text else None
        if hit:  # you deleted that line: it stays gone, whatever the wording. stderr is nellie.log
            print(f"nellie: tomb: {text} <- {hit}", file=sys.stderr)
            rejected += 1
            continue
        twin = (
            repeats(text, [x for x in mem["facts"] if x["type"] == op.get("type")])
            if kind == "add" and op.get("type") in ("open", "decision", "gotcha") and text
            else None
        )
        target = twin if kind == "add" else f
        if target and target["date"] > today:
            rejected += 1
            continue
        date = target["date"] if target and src == "consolidate" and target["type"] in ("decision", "gotcha") else today
        if twin:  # said again in new words: the stored line is replaced, never doubled
            gone(mem, twin, src + "-twin", twin["id"])
            twin["text"], twin["date"] = text, date
        elif kind == "add" and op.get("type") in memory.TYPES and text:
            f = {"id": memory.TYPES[op["type"]][0] + str(next_n), "type": op["type"], "date": today, "text": text}
            next_n += 1
            mem["facts"].append(f)
            by_id[f["id"]] = f
        elif (
            f
            and kind in ("update", "delete")
            and (f.get("pin") or guard is not None and guard.get(f["id"]) != f["text"])
        ):
            rejected += 1  # pinned: the line is yours. Only a touch dates it
            continue
        elif f and kind == "delete":
            moved = op.get("moved")
            gone(
                mem, f, None if moved == f["text"] else f"{src}-update" if moved else f"{src}-delete", moved and f["id"]
            )
            mem["facts"].remove(f)
            del by_id[f["id"]]
        elif f and kind == "update" and text:
            gone(mem, f, src + "-update", f["id"])
            f["text"], f["date"] = text, date
        elif f and kind == "touch":
            f["date"] = date
        else:
            rejected += 1
            continue
        applied += 1
    return applied, rejected


def memory_files(d):
    """The files of one folder (the store's root, or a project's) that hold lines: rules.md, profile.md, memory.md and
    the topic pages."""
    return [
        p for p in [os.path.join(d, n) for n in (disk.RULES_MD, disk.USER_MD, "memory.md")] if os.path.isfile(p)
    ] + sorted(glob.glob(os.path.join(glob.escape(d), "topics", "*.md")))


def _folder(path):
    """The folder a memory file belongs to: its own, or the one that holds the topics/ a page is in."""
    d = os.path.dirname(path)
    return os.path.dirname(d) if os.path.basename(d) == "topics" else d


def tombstones(path):
    """The lines you deleted from the files of `path`'s folder (its forgotten.md): their text, as Nellie last wrote it."""
    return [
        m.group(2)
        for m in map(TOMB_LINE.match, disk.read(os.path.join(_folder(path), disk.FORGOTTEN)).split("\n"))
        if m
    ]


def _plain(text):
    value = unicodedata.normalize("NFC", memory.rule_of(str(text)).casefold())
    # Some scripts use combining marks for vowels even in NFC. Dropping them can merge unrelated words.
    words = "".join(c if c.isalnum() or unicodedata.category(c).startswith("M") else " " for c in value)
    return " ".join(words.split())


def tombstoned(text, tombs):
    """The line you deleted (one of `tombs`) that `text` would bring back, or None: the same words, whatever the case
    and punctuation; a rule's proof is never compared. A re-wording gets through: delete it again."""
    t = _plain(text)
    return next((old for old in tombs if _plain(old) == t), None) if t else None


def top_id(path):
    """The highest id number in `path`'s scope: the files of its folder and, for a rules.md, every rules.md of the
    store, so a session's view of the global and its project's rules never holds one id twice."""
    d = _folder(path)
    files = memory_files(d) + [path]
    if os.path.basename(path) == disk.RULES_MD:
        store = os.path.dirname(os.path.dirname(d)) if os.path.basename(os.path.dirname(d)) == "projects" else d
        files += [os.path.join(store, disk.RULES_MD)] + disk.store_glob(store, disk.RULES_MD)
    return max([0] + [int(n) for p in files for n in re.findall(r"(?m)^- \[[a-z](\d+)!?\]", disk.read(p))])


def held(f, prev):
    """A line you pinned, or edited since Nellie last wrote it: `prev` is {id: text} of .last. A line .last lacks
    counts as Nellie's."""
    return bool(f.get("pin")) or prev.get(f["id"], f["text"]) != f["text"]


def settle(mem, last, today, path):
    """ "Edits stick": what you did to a memory file by hand since Nellie last wrote it, made to last. `mem` is the
    file's fresh parse; `last` the parse of Nellie's copy of it (.last), or None if there is none, when only the first
    applies (Nellie can't tell an edit or a delete without it).
    - A bullet you typed with no [id], under a heading that holds facts ("## Rules", "## Open work", "## About you",
      a page's "## Decisions"…), is adopted where it stands: the next id of its project, today's date, pinned. Under any
      other heading it stays as typed.
    - A line whose text you changed is pinned (`!`) and counts as touched today. No model call rewrites, drops or
      evicts a pinned line; delete the `!` to hand it back.
    - A line you deleted goes to forgotten.md, once: no model call adds it again (tombstoned).
    `last` is brought in step with the edits, so a caller's own "differs from .last" check finds nothing left.
    Returns True if anything changed."""
    changed, section, n = False, None, None
    for i, (kind, ref) in enumerate(mem["lines"]):
        if kind == "raw" and ref.startswith("## "):
            section = ref[3:].strip()
        elif (
            kind == "raw"
            and ref.startswith("- ")
            and ref[2:].strip()
            and not memory.FACT_LINE.match(ref)
            and section in memory.HEADING_TYPE
        ):  # not a second line with an id the file has twice
            if n is None:
                n = top_id(path)
                if os.path.basename(path) == "memory.md":
                    n = max(n, recent_tasks(path, today)[0])
            n += 1
            f = {
                "id": memory.TYPES[memory.HEADING_TYPE[section]][0] + str(n),
                "type": memory.HEADING_TYPE[section],
                "date": today,
                "text": ref[2:].strip(),
                "pin": True,
            }
            mem["facts"].append(f)
            mem["lines"][i] = ("fact", f["id"])
            changed = True
    prev = {f["id"]: f for f in last["facts"]} if last else {}
    for f in mem["facts"]:
        p = prev.pop(f["id"], None)
        if p and p["text"] != f["text"]:
            f["pin"], f["date"], p["text"], changed = True, max(f["date"], today), f["text"], True
    if prev:  # in Nellie's copy, gone from the file: you deleted them
        fp = os.path.join(_folder(path), disk.FORGOTTEN)
        have = disk.read(fp)
        new = [f["text"] for f in prev.values() if f" · {f['text']}\n" not in have]
        if new:  # the clock's date, not a late session's: housekeeping drops a tombstone by its age
            day = disk.utc_today()
            disk.atomic_write(fp, (have or FORGOTTEN_NEW) + "".join(f"- {day} · {t}\n" for t in new))
        last["facts"] = [f for f in last["facts"] if f["id"] not in prev]
        changed = True
    return changed


def settle_file(path, today):
    """settle() for one file on disk, outside a commit: at a job's start, and before a digest is shown. The file and
    Nellie's copy are written only if something changed. Returns True if it did."""
    before, md, last_md = disk.stat(path), disk.read(path), disk.read(disk.last_written_path(path))
    if not md:  # no file, or an empty one: a reset, not a delete of every line
        return False
    mem, last = memory.parse(md), memory.parse(last_md) if last_md else None
    day = min(
        today, dt.datetime.utcfromtimestamp(before[0] / 1e9).date().isoformat()
    )  # the day you saved it, if earlier
    if not settle(mem, last, day, path) or disk.stat(path) != before:  # saved again meanwhile: the next pass takes it
        return False
    disk.atomic_write(path, memory.render(mem))
    # Record the first adoption too. Without an earlier copy, pre-tagged unpinned lines have unknown
    # ownership. Keep them out of the baseline so a hand-written rule cannot become model-editable.
    own = mem if last else dict(mem, facts=[f for f in mem["facts"] if f.get("pin")])
    disk.atomic_write(disk.last_written_path(path), memory.render(own))
    return True


def settle_all(folders, today):
    """settle_file() for every memory file of `folders` (the store's root, project folders) saved since Nellie last
    wrote it. Call under the state lock. Returns how many files changed. A file that can't be read is left alone."""
    n = 0
    for p in [p for d in folders for p in memory_files(d)]:
        if (disk.stat(p) or (0,))[0] > (disk.stat(disk.last_written_path(p)) or (0,))[0]:
            try:
                n += settle_file(p, today)
            except (OSError, ValueError):
                pass
    return n


def commit_file(path, default_md, apply, today, project=""):
    """The commit steps for one file: apply(mem, last) -> (result, mem to save as .last) on a fresh parse
    whose hand edits since Nellie's last write are made to stick first (settle); the file is re-read if it changed
    meanwhile, then written with its .last. Every line the write would drop or rewrite goes to trash.md first (to_trash):
    no path loses a line's text. Returns the result.
    ponytail: a crash between the two writes leaves .last a write behind, and what that write removed is then taken
    for your delete (a tombstone you can remove from forgotten.md)."""
    for _ in range(3):  # re-read if saved meanwhile; a 3rd change is written over (ponytail)
        before, md = disk.stat(path), disk.read(path)
        mem, last_md = memory.parse(md or default_md, project), disk.read(disk.last_written_path(path))
        last = memory.parse(last_md) if last_md else None
        if md:  # a file that is gone is a reset, not a delete of every line
            settle(mem, last, today, path)
        was = [(path, dict(f)) for f in mem["facts"]]
        res, own = apply(mem, last)
        if disk.stat(path) == before:
            break
    out = memory.render(mem)
    to_trash(was, {f["text"] for f in memory.parse(out)["facts"]}, mem.get("gone", {}))  # what it takes, kept first
    disk.atomic_write(path, out)
    disk.atomic_write(disk.last_written_path(path), memory.render(own))
    return res
