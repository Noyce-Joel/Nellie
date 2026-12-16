"""Read-only recovery of a turn that hasn't reached Stop. Only an explicit pickup can ask for this."""

import os
import stat
from collections import namedtuple

from nellie import archive, evidence, transcripts

MAX_BYTES = 4 << 20  # combined budget for this prompt, independent of the number of open threads
Turn = namedtuple("Turn", "at client rows tools path")


def _client(path):
    """Only regular files in the host's own session folders, never a path supplied in a prompt."""
    if not path.endswith(".jsonl") or os.path.islink(path):
        return None
    for client, var, default, folder in (
        ("codex", "CODEX_HOME", "~/.codex", "sessions"),
        ("claude", "CLAUDE_CONFIG_DIR", "~/.claude", "projects"),
    ):
        root = os.path.realpath(os.path.join(os.path.expanduser(os.environ.get(var) or default), folder))
        if transcripts.under(os.path.realpath(path), [root]):
            return client
    return None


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


def _turn(lines, entry, checkout, excludes):
    """Require the right sender, checkout and a fresh request. Never re-read earlier, possibly deleted text."""
    _, branch, _ = checkout
    checked = set()
    context = entry.get("codex_context", {})
    stamp = None
    for r in transcripts.records(lines, dict(context)):
        if r.get("type") not in ("user", "assistant", "codex") or r.get("isSidechain"):
            continue
        cwd = r.get("cwd")
        if not cwd or r.get("sessionId") != entry["sid"] or not transcripts._own(r, entry["sid"], excludes):
            return None
        if cwd not in checked:
            if len(checked) >= 16 or evidence.checkout(cwd)[:2] != checkout[:2]:
                return None
            checked.add(cwd)
        if branch and not branch.startswith("detached@") and r.get("gitBranch") not in (None, "", branch):
            return None
        stamp = transcripts.local(r.get("timestamp")) or stamp
    if stamp is None:
        return None
    ids = []
    text = transcripts.shrink(lines, archive.ARCHIVE_RESULT_CHARS, entry["sid"], excludes, dict(context), tool_ids=ids)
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
        if (
            entry.get("key") != key
            or entry.get("ended")
            or entry.get("registered_checkout") != list(checkout[:2])
            or path == event.get("transcript_path")
            or entry.get("sid") == event["session_id"]
            or entry.get("handoff", {}).get("dismissed")
        ):
            continue
        paths = path, entry["start"], entry.get("last_cwd")
        if any(transcripts.under(os.path.realpath(p), excludes) for p in paths if p and excludes):
            continue
        client = _client(path)
        if not client or source not in ("any", client):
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
