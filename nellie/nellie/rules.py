"""rules.md: the model nominates rules, this code decides which become active."""

import os
import re
import sys

from nellie import digest, disk, edits, memory, redact

RULES_NEW = f"# Rules: how your agent must work\n{memory.COMMENT}\n\n## Rules\n\n## Candidates\n"


MARK = re.compile(
    r"(?i)\b(?:always|never|from now on|in future|going forward|every time|whenever|remember|save a memory|"
    r"by default|(?:don't|do not) ever)\b"
)  # the user's own words for "this is standing"
# gate 4: an auto-captured rule may shape or restrict what the agent does; one
# that starts by telling it to take an outward action is the user's to add (their own standing word, or by hand).
ACTS = re.compile(
    r"(?i)^(?:when [^,]+, )?(?:commit|push|merge|deploy|publish|release|send|post|delete|remove|create|"
    r"open|start|hand|ensure every|make sure every)\b"
)
# said in one session and tied to "this <thing>" ("always winsorise for this plot"): a one-off, however it is worded,
# until a second session says it. "this repo" and its kin name a place, not a task. Added after
# three such one-offs had become rules. ponytail: English only, and "this" as a pronoun slips by
TASK = re.compile(
    r"(?i)\b(?:this|these) (?!repo\b|repository\b|project\b|codebase\b|app\b|workspace\b|monorepo\b|package\b|"
    r"service\b|site\b|team\b|org\b|company\b|is\b|was\b|will\b|would\b|should\b|has\b|one\b|time\b|way\b|"
    r"and\b|or\b|but\b|to\b|in\b|so\b|as\b|it\b)[a-z]+"
)
HELD_TASK = "held: this task"
HELD_ACTS = "held: acts"
REVOKE = re.compile(
    r"(?i)^(?:please )?(?:delete|remove|drop|forget|revoke|retire|rescind) "
    r"(?:(?:the|my|this|that) )?(?:(?:learned|standing) )?(?:rule|instruction|candidate|[rk]\d+)\b"
)


def _revokes(f, quote, line):
    """Require a direct request in the user's own words. A clipped negation or a reference to another rule fails."""
    if not line.startswith(quote) or not REVOKE.match(quote) or "?" in line:
        return False
    ids = re.findall(r"\b[rk]\d+\b", line.lower())
    if ids:
        return ids == [f["id"]] and f["id"] in re.findall(r"\b[rk]\d+\b", quote.lower())
    return bool(memory.terms(memory.rule_of(f["text"])) & memory.terms(REVOKE.sub("", quote)))


def _rules_files(store, here):
    """{scope: path}: "" is `store`/rules.md; `here` ((key, path), a session's project) its own rules.md."""
    return {"": os.path.join(store, disk.RULES_MD), here[0]: here[1]}


def rules_text(store, here):
    """<rules> for a model: the global rules.md's lines and one project's (`here`), Rules and Candidates, each with its
    id, where it applies and how many sessions back it. Never the proof."""
    out = ""
    for scope, path in _rules_files(store, here).items():
        for f in memory.parse(disk.read(path))["facts"]:
            if f["type"] in ("rule", "candidate"):
                rule, _, sids, _ = memory.rule_proof(f["text"])
                out += f"- [{f['id']}] {f['type']}, {scope or 'every project'} · {rule} ({len(sids)} sessions)\n"
    return f"<rules>\n{redact.redact(out)}</rules>\n"


