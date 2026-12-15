"""One archive file per session: the captured text, and the queue the distill reads from."""

import datetime as dt
import glob
import hashlib
import os
import re
import time

from nellie import disk, transcripts

ARCHIVE_RESULT_CHARS = 200  # each successful tool result kept in the archive (redacted); the distill never sees them
CHUNK_CHARS, MIN_CHUNK_CHARS = 48000, 500
CARD_H, CONV_H = "\n## Card\n", "\n## Conversation\n"


def new_entry(sid, key):
    """One session's state. cap_offset counts transcript bytes; conv_len and distilled count chars of the archive's
    Conversation section, so conv_len - distilled is what waits to be distilled; seg_from is where the next
    segment card's time span starts."""
    return {
        "sid": sid,
        "key": key,
        "cwd": None,
        "archive": None,
        "cap_offset": 0,
        "conv_len": 0,
        "distilled": 0,
        "started": None,
        "last_activity": None,
        "seg_from": None,
        "branch": None,
        "ended": False,
        "compacted": False,
        "fails": 0,
        "next_attempt": 0,
        "skipped": [],
        "last_error": None,
    }


def session_id(entry):
    """One token, also safe as part of a filename. Never splice an arbitrary transcript field into a path."""
    sid = str(entry.get("sid") or "unknown")
    return (
        sid
        if re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", sid)
        else "~" + hashlib.sha256(sid.encode("utf-8", "surrogatepass")).hexdigest()
    )


def session_ref(entry):
    return ("codex-" if entry.get("client") == "codex" else "claude-") + session_id(entry)


def sid8(entry):
    return session_id(entry)[:8]  # display and lookup of legacy files only


def owns(entry, path):
    """Even a path in old state may point at a different thread with the same eight-character prefix."""
    if not path or os.path.islink(path):
        return False
    try:
        with open(path, encoding="utf-8") as f:
            head = f.readline(2048).rstrip("\n")
    except FileNotFoundError:
        return False
    m = re.fullmatch(r"# Session .* · branch \S+ · (\S+)(?: · (claude|codex))?", head)
    return bool(m and m[1] == session_id(entry) and (not m[2] or m[2] == (entry.get("client") or "claude")))


def split_archive(text):
    head, _, rest = text.partition(CARD_H)
    card, _, conv = rest.partition(CONV_H)
    return head, card, conv


def archive_text(head_line, card_lines, conv):
    return f"{head_line}\n{CARD_H}" + "\n".join(card_lines) + f"\n{CONV_H}{conv}"


def conv_len(path):
    return len(split_archive(disk.read(path))[2])


def heal(entry):
    """If the archive's Conversation section isn't as long as Nellie made it (you deleted a leaked secret from it, or
    the whole file), the offsets follow the file: `distilled` never passes its end, and a strike's span, counted in
    the old offsets, is forgotten. Returns the old length, or None if it matched."""
    if entry.get("archive") and not owns(entry, entry["archive"]):
        entry.update(archive=None, gen=entry.get("gen", 0) + 1)
    n = conv_len(entry["archive"]) if entry.get("archive") else 0
    if n == entry["conv_len"]:
        return None
    entry.pop("days", None)  # an edit invalidated the offsets, so fall back to the session start
    old = entry["conv_len"]  # a deletion moves `distilled` back by its length: nothing that waits is lost
    entry.update(
        conv_len=n,
        distilled=min(max(0, entry["distilled"] - max(0, old - n)), n),
        compacted=min(entry.get("compacted") or 0, n),
        fails=0,
        strike_to=None,
        first_fail_at=None,
    )
    return old


def header(entry, old_head=""):
    start, end = transcripts.local(entry.get("started")), transcripts.local(entry.get("last_activity"))
    when = (entry.get("last_activity") or "")[:10] or "-"
    if start and end:
        when = (
            f"{start:%Y-%m-%d %H:%M}–{end:%H:%M %Z}"
            if start.date() == end.date()
            else f"{start:%Y-%m-%d %H:%M}–{end:%Y-%m-%d %H:%M %Z}"
        )
    m = re.match(r"# Session (\S+ \d\d:\d\d)–", old_head)
    if m and "–" in when:  # a resumed session keeps the start time its file already shows
        when = f"{m.group(1)}–{when.split('–')[-1]}"
    return f"# Session {when} · branch {transcripts.branch(entry.get('branch')) or '-'} · {session_id(entry)} · {entry.get('client') or 'claude'}"


