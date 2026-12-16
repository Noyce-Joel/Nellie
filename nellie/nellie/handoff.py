"""A checkout-specific handoff, resolved only at read time. The project digest is shared across checkouts."""

import contextlib
import json
import os
import re
import sys
import time

from nellie import archive, config, digest, disk, evidence, memory, projects, redact, schedule, transcripts

LIMIT = 620


def _clean(text, n=140):
    text = " ".join(redact.redact(text).split())
    text = "".join(c for c in text if c.isprintable())
    return text if len(text) <= n else text[: n - 1] + "…"


def _fact(pdir, ref, source):
    """An archived quote supports that version only. Hand edits have their own source, the pinned line."""
    path = ref["path"]
    if path != "memory.md" and not re.fullmatch(r"topics/[a-z0-9-]{1,40}\.md", path):
        return None
    fp = os.path.join(pdir, path)
    if os.path.realpath(fp) != os.path.realpath(pdir) + "/" + path:
        return None
    row = next((r for r in source if evidence.anchor(r) == ref["source"]), None)
    for f in memory.parse(disk.read(fp))["facts"]:
        if f["id"] != ref["id"]:
            continue
        if f.get("pin"):
            return _clean(f["text"]), None
        if row and evidence.fingerprint(f["text"].encode()) == ref["hash"]:
            return _clean(f["text"]), row
    return None


def _latest(pdir, checkout, state, event, now, *, source=None):
    """Latest by actual recorded activity, including a resumed old file. Don't fall back past a dismissal,
    a removed archive, a tie, or an unrelated newer task on this checkout."""
    tree, branch, head = checkout
    best, selected = 0, None
    for path, entry in state.get("sessions", {}).items():
        mark = entry.get("handoff")
        if not mark or entry.get("key") != os.path.basename(pdir):
            continue
        if mark["tree"] != tree or mark["branch"] != branch:
            continue
        # A direct pickup request asks for a *previous* session, possibly from a particular client.
        # At startup the current thread still wins the ranking and suppresses any older handoff.
        if source and (
            path == event.get("transcript_path")
            or entry["sid"] == event.get("session_id")
            or source not in ("any", entry.get("client", "claude"))
        ):
            continue
        t = transcripts.local(mark["time"])
        if not t or not 0 <= now - t.timestamp() < evidence.WINDOW:
            continue
        if t.timestamp() == best:
            selected = None
        elif t.timestamp() > best:
            best, selected = t.timestamp(), (path, entry, t, head)
    return best, selected


def _current(pdir, checkout, state, event, now, *, source=None):
    best, selected = _latest(pdir, checkout, state, event, now, source=source)
    if not selected:
        return None
    path, entry, _, _ = selected
    if entry["handoff"].get("dismissed"):
        return None
    if not source and (
        path == event.get("transcript_path")
        or entry["sid"] == event.get("session_id")
        or event.get("source") in ("compact", "resume")
        or not entry["ended"]
        and now - best < 600
    ):
        return None
    if not source and not entry["ended"]:
        # A new turn can already be underway before Stop registers it. Never read the transcript at startup.
        with contextlib.suppress(OSError):
            st = os.stat(path, follow_symlinks=False)
            if st.st_size > entry["cap_offset"] and now - st.st_mtime < 600:
                return None
    archive = entry["archive"]
    if (
        not archive
        or os.path.dirname(os.path.realpath(archive)) != os.path.join(os.path.realpath(pdir), "sessions")
        or os.path.islink(archive)
        or not os.path.isfile(archive)
    ):
        return None
    return selected


def _change(mark, head, excludes):
    delta = []
    if head and mark["head"] and mark["head"] != head:
        delta.append("HEAD → " + head[:8])
    for name, before in mark["files"].items():
        after = evidence.stamp(mark["tree"], name, excludes)
        if after is not None and before != after:
            delta.append(_clean(name, 48) + (" touched" if after else " missing"))
            break
    if delta:
        return "Since capture · " + ", ".join(delta) + ". Check the diff and rerun relevant tests."
    return "Check git status for uncommitted changes before resuming." if mark["branch"] else ""