def commit(store, ops, lines, today, here):
    """Apply a session's rule ops; this code, not the model, decides what is shown. `lines`:
    {session reference: (project key, [the user's lines])}. `here` ((key, path)) is the session's own project: its adds land there.
    1 a quote counts only if it is 3+ words found in a line of the session it names;
    2 a rule about communication is active with quotes from 2+ sessions. Any rule is active on a line that holds a
      standing marker ("told", if the model also said so), or when a session's model calls it told
      or corrected ("corrected": the user's marker is missing, so gate 4 still applies). Else it is a candidate:
      repetition alone never makes a workflow or codebase rule, since what recurs there is as often a task as a rule
      ("do this in a worktree", 6 sessions);
    3 it is global when it is about communication and 2+ sessions back it, or its quotes come from 2+ projects; else it
      belongs to the project it was said in. The model never picks;
    4 ACTS: an active rule that starts by telling the agent to act is held as a candidate, unless told;
    5 TASK: a rule from one session whose quote is tied to "this <thing>" is held as a candidate, told or not;
    6 a pinned line, or one edited by hand since Nellie wrote it, is never touched, deleted or moved; a rule you
      deleted (forgotten.md, the store's or its project's) is never added again. Nothing expires or is demoted.
    Returns (applied, rejected)."""
    ops = [o for o in ops or [] if isinstance(o, dict)]
    paths = _rules_files(store, here)
    for (
        p
    ) in paths.values():  # your edits first: an edited rule is pinned, a typed one adopted, a deleted one stays gone
        edits.settle_file(p, today)
    tombs = {k: edits.tombstones(p) for k, p in paths.items()}
    # ids are unique across the store's rules files
    floor = edits.top_id(paths[""])
    for _ in range(3):  # as _commit_file: re-read if a file was saved meanwhile
        before = {p: disk.stat(p) for p in paths.values()}
        files = {k: memory.parse(disk.read(p) or RULES_NEW) for k, p in paths.items()}
        lasts = {
            k: {f["id"]: f["text"] for f in memory.parse(disk.read(disk.last_written_path(p)))["facts"]}
            for k, p in paths.items()
        }
        locked = {
            (k, f["id"])
            for k, m in files.items()
            for f in m["facts"]
            if f.get("pin") or lasts[k].get(f["id"]) != f["text"]
        }
        was = {k: memory.render(m) for k, m in files.items()}
        held = [(paths[k], dict(f)) for k, m in files.items() for f in m["facts"]]
        res = _apply_rules(files, locked, ops, lines, today, here[0], floor, tombs)
        if before == {p: disk.stat(p) for p in paths.values()}:
            break
    edits.to_trash(  # a rule moved between files or re-proved keeps its rule: only one whose rule is gone is trash
        held,
        {memory.rule_of(f["text"]) for m in files.values() for f in memory.parse(memory.render(m))["facts"]},
        {i: w for m in files.values() for i, w in m.get("gone", {}).items()},
        memory.rule_of,
    )
    for k, m in files.items():
        if memory.render(m) != was[k]:
            own = dict(
                m,
                facts=[
                    dict(f, text=lasts[k][f["id"]]) if (k, f["id"]) in locked and f["id"] in lasts[k] else f
                    for f in m["facts"]
                    if (k, f["id"]) not in locked or f["id"] in lasts[k]
                ],
            )
            disk.atomic_write(paths[k], memory.render(m))
            disk.atomic_write(disk.last_written_path(paths[k]), memory.render(own))
    return res