def _archive_for_append(entry, sessions_dir):
    """The session's archive file, created with its header if needed. A file this entry doesn't know yet (made
    before this state existed) counts as already distilled."""
    path = entry.get("archive")
    if path and os.path.dirname(path) == sessions_dir and owns(entry, path):
        return path
    # new file, or ours was deleted: every offset of the old one goes, and calls made over it are dropped (gen)
    entry.update(
        conv_len=0,
        distilled=0,
        fails=0,
        strike_to=None,
        first_fail_at=None,
        compacted=False,
        gen=entry.get("gen", 0) + 1,
    )
    entry.pop("days", None)
    # Prefer a modern file. Reuse a short legacy name only when its full header matches unambiguously.
    path = None
    for name in (session_ref(entry), sid8(entry)):
        paths = glob.glob(os.path.join(glob.escape(sessions_dir), f"????-??-??-{name}.md"))
        matches = [p for p in paths if owns(entry, p)]
        if matches:
            path = matches[0] if len(matches) == 1 else None
            break
    if path:
        entry["conv_len"] = entry["distilled"] = conv_len(path)
    else:
        os.makedirs(sessions_dir, mode=0o700, exist_ok=True)
        day = re.sub(r"[^0-9-]", "", (entry.get("last_activity") or "")[:10]) or dt.datetime.utcnow().strftime(
            "%Y-%m-%d"
        )
        path = os.path.join(sessions_dir, f"{day}-{session_ref(entry)}.md")
        if os.path.lexists(path):  # preserve even a damaged header or a broken symlink
            raise ValueError("session archive already exists with an unverified owner")
        disk.atomic_write(path, archive_text(header(entry), [], ""))
    entry["archive"] = path
    return path


def capture_text(entry, transcript, excludes=(), limit=None):
    """The transcript's new complete lines after entry's cap_offset (about `limit` bytes of them, if given), as archive
    text: (text, new offset, meta). Reads only; safe outside any lock. The session's own id is its registered one,
    else its file's last record's."""
    lines, off = transcripts.read_new_lines(transcript, entry["cap_offset"], limit)
    if off == entry["cap_offset"]:
        return "", off, {}
    sid = entry.get("sid") or next(
        (r["sessionId"] for r in transcripts.records(reversed(lines)) if r.get("sessionId")), None
    )
    context = dict(entry.get("codex_context", {}))
    meta = transcripts.session_meta(lines, sid, excludes, dict(context))
    meta["session_id"] = sid or "log-" + hashlib.sha256(os.fsencode(transcript)).hexdigest()
    if not entry["cap_offset"] and transcripts.client_of(transcript) == "codex":
        meta["client"] = "codex"
    meta["days"], meta["tool_ids"] = [], []
    text = transcripts.shrink(
        lines, ARCHIVE_RESULT_CHARS, sid, excludes, context, meta["days"], tool_ids=meta["tool_ids"]
    )
    if context:
        # Never persist an excluded folder's name. Keep skipping until Codex supplies a new turn context.
        if not transcripts._own(context, None, excludes):
            context.pop("cwd", None)
            context["excluded"] = True
        meta["codex_context"] = context
    return text, off, meta