def _report(text, allow_single_label):
    """Quote a concrete unfinished action or explicit blocker from the end of the final reply."""
    if len(text) >= 8000:  # the archived reply may have been cut short
        return None
    last = evidence.step_sentence("A", text)
    if not last:
        return None
    m = re.fullmatch(
        r"(?i)^I(?: still (?:need|have) to (?:add|change|check|finish|fix|implement|patch|remove|run|rerun|"
        r"test|update|verify|write)|(?:['’]m| am)(?: still)? blocked (?:by|on|because)|"
        r" (?:was interrupted|had to stop|stopped) (?:before|while) (?:\w+ing|I could \w+)) +(.+)",
        last,
    )
    if m and memory.terms(m[1]):
        return _clean(last, 170), text.rindex(last)
    hints = {}
    for line in text.strip().split("\n")[-2:]:
        m = re.fullmatch(
            r"(?i)(?:[-*] )?(?:\*\*)?(next(?: step)?|stopped|blocked|remaining|todo)(?:\*\*)?:(?:\*\*)? +(.+)", line
        )
        if not m or evidence.step_sentence("A", line) != line:
            hints.clear()
            continue
        key = "stop" if m[1].lower() in ("blocked", "stopped") else "next"
        hints[key] = _clean(line, 85)
    if hints and (allow_single_label or len(hints) == 2):
        return " ".join(hints.values()), text.rindex(last)
    return None


def _investigation(source):
    """A concrete change request followed only by inspection. Don't infer that edits remain to be made."""
    user = source[0]
    if user[1] != "U" or source[-1][1] not in "TRE":
        return None
    request = re.fullmatch(
        r"(?i)(?:(?:can|could|would) you )?(?:please )?(?:add|change|fix|implement|refactor|remove|update|write) (.{1,160})",
        user[2],
    )
    if not request or not memory.terms(request[1]) or re.search(r"(?i)\b(?:if|unless|optional)\b", request[1]):
        return None
    if any(r[1] == "S" or r[1] == "A" and re.search(r"(?i)\b(?:done|finished|completed)\b", r[2]) for r in source):
        return None
    calls = [r for r in source if r[1] == "T"]
    if calls and all(evidence.inspection(r[2]) for r in calls):
        return user, calls[-1]
    return None


def _tests(source, tools):
    """Return display text, supporting rows and a failure flag. Never present a stale pass after an opaque retry."""
    # A turn may span the archive and a live suffix, whose byte offsets are relative to separate buffers.
    verified = {id(call): (result, cmd, outcome) for call, result, cmd, outcome in evidence.checks(source, tools)}
    seen, unknown, lines = set(), set(), []
    for row in reversed(source):
        if row[1] != "T":
            continue
        if id(row) in verified:
            result, cmd, outcome = verified[id(row)]
            runner = evidence.TEST.match(cmd)[0]
            if runner in unknown:
                continue
            failed = result[1] == "E" or bool(re.search(r"\b(?:[1-9]\d* (?:failed|error)|exit [1-9])", outcome))
            lines.append((f"Test output [T/{result[1]}] · {_clean(cmd, 64)} → {outcome}", (row, result), failed))
            seen.add(runner)
        elif (m := evidence.TEST_REFERENCE.match(row[2])) and m[1] not in seen:
            lines.append((f"Test reference [T] · {m[1]} · result unverified", (row,), False))
            unknown.add(m[1])
            seen.add(m[1])
        if len(lines) == 2:
            break
    return lines[::-1]


def _build(pdir, selected, excludes):
    path, entry, t, head = selected
    mark = entry["handoff"]
    source = evidence.rows(entry, excludes)
    if not source:
        return None
    client = "Codex" if entry.get("client") == "codex" else "Claude Code"
    ref = "h" + evidence.fingerprint((client + "/" + entry["sid"] + "/" + mark["hash"]).encode())[:10]
    archive_only = config.opt("model", "haiku") == "none"
    pending = entry["conv_len"] > entry["distilled"] and not archive_only
    proofs, lines = [], []
    for kind, title in (("decision", "Decision note"), ("open", "Proposed next")):
        link = mark.get(kind)
        if not link or pending:
            continue
        fact = _fact(pdir, link, source)
        if not fact:  # a deleted/replaced note must not return as the agent's earlier report
            return None
        value, row = fact
        if row is None:
            title = "Pinned edit"
        else:
            proofs.append([*row, link.get("at", 0)])
        proofs.append(link)
        lines.append(f"{title} [{link['id']}] · {value.removeprefix('Agent: ')}")
    source = [r for r in source if r[1] != "U" or evidence.user_request(r)]
    if not source:
        return None
    latest = max((i for i, row in enumerate(source) if row[1] == "U"), default=0)
    source = source[latest:]
    agent = source[-1] if source[-1][1] == "A" else None
    tests = _tests(source, mark.get("tools", []))
    unfinished = "open" in mark and not pending
    for line, rows, failed in tests:
        unfinished |= failed
        proofs.extend(rows)
        lines.append(line)
    if "open" not in mark:
        if agent and (report := _report(agent[2], pending or archive_only)):
            quote, at = report
            lines.insert(0, f"Agent report [A] · “{quote}”")
            proofs.append([*agent, at])
            unfinished = True
        elif entry["ended"] and (investigation := _investigation(source)):
            user, call = investigation
            lines.insert(0, f"Earlier request [U] · “{_clean(user[2], 180)}” · No final reply captured.")
            proofs.extend((user, call))
            unfinished = True
    if not unfinished:
        return None
    if not tests:
        lines.append("No test result identified in this turn.")
    if pending or archive_only:
        label = "Archive only" if archive_only else "Summary pending"
        lines.append(f"{label} · sessions/{_clean(os.path.basename(entry['archive']), 170)}")
    scope = _clean(mark["branch"], 48) or "this folder"
    at = f" · HEAD at capture {mark['head'][:8]}" if mark["head"] else ""
    title = f"Resume · {scope} · {client} · {t:%Y-%m-%d %H:%M}{at} · nellie why {ref}"
    caution = _change(mark, head, excludes)
    kept, room = [title], LIMIT - len(title) - len(caution) - 2
    for line in lines:
        if len(line) + 1 <= room:
            kept.append(line)
            room -= len(line) + 1
    if caution:
        kept.append(caution)
    return dict(ref=ref, block="\n".join(kept), proofs=proofs, entry=entry, path=path)