def _apply_rules(files, locked, ops, lines, today, here, floor=0, tombs=None):
    rules = lambda: [(k, f) for k, m in files.items() for f in m["facts"] if f["type"] in ("rule", "candidate")]  # noqa: E731
    num = lambda f: int(f["id"][1:]) if f["id"][1:].isdigit() else 0  # noqa: E731
    applied = rejected = 0

    def place(k, f, rule, quotes, sids, tags, keys):
        """Gates 2-5 for one line, then put it in the file and section they give."""
        tags = [t for t in tags if t not in (HELD_ACTS, HELD_TASK)]
        active = len(sids) >= 2 and "communication" in tags or bool({"told", "corrected"} & set(tags))
        to = "" if k == "" or len(keys | {k} - {None}) >= 2 or ("communication" in tags and len(sids) >= 2) else k
        if active and "told" not in tags and ACTS.search(rule):
            active, tags = False, tags + [HELD_ACTS]
        elif active and len(sids) < 2 and any(TASK.search(x) for x, _ in quotes):
            active, tags = False, tags + [HELD_TASK]
        typ = "rule" if active else "candidate"
        new = dict(
            f,
            id=memory.TYPES[typ][0]
            + (f["id"][1:] if f.get("id") else str(1 + max([floor] + [num(x) for _, x in rules()]))),
            type=typ,
            date=today,
            text=memory.proof_text(rule, quotes, sids, tags),
        )
        if f in files.get(k, {"facts": []})["facts"]:
            files[k]["facts"].remove(f)
        files[to]["facts"].append(new)

    for op in ops:
        good = []  # gate 1
        for x in op.get("quotes") or []:
            sid, quote = str(x.get("session") or ""), " ".join(str(x.get("quote") or "").split())
            key, mine = lines.get(sid, (None, []))
            line = next((u for u in mine if quote in u), None) if len(quote.split()) >= 3 else None
            if line is not None and (sid, quote) not in [g[:2] for g in good]:
                good.append((sid, quote, key, line))
        k, f = next(((k, f) for k, f in rules() if f["id"] == op.get("id")), (None, None))
        if op.get("op") == "add":
            text = memory.clip_words(memory.rule_of(str(op.get("text") or "")), digest.USER_WORDS)
            if not good or not text or not any(memory.terms(text) & memory.terms(g[3]) for g in good):
                rejected += 1
                continue
            k, f = next(
                (
                    (k, f)
                    for k, f in rules()
                    if len(memory.terms(text).keys() & memory.terms(memory.rule_of(f["text"])).keys())
                    >= 0.6 * len(memory.terms(text).keys() | memory.terms(memory.rule_of(f["text"])).keys())
                ),
                (None, None),
            )  # said before: a touch
            gone = (tombs or {}).get("", []) + (tombs or {}).get(here, []) if f is None else []
            hit = edits.tombstoned(text, gone)
            if hit:  # a rule you deleted, here or for every project, is not added again
                print(f"nellie: tomb: {text} <- {hit}", file=sys.stderr)
                rejected += 1
                continue
            if f is None:
                told = any(MARK.search(g[3]) for g in good) and op.get("basis") == "told"
                tags = (
                    ["told"] * told
                    + ["corrected"] * bool(not told and op.get("basis") in ("told", "corrected"))
                    + ["communication"] * (op.get("kind") == "communication")
                )
                place(
                    here,
                    {},
                    text,
                    [g[:2][::-1] for g in good],
                    list(dict.fromkeys(g[0] for g in good)),
                    tags,
                    {g[2] for g in good},
                )
                applied += 1
                continue
        if (
            f is None
            or f["date"] > today
            or (k, f["id"]) in locked
            or op.get("op") not in ("add", "touch", "delete")
            or not good
        ):
            rejected += 1
            continue
        if op.get("op") == "delete":
            if not any(_revokes(f, quote, line) for _, quote, _, line in good):
                rejected += 1
                continue
            edits.gone(files[k], f, "rules-delete")
            files[k]["facts"].remove(f)
        else:  # a touch, or an add of a rule that is already there
            rule, quotes, sids, tags = memory.rule_proof(f["text"])
            # An old short proof could be this same session. Do not count both as independent evidence.
            legacy = {g[0].split("-", 1)[1][:8] for g in good if g[0].startswith(("claude-", "codex-"))}
            quotes = [q for q in quotes if q[1] not in legacy]
            sids = [s for s in sids if s not in legacy]
            quotes += [g[:2][::-1] for g in good if g[:2][::-1] not in quotes]
            sids = list(dict.fromkeys(sids + [g[0] for g in good]))
            place(k, f, rule, quotes, sids, tags, {g[2] for g in good})
        applied += 1

    return applied, rejected
