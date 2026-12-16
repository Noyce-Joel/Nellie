"""Claude Code and Codex transcripts -> the shrunk, redacted excerpt the archive keeps."""

import datetime as dt
import json
import os
import re
import unicodedata

from nellie import redact


def read_new_lines(path, offset=0, limit=None):
    """Complete JSONL lines after byte `offset` (about `limit` bytes of them, at least one whole line, if given), and
    the offset just past the last one. A partial last line (transcript still being written) is left for next time."""
    with open(path, "rb") as f:
        f.seek(offset)
        data = f.read() if limit is None else f.read(limit)
        while limit is not None and b"\n" not in data:  # one line longer than the limit: read to its end
            more = f.read(limit)
            if not more:
                break
            data += more
    end = data.rfind(b"\n") + 1
    # split bytes on \n only: str.splitlines() also splits on U+2028/U+0085, which JSON allows raw inside strings
    return [line.decode("utf-8", errors="replace") for line in data[:end].split(b"\n")[:-1]], offset + end


REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)


def cut(text, n):
    """Redact first, then cut: a secret straddling the cut would otherwise slip under its pattern's length. 512 chars
    past the cut cover every pattern's secret; a private key longer than that is caught by its BEGIN line. <private>
    blocks go from the whole text first, so the cut can't part one from its closer."""
    return redact.redact(redact.PRIVATE.sub("[private]", text)[: n + 512])[:n]


def branch(b):
    """One token (whitespace can't split the line it goes into), redacted before it is cut, like any entry."""
    return cut(re.sub(r"\s+", "-", str(b or "")), 200)


def _entry(prefix, text, n):
    """One excerpt entry: no CR, cut at n, continuation lines indented so only an entry starts at column 0."""
    return f"{prefix}: " + cut(text.replace("\r\n", "\n").replace("\r", "\n"), n).replace("\n", "\n  ")


TOOL_INPUT_CHARS = 200


def _tool_summary(name, inp):
    if not isinstance(inp, dict):
        return name
    for k in ("command", "file_path", "pattern", "url", "query", "description", "prompt"):
        if k in inp:
            return f"{name} {cut(str(inp[k]), TOOL_INPUT_CHARS)}"
    return f"{name} {cut(json.dumps(inp), 150)}"


CODEX_SETUP = re.compile(r"(?s)\s*(?:# AGENTS\.md instructions\b.*|<([a-z_]+)>.*</\1>)\s*")  # not typed by you


def host_client(path):
    """Recognize the client's own session folder, even before it writes its first record."""
    if not path.endswith(".jsonl") or os.path.islink(path):
        return None
    for client, var, default, folder in (
        ("codex", "CODEX_HOME", "~/.codex", "sessions"),
        ("claude", "CLAUDE_CONFIG_DIR", "~/.claude", "projects"),
    ):
        root = os.path.realpath(os.path.join(os.path.expanduser(os.environ.get(var) or default), folder))
        if under(os.path.realpath(path), [root]):
            return client
    return None


def client_of(transcript):
    """Use the log header when available, or its host folder for an empty SessionStart."""
    try:
        with open(transcript, "rb") as f:
            first = f.read(512)
        if first:
            return "codex" if b'"session_meta"' in first else "claude"
    except (OSError, TypeError):
        pass
    return host_client(str(transcript)) or "claude"


def _codex(r):
    """One Codex session-log record as the Claude Code records the rest of this file reads: the session's and each
    turn's cwd and branch; your prompts without the setup text Codex puts in a user message (AGENTS.md, environment
    and other tagged blocks); the agent's messages; each tool call as its name and input; each tool output.
    Reasoning (encrypted), developer messages, events and compaction markers are dropped."""
    p, t, base = r["payload"], r.get("type"), {"timestamp": r.get("timestamp")}
    kind = p.get("type")
    if t in ("session_meta", "turn_context"):
        git = p.get("git") if isinstance(p.get("git"), dict) else {}
        return [
            dict(
                base,
                type="codex",
                cwd=p.get("cwd"),
                gitBranch=git.get("branch"),
                sessionId=p.get("id") if t == "session_meta" else None,
            )
        ]
    if t != "response_item":
        return []
    if kind == "message" and p.get("role") in ("user", "assistant"):
        texts = [b.get("text") or "" for b in p.get("content") or [] if isinstance(b, dict)]
        texts = [x for x in texts if x.strip() and not (p["role"] == "user" and CODEX_SETUP.fullmatch(x))]
        return [dict(base, type=p["role"], message={"content": [{"type": "text", "text": x} for x in texts]})] * bool(
            texts
        )
    if kind in ("function_call", "custom_tool_call"):
        inp = p.get("arguments") if kind == "function_call" else p.get("input")
        return [
            dict(
                base,
                type="assistant",
                message={
                    "content": [
                        {
                            "type": "tool_use",
                            "id": p.get("call_id"),
                            "name": str(p.get("name") or "?"),
                            "input": {"command": str(inp)},
                        }
                    ]
                },
            )
        ]
    if kind in ("function_call_output", "custom_tool_call_output"):
        out = p.get("output")
        return [
            dict(
                base,
                type="user",
                message={
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": p.get("call_id"),
                            "content": out if isinstance(out, (str, list)) else json.dumps(out),
                        }
                    ]
                },
            )
        ]
    return []