def _resolve(pdir, cwd, state, checkout, event, *, source=None, build=_build):
    """Read at most one archive tail and the linked fact files. Fail closed on damaged input."""
    excludes = projects.excluded()
    root = projects.repo_root(cwd)
    if projects.ignored(root, cwd) or projects.blocked(os.path.basename(pdir), root, cwd, state):
        return None
    selected = _current(pdir, checkout, state, event, time.time(), source=source)
    if selected:
        entry = selected[1]
        tree = entry["handoff"]["tree"]
        paths = [root, entry["start"], tree, entry.get("last_cwd"), event.get("cwd")]
        paths.extend(os.path.join(tree, name) for name in entry["handoff"]["files"])
        if not any(transcripts.under(os.path.realpath(p), excludes) for p in paths if p and excludes):
            return build(pdir, selected, excludes)
    return None


def _note_hash(line):
    """Match an exact note before digest.render's missing-file, age and GitHub annotations."""
    value = re.split(
        r" \((?:not found: |\d+d\)|#\d+ (?:closed|merged)|[a-f0-9]{7,40} pushed\))", line.removeprefix("- "), maxsplit=1
    )[0]
    return evidence.fingerprint(value.encode())


def _flagged(text, item):
    ref = item["entry"]["handoff"].get("open")
    if not ref:
        return False
    return any(
        _note_hash(line) == ref["hash"]
        for line in text.split("\n")
        if line.startswith("- Agent: ")
        and (" (not found: " in line or digest.CLOSED_NOTE.search(line) or " pushed)" in line)
    )


def _shared(parts, sessions, checkout, item):
    """Repo-wide decisions stay shared. Hide scoped tasks in other checkouts and repeated session cards.
    Only suppress an exact version of a task. A newer edit in memory.md takes priority."""
    other, cards, decisions = set(), set(), set()
    for entry in sessions:
        mark = entry.get("handoff")
        if not mark:
            continue
        elsewhere = (mark["tree"], mark["branch"]) != checkout[:2]
        selected = item and item["entry"] is entry
        if elsewhere or selected or mark.get("dismissed"):
            cards.update((archive.sid8(entry), archive.session_ref(entry)))
        if "open" in mark and (elsewhere or selected and f"[{mark['open']['id']}]" in item["block"]):
            other.add(mark["open"]["hash"])
        if selected and "decision" in mark and f"[{mark['decision']['id']}]" in item["block"]:
            decisions.add(mark["decision"]["hash"])

    def keep(line, title):
        if title == digest.SESSIONS:
            m = re.match(r"- \S+ \S+ \[([^]]+)\]:", line)
            return not m or m[1] not in cards
        if title in (digest.AGENT, digest.RECENT):
            return _note_hash(line) not in (other if title == digest.AGENT else decisions)
        return True

    out = []
    for part in parts:
        title, *rows = part.split("\n")
        chosen = [line for line in rows if keep(line, title)]
        if chosen or not rows:
            out.append("\n".join([title, *chosen]))
    return out


