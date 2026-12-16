"""Read-only recovery of a turn that hasn't reached Stop. Only an explicit pickup can ask for this."""

import os
import stat
from collections import namedtuple

from nellie import archive, evidence, transcripts

MAX_BYTES = 4 << 20  # combined budget for this prompt, independent of the number of open threads
Turn = namedtuple("Turn", "at client rows tools path")


def _read(path, offset, size):
    with open(path, "rb", opener=lambda p, flags: os.open(p, flags | os.O_NOFOLLOW | os.O_NONBLOCK)) as f:
        before = os.fstat(f.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_size != offset + size:
            return []
        f.seek(offset)
        raw = f.read(size)
        if os.fstat(f.fileno()).st_mtime_ns != before.st_mtime_ns:
            return []
    # The last line can still be in the process of being written.
    return raw[: raw.rfind(b"\n") + 1].decode("utf-8", errors="replace").split("\n")[:-1]


def _plain_result(r):
    """Only a standalone tool output. Keep mixed messages, handbacks and metadata intact."""
    if r["type"] != "user" or r.get("isMeta") or r.get("isCompactSummary") or r.get("origin"):
        return False
    result = r.get("toolUseResult")
    if isinstance(result, dict) and result.get("agentId"):
        return False
    message = r.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, list) or len(content) != 1 or not isinstance(content[0], dict):
        return False
    if content[0].get("type") != "tool_result":
        return False
    output = content[0].get("content")
    # Codex exec can split the envelope and its payload into separate text blocks.
    return isinstance(output, str) or (
        isinstance(output, list) and all(isinstance(b, dict) and isinstance(b.get("text"), str) for b in output)
    )


def _turn(lines, entry, checkout, excludes):
    """Require the right sender, checkout and a fresh request. Never re-read earlier, possibly deleted text."""
    _, branch, _ = checkout
    switched = entry["registered_checkout"] != list(checkout[:2])
    checked = set()
    context = entry.get("codex_context", {})
    source = []
    for r in transcripts.records(lines, dict(context)):
        if r.get("type") not in ("user", "assistant", "codex") or r.get("isSidechain"):
            continue
        cwd = r.get("cwd")
        if not isinstance(cwd, str) or not cwd or r.get("sessionId") != entry["sid"]:
            return None
        if not transcripts._own(r, entry["sid"], () if cwd in checked else excludes):
            return None
        if cwd not in checked:
            if len(checked) >= 16 or evidence.checkout(cwd)[:2] != checkout[:2]:
                return None
            checked.add(cwd)
        if switched and r.get("gitBranch") != branch:
            return None
        if branch and not branch.startswith("detached@") and r.get("gitBranch") not in (None, "", branch):
            return None
        source.append(r)

    # Only the latest tool IDs can support a result. Check the whole turn's scope first,
    # but skip redacting older standalone outputs that can never be quoted or paired.
    stamp, remaining = None, evidence.TOOL_WINDOW
    for i in reversed(range(len(source))):
        stamp = stamp or transcripts.local(source[i].get("timestamp"))
        if _plain_result(source[i]):
            if remaining:
                remaining -= 1
            else:
                source[i] = None
    if stamp is None:
        return None
    ids = []
    text = transcripts.shrink_records(filter(None, source), archive.ARCHIVE_RESULT_CHARS, tool_ids=ids)
    rows = evidence.parse_rows((text + "\n").encode("utf-8", errors="replace"))
    if evidence.references_excluded(rows, entry, checkout[0], excludes, checked):
        return None
    # Startup or a quiet-session capture may already have saved the request. The caller must
    # verify that same archive before pairing an unread reply with an earlier request.
    if any(evidence.user_request(r) for r in rows) or entry.get("handoff") and any(r[1] in "ATRE" for r in rows):
        return stamp, rows, evidence.tool_keys(ids)
    return None


def latest(state, key, checkout, event, source, excludes, now):
    """Return the newest unread turn. An equal time is ambiguous."""
    remaining = MAX_BYTES
    last = None
    for path, entry in state.get("sessions", {}).items():
        registered = entry.get("registered_checkout")
        if (
            entry.get("key") != key
            or entry.get("ended")
            or not registered
            or registered[0] != checkout[0]
            or path == event.get("transcript_path")
            or entry.get("sid") == event["session_id"]
            or entry.get("handoff", {}).get("dismissed")
        ):
            continue
        paths = path, entry["start"], entry.get("last_cwd")
        if any(transcripts.under(os.path.realpath(p), excludes) for p in paths if p and excludes):
            continue
        client = transcripts.host_client(path)
        if not client or source not in ("any", client):
            continue
        if registered[1] != checkout[1] and not evidence.can_switch(registered, *checkout[:2], client):
            continue
        try:
            st = os.stat(path, follow_symlinks=False)
        except OSError:
            continue
        offset = entry["cap_offset"]
        size = st.st_size - offset
        if size <= 0 or not stat.S_ISREG(st.st_mode) or now - st.st_mtime >= evidence.WINDOW:
            continue
        if size > remaining or offset < 0:
            raise ValueError("too much unverified text to identify the latest task")
        remaining -= size
        turn = _turn(_read(path, offset, size), entry, checkout, excludes)
        if not turn or not 0 <= now - turn[0].timestamp() < evidence.WINDOW:
            continue
        stamp, rows, tools = turn
        if not last or stamp > last.at:
            last = Turn(stamp, client, rows, tools, path)
        elif stamp == last.at:
            last = Turn(stamp, None, None, None, None)
    return last