def records(lines, context=None):
    """Codex messages inherit their session and turn folder from separate records, even across capture slices."""
    context = {} if context is None else context
    for line in lines:
        try:
            r = json.loads(line)
        except (ValueError, RecursionError):  # not JSON, or nested deeper than the parser goes
            continue
        if isinstance(r, dict) and isinstance(r.get("payload"), dict) and "sessionId" not in r:
            try:
                for item in _codex(r):
                    if item["type"] == "codex":
                        if item.get("sessionId"):
                            context.clear()
                            context["sessionId"] = item["sessionId"]
                        if isinstance(item.get("cwd"), str) and item["cwd"]:
                            context.pop("excluded", None)
                            context["cwd"] = item["cwd"]
                    yield {**item, **context}
            except Exception:  # noqa: BLE001 - malformed record: drop it, keep the rest
                continue
        elif isinstance(r, dict):
            yield r


CASELESS = os.path.exists(os.path.expanduser("~").swapcase())  # macOS by default: ~/Code/Secret is ~/code/secret


def under(path, folders):
    """True if `path` is one of `folders` or inside one. On a disk that ignores case the match does too, and takes
    either Unicode form of a name, so exclude_paths typed another way still keeps a folder out.
    ponytail: home's volume decides for every volume."""
    fold = (lambda x: unicodedata.normalize("NFC", x).casefold()) if CASELESS else str
    path = fold(path)
    return any(path == fold(p) or path.startswith(fold(p).rstrip("/") + "/") for p in folders)


def _own(r, sid, excludes):
    """False for records this session must not store: copied from a parent session (a resume or fork starts its
    file with them), or written in an excluded folder."""
    if sid and r.get("sessionId") and r["sessionId"] != sid:
        return False
    cwd = r.get("cwd")
    return not (
        r.get("excluded")
        or excludes
        and isinstance(cwd, str)
        and ("\0" in cwd or under(os.path.realpath(cwd), excludes))
    )


SUBAGENT_CHARS = 12000  # a subagent's final report: 94% of 900 real ones (14 days) fit whole; the longest run to 39k
NOTE = re.compile(r"<(summary|result)>(.*?)</\1>", re.S)


def _report(r):
    """A subagent's final report, if this record carries one: its hand-back message (a meta record), a foreground
    agent's tool result, or a background task's notification (its summary and any inline result). Else None."""
    origin, tur, content = r.get("origin"), r.get("toolUseResult"), (r.get("message") or {}).get("content")
    if r["type"] != "user":
        return None
    if isinstance(origin, dict) and origin.get("handback"):
        return str(origin.get("handbackReportText") or "")
    if isinstance(tur, dict) and tur.get("agentId") and tur.get("status") == "completed":
        hb = tur.get("handbackReport")
        if isinstance(hb, dict) and hb.get("text"):
            return str(hb["text"])
        return "\n".join(x.get("text", "") for x in tur.get("content") or [] if isinstance(x, dict))
    if isinstance(content, str) and content.lstrip().startswith("<task-notification>"):
        parts = [t.strip() for _, t in NOTE.findall(content)]
        return "\n".join(t for t in parts if not t.startswith("This agent's report was delivered")) or content
    return None