def capture_commit(entry, text, off, meta, sessions_dir):
    """Append capture_text's text to the session's archive and advance the entry. Call under the state lock."""
    if off == entry["cap_offset"]:
        return False
    entry["sid"] = entry.get("sid") or meta.get("session_id")
    if meta.get("client"):
        entry["client"] = meta["client"]
    if meta.get("codex_context"):
        entry["codex_context"] = meta["codex_context"]
    entry["cwd"] = entry.get("cwd") or meta.get("cwd")
    entry["last_cwd"] = meta.get("cwd") or entry.get("last_cwd")  # a worktree it cd'd into: its files are found
    entry["started"] = entry.get("started") or meta.get("started")
    entry["last_activity"] = meta.get("ended") or entry.get("last_activity")
    entry["branch"] = meta.get("branch") or entry.get("branch")
    if text.strip():
        path = _archive_for_append(entry, sessions_dir)
        with open(path, "a", encoding="utf-8", errors="replace", newline="") as f:
            f.write(text + "\n")
        days = entry.setdefault("days", [])
        for offset, day in meta.get("days", []):
            if not days or days[-1][1] != day:
                days.append([entry["conv_len"] + offset, day])
        entry["conv_len"] += len(text) + 1
    entry["cap_offset"] = off
    return True


def source_day(entry, used):
    """Oldest dated evidence in the excerpt. A newer turn captured during the call cannot redate its answer.
    Legacy and edited archives without reliable offsets fall back to the session's first known day."""
    start = entry["distilled"]
    days = entry.get("days", [])
    first = next((day for offset, day in reversed(days) if offset <= start), None)
    first = first or (entry.get("started") or entry.get("last_activity") or disk.utc_today())[:10]
    return min([first] + [day for offset, day in days if start < offset < start + used])


def wait_for_final(transcript, message, timeout=5.0):
    """At Stop, Claude Code writes the turn's final assistant message to the transcript after the hooks run. Wait, at
    most `timeout` seconds, until the transcript's last assistant text is the end of `message` (whitespace-normalized).
    Returns True once it is there, False on timeout; anything still unwritten is captured by the next event."""
    want, deadline = " ".join(str(message or "").split()), time.time() + timeout
    while want:
        try:
            with open(transcript, "rb") as f:
                f.seek(0, 2)
                f.seek(max(0, f.tell() - 262144))
                tail = f.read().split(b"\n")
        except OSError:
            return False
        for r in transcripts.records(x.decode("utf-8", errors="replace") for x in reversed(tail)):
            if r.get("isSidechain"):
                continue
            if r.get("type") == "user" and not r.get("isMeta"):
                break  # a prompt or tool result after the last assistant text: the final message isn't written yet
            if r.get("type") != "assistant":
                continue
            content = (r.get("message") or {}).get("content")
            text = (
                content
                if isinstance(content, str)
                else " ".join(
                    b.get("text", "") for b in content or [] if isinstance(b, dict) and b.get("type") == "text"
                )
            )
            if text.strip():
                if want.endswith(" ".join(text.split())):
                    return True
                break
        if time.time() >= deadline:
            return False
        time.sleep(0.2)
    return True


def pending_text(entry, limit=CHUNK_CHARS):
    """The oldest undistilled archive text, whole lines (shrink caps an entry at 12k chars), without R: lines:
    (text for the model, conv chars it consumes, its length, whether it has a user prompt)."""
    if not owns(entry, entry.get("archive")):
        return "", 0, 0, False
    rest = split_archive(disk.read(entry.get("archive")))[2][entry["distilled"] :]
    out, used, dist, user = [], 0, 0, False
    for line in rest.split("\n")[:-1]:
        if not line.startswith("R: "):
            if out and dist + len(line) + 1 > limit:
                break
            out.append(line)
            dist += len(line) + 1
            user = user or line.startswith("U: ")
        used += len(line) + 1
    return "\n".join(out), used, dist, user


def next_step(entry, final, can_skip=None):
    """'call' the model, 'advance' past the pending text without a call (it stays in the archive), or 'none'.
    A final tail (session ended, compacted or idle a day) is distilled at 500+ chars or if it has a user prompt (a
    short "yes, do it" is a decision); otherwise pending text waits until it reaches 500 chars. A short agent-only
    tail is skipped only if `can_skip` (ended or idle a day; default: final)."""
    text, used, dist, user = pending_text(entry)
    if not used:
        return "none"
    if not text.strip():
        return "advance"
    if dist >= MIN_CHUNK_CHARS or (final and user):
        return "call"
    return "advance" if (final if can_skip is None else can_skip) else "none"


def advance(entry):
    entry["distilled"] += pending_text(entry)[1]
