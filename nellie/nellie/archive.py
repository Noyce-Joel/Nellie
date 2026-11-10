"""One archive file per session: the captured text, and the queue the distill reads from."""

import datetime as dt
import glob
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


def sid8(entry):
    return (entry.get("sid") or "unknown")[:8]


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
    n = conv_len(entry["archive"]) if entry.get("archive") else 0
    if n == entry["conv_len"]:
        return None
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
    return f"# Session {when} · branch {transcripts.branch(entry.get('branch')) or '-'} · {entry.get('sid') or ''}"


def _archive_for_append(entry, sessions_dir):
    """The session's archive file, created with its header if needed. A file this entry doesn't know yet (made
    before this state existed) counts as already distilled."""
    path = entry.get("archive")
    if path and os.path.exists(path):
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
    path = (sorted(glob.glob(os.path.join(glob.escape(sessions_dir), f"*-{glob.escape(sid8(entry))}.md"))) or [None])[
        -1
    ]
    if path:
        entry["conv_len"] = entry["distilled"] = conv_len(path)
    else:
        os.makedirs(sessions_dir, mode=0o700, exist_ok=True)
        day = re.sub(r"[^0-9-]", "", (entry.get("last_activity") or "")[:10]) or dt.datetime.utcnow().strftime(
            "%Y-%m-%d"
        )
        path = os.path.join(sessions_dir, f"{day}-{sid8(entry)}.md")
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
    meta = transcripts.session_meta(lines, sid, excludes)
    meta["session_id"] = sid
    return transcripts.shrink(lines, ARCHIVE_RESULT_CHARS, sid, excludes), off, meta


def capture_commit(entry, text, off, meta, sessions_dir):
    """Append capture_text's text to the session's archive and advance the entry. Call under the state lock."""
    if off == entry["cap_offset"]:
        return False
    entry["sid"] = entry.get("sid") or meta.get("session_id")
    entry["cwd"] = entry.get("cwd") or meta.get("cwd")
    entry["last_cwd"] = meta.get("cwd") or entry.get("last_cwd")  # a worktree it cd'd into: its files are found
    entry["started"] = entry.get("started") or meta.get("started")
    entry["last_activity"] = meta.get("ended") or entry.get("last_activity")
    entry["branch"] = meta.get("branch") or entry.get("branch")
    if text.strip():
        path = _archive_for_append(entry, sessions_dir)
        with open(path, "a", encoding="utf-8", errors="replace", newline="") as f:
            f.write(text + "\n")
        entry["conv_len"] += len(text) + 1
    entry["cap_offset"] = off
    return True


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