def _shrink_record(r, results, tool_ids):
    out = []
    content = (r.get("message") or {}).get("content")
    role = "U" if r["type"] == "user" else "A"
    blocks = [{"type": "text", "text": content}] if isinstance(content, str) else (content or [])
    for b in blocks:
        if not isinstance(b, dict):
            continue
        t = b.get("type")
        if t == "text":
            raw = b.get("text", "")
            end = raw.rfind("</system-reminder>") + 18  # only up to the last closer: unclosed openers stay linear
            txt = (REMINDER.sub("", raw[:end]) + raw[end:] if end > 17 else raw).strip()
            if txt.startswith("<command-"):  # a slash command: what was typed (its expansion is isMeta)
                txt = " ".join(re.findall(r"<command-(?:name|args)>([^<]*)", txt)).strip()
            if txt and not txt.startswith("<local-command"):  # a command's output; Claude Code's caveats are isMeta
                out.append(_entry(role, txt, 4000 if role == "U" else 8000))
        elif t == "tool_use":
            tool_ids.append(b.get("id"))
            out.append(_entry("T", _tool_summary(b.get("name", "?"), b.get("input")), 400))
        elif t == "tool_result" and (b.get("is_error") or results):
            tool_ids.append(b.get("tool_use_id"))
            c = b.get("content")
            c = c if isinstance(c, str) else " ".join(x.get("text", "") for x in (c or []) if isinstance(x, dict))
            out.append(_entry("E", c, 300) if b.get("is_error") else "R: " + cut(" ".join(c[:65536].split()), results))
    return out


def shrink(lines, results=0, sid=None, excludes=(), context=None, days=None, *, tool_ids=None):
    """Transcript JSONL lines -> redacted 'U:/A:/T:/E:/S:' entries, one per line plus indented continuations. S: is a
    subagent's final report (_report). Drops thinking, tool output, meta, sidechains (a subagent's own transcript), and
    records that aren't this session's own (_own). results > 0 also keeps
    each successful tool result as 'R:', cut to that many chars (the archive's copy). A record that can't be read is
    skipped, so one bad line never stalls a session. Optionally record each change of day at its output offset."""
    return shrink_records(records(lines, context), results, sid, excludes, days, tool_ids=tool_ids)


def shrink_records(source, results, sid=None, excludes=(), days=None, *, tool_ids=None):
    """Use the same redaction and entry boundaries for capture and already decoded live records."""
    out, offset = [], 0
    for r in source:
        if r.get("type") not in ("user", "assistant") or r.get("isSidechain") or r.get("isCompactSummary"):
            continue
        if not _own(r, sid, excludes):
            continue
        try:
            before = len(out)
            report = _report(r)
            if report is not None:
                out += [_entry("S", report.strip(), SUBAGENT_CHARS)] * bool(report.strip())
            elif not r.get("isMeta"):
                ids = []
                out += _shrink_record(r, results, ids)
                if tool_ids is not None:
                    tool_ids.extend(ids)  # same order as T/E/R entries, only after the entire record succeeded
            if days is not None and len(out) > before:
                stamp = r.get("timestamp")
                if local(stamp) and (not days or days[-1][1] != stamp[:10]):
                    days.append([offset, stamp[:10]])
                offset += sum(len(line) + 1 for line in out[before:])
        except Exception:  # noqa: BLE001 - malformed record: drop it, keep the rest
            continue
    return "\n".join(out)


def session_meta(lines, sid=None, excludes=(), context=None):
    """cwd, branch, session id, first/last timestamp of the session's own main thread, outside excluded folders."""
    meta, scope, observed = {}, None, None
    for r in records(
        lines, context
    ):  # ISO timestamps only: another value would date facts and name files (and raise there)
        if r.get("isSidechain") or not _own(r, sid, excludes):
            continue
        if r.get("type") in ("user", "assistant"):
            here = (r.get("cwd"), r.get("gitBranch"), r.get("sessionId"))
            scope = here if scope is None or scope == here else False
            if r.get("gitBranch"):
                if observed and observed != r["gitBranch"]:
                    meta["mixed_branches"] = True
                observed = r["gitBranch"]
        if not local(r.get("timestamp")):
            continue
        meta.setdefault("started", r["timestamp"])
        meta["ended"] = r["timestamp"]
        for k, src in (("cwd", "cwd"), ("branch", "gitBranch"), ("session_id", "sessionId")):
            if r.get(src) and isinstance(r[src], str):
                meta[k] = branch(r[src]) if k == "branch" else r[src]  # it reaches headers and lines
    # A branch move requires all messages to name the same checkout and session. A last
    # gitBranch alone could describe the result of a branch switch part way through a turn.
    if scope and all(scope) and scope == (meta.get("cwd"), meta.get("branch"), meta.get("session_id")):
        meta["uniform_scope"] = True
    return meta


def local(ts):
    """Transcript timestamp -> aware datetime in this machine's zone (users ask "the 3pm session")."""
    try:
        return dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone()
    except (AttributeError, ValueError, OverflowError):  # year 1 or 9999 in some zones
        return None