def context(out, pdir, cwd, event=None, inspect=False):
    """Keep the rules and entire search guide. Only drop complete lines from later sections."""
    if not pdir or config.disabled() or config.opt("handoff", "on") == "off":
        return None if inspect else out
    with contextlib.suppress(OSError, ValueError, KeyError, TypeError, AttributeError):
        state = disk.load(config.STATE2, {})
        sessions = [
            e for e in state.get("sessions", {}).values() if e.get("key") == os.path.basename(pdir) and e.get("handoff")
        ]
        if sessions:
            checkout = evidence.checkout(cwd)
            item = _resolve(pdir, cwd, state, checkout, event or {})
            if item and inspect:
                out = disk.load(os.path.join(pdir, "inject.json"), {})
            hso = out.get("hookSpecificOutput", {})
            text = hso.get("additionalContext", "")
            if item and _flagged(text, item):  # never strip a freshness warning to propose the old action
                item = None
            if inspect:
                return item
            parts = _shared(text.split("\n\n"), sessions, checkout, item)
            if item:
                i = int(text.startswith("Rules from your user"))
                parts.insert(i, item["block"])
                budget = config.budget()
                while len("\n\n".join(parts)) > budget:
                    if len(parts) <= i + 2:  # never cut the rules or the search guide
                        return out
                    if parts[-1].count("\n") < 2:
                        parts.pop()
                    else:
                        parts[-1] = parts[-1].rsplit("\n", 1)[0]
            changed = "\n\n".join(parts).strip()
            if changed != text:
                return dict(out, hookSpecificOutput=dict(hso, hookEventName="SessionStart", additionalContext=changed))
    return None if inspect else out


def start(key):
    """The SessionStart hook. A fresh handoff is never persisted in a cross-worktree cache."""
    try:
        event = json.load(sys.stdin)
    except ValueError:
        return
    if not isinstance(event, dict) or projects.hook_blocked(key, event):
        return
    cwd = os.getcwd()
    if os.path.basename(key) != key or key in (".", ".."):
        return
    pdir = os.path.join(config.M, "projects", key) if key else None
    out = disk.load(os.path.join(pdir, "inject.json"), {}) if pdir else {}
    out = out or disk.load(config.GLOBAL, {})
    out = context(out, pdir, cwd, event)
    if out:
        sys.stdout.write(json.dumps(out, ensure_ascii=False))


def why(args, view=None):
    """Look up the exact redacted records locally. Reading full evidence is an explicit user action."""

    def message(text):
        return view.message("Handoff", text) if view else print(text)

    cwd = os.getcwd()
    pdir = projects.project_dir(projects.repo_root(cwd), False)
    item = context({}, pdir, cwd, inspect=True)
    if not item:
        return message("No current handoff here. It may be disabled, expired, dismissed or missing its source.")
    facts = {p["id"] for p in item["proofs"] if isinstance(p, dict)}
    if any(arg not in {"--dismiss", item["ref"], *facts} for arg in args):
        return message("That handoff is no longer current here. Run nellie why for the latest one.")
    entry = item["entry"]
    if "--dismiss" in args:
        with schedule.lock():
            state = schedule.load()
            current = state["sessions"].get(item["path"], {})
            if current.get("handoff") != entry["handoff"]:
                return message("The handoff changed. Run nellie why again.")
            current["handoff"]["dismissed"] = True
            config.save(config.STATE2, state)
        return message("Dismissed this handoff for both clients. Its archive and memory are unchanged.")
    tree, path = _clean(memory.home(entry["handoff"]["tree"])), _clean(memory.home(entry["archive"]), 512)
    caution = "The checkpoint records HEAD at capture. It cannot certify the tested commit or a clean workspace."
    if not view:
        print(item["block"])
        print("\nLatest activity on this branch and checkout ·", tree)
        print("Archive ·", path)
        print(caution)
    with open(entry["archive"], "rb") as f:
        size = os.fstat(f.fileno()).st_size
        count = sum(chunk.count(b"\n") for chunk in iter(lambda: f.read(65536), b""))
        f.seek(-entry["handoff"]["size"], os.SEEK_END)
        tail = f.read(evidence.TAIL)
    if evidence.fingerprint(tail) != entry["handoff"]["hash"] or size != os.stat(entry["archive"]).st_size:
        return message("Archive changed. Run nellie why again.")
    if view:
        view.handoff(item, tree, path, caution)
    for proof in item["proofs"]:
        if isinstance(proof, dict):
            if view:
                view.field(f"[{proof['id']}]", proof["path"], size=18)
            else:
                print(f"  {proof['path']} [{proof['id']}]")
        else:
            offset, role, content, *position = proof
            if position and position[0] > 400:
                content = "…" + redact.redact(content)[position[0] - 160 :]
            lineno = count - tail[-offset:].count(b"\n") + 1
            excerpt = _clean(content, 600)
            if view:
                view.source(lineno, role, excerpt)
            else:
                print(f"  L{lineno} {role}: {excerpt}")
