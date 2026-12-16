"""A pointer into the redacted Conversation, plus the checkout as observed at capture.

No conversation copy or model-written source IDs. Offsets count bytes back from EOF, so prepending a
segment card cannot move an anchor. The newest 48 KiB of this thread is the only source for a handoff.
"""

import hashlib
import json
import os
import re
import stat

from nellie import archive, disk, memory, redact, transcripts

TAIL = 48 << 10
WINDOW = 7 * 86400
TOOL_WINDOW = 24
MAX_FILES = 4
PATH = re.compile(r"(?<![\w./~-])/?(?:[\w.-]+/){0,16}[\w-]+(?:\.[\w-]+)+(?![\w/-]|\.[\w.])")
# Exclusion checks also cover hidden and extensionless files, which aren't candidates for change stamps.
MENTION = re.compile(r"(?<![\w./~-])(?:~?/)?(?:(?:[\w.-]+/){1,16}[\w.-]+|[\w-]*\.[\w.-]+)(?![\w/-])")
OID = re.compile(r"[a-f0-9]{40}(?:[a-f0-9]{24})?")


def _read(path, n=512):
    try:
        if stat.S_ISREG(os.stat(path, follow_symlinks=False).st_mode):
            with open(path, encoding="utf-8", errors="replace") as f:
                return f.read(n).strip()
    except OSError:
        pass
    return ""


def checkout(cwd):
    """The actual checkout, distinct from the common repo projects.py uses. No checkout commands or hooks."""
    here = tree = os.path.realpath(cwd)
    while tree != "/" and not os.path.exists(os.path.join(tree, ".git")):
        tree = os.path.dirname(tree)
    if tree == "/":
        return here, "", ""
    gd = os.path.join(tree, ".git")
    if os.path.isfile(gd):
        link = _read(gd)
        if not link.startswith("gitdir: "):
            return tree, None, ""
        gd = os.path.join(tree, link[8:])
    ref = _read(os.path.join(gd, "HEAD"))
    if OID.fullmatch(ref):
        return tree, "detached@" + ref, ref
    if not ref.startswith("ref: refs/heads/") or ".." in ref or redact.redact(ref) != ref:
        return tree, None, ""
    common = os.path.join(gd, _read(os.path.join(gd, "commondir")) or ".")
    name = ref[5:]
    oid = _read(os.path.join(common, name))
    if not oid:
        for row in _read(os.path.join(common, "packed-refs"), 65536).split("\n"):
            if row.endswith(" " + name):
                oid = row.split(" ")[0]
                break
    return tree, name[11:], oid if OID.fullmatch(oid) else ""


def stamp(tree, rel, excludes):
    """Cheap change detector for ordinary repo-relative files. Never open the file or follow a link."""
    if not PATH.fullmatch(rel) or os.path.isabs(rel) or ".." in rel.split("/"):
        return None
    path = os.path.join(tree, rel)
    if os.path.realpath(path) != path or transcripts.under(path, excludes):
        return None
    try:
        s = os.stat(path, follow_symlinks=False)
    except FileNotFoundError:
        return []
    except OSError:
        return None
    return [s.st_mtime_ns, s.st_size] if stat.S_ISREG(s.st_mode) else None


def fingerprint(data):
    return hashlib.sha256(data).hexdigest()[:24]


def tool_keys(ids):
    """Only opaque correlation keys. Never persist a raw host call ID."""
    return [fingerprint(i.encode()) if isinstance(i, str) and i else "" for i in ids[-TOOL_WINDOW:]]


def can_switch(registered, tree, branch, client):
    """Only Claude records the branch per message. A worktree or detached HEAD change stays out of scope."""
    return (
        client == "claude"
        and isinstance(registered, list)
        and len(registered) == 2
        and registered[0] == tree
        and all(isinstance(b, str) and b and not b.startswith("detached@") for b in (registered[1], branch))
    )


def checkpoint(entry, text, meta, excludes):
    """Taken outside the state lock. A capture can span slices, or end with just a final assistant message."""
    cwd = entry.get("start")
    if not cwd or not transcripts.local(meta.get("ended")) or transcripts.under(cwd, excludes):
        return None
    tree, branch, head = checkout(cwd)
    if branch is None or meta.get("mixed_branches") or transcripts.under(tree, excludes):
        return None
    observed = meta.get("branch") or entry.get("branch")
    if observed and branch and not branch.startswith("detached@") and observed != branch:
        return None  # a delayed capture after a branch switch cannot safely assign the work
    last = meta.get("cwd") or entry.get("last_cwd") or cwd
    if last != cwd and checkout(last)[0] != tree:
        return None
    older = entry.get("handoff") or {}
    raw = (text + "\n").encode("utf-8", errors="replace")
    registered = entry.get("registered_checkout")
    if registered and registered != [tree, branch]:
        client = meta.get("client") or entry.get("client") or "claude"
        if not (can_switch(registered, tree, branch, client) and meta.get("uniform_scope")):
            return None
        if older.get("branch") != branch and not any(map(user_request, parse_rows(raw))):
            return None
    pairs = []
    if len(raw) < TAIL and older.get("tree") == tree and older.get("branch") == branch:
        previous = _tail(entry)
        if previous:
            raw = previous + raw
            pairs = older.get("tools", [])
    pairs = (pairs + tool_keys(meta.get("tool_ids", [])))[-TOOL_WINDOW:]
    if len(raw) > TAIL:
        # Discard a partial first line. Even an indented continuation could otherwise look like a speaker.
        raw = raw[-TAIL:].partition(b"\n")[2]
    if not raw:
        return None
    paths = {}
    mentions = "\n".join(line for line in raw.decode("utf-8").split("\n") if not line.startswith(("R: ", "E: ")))
    for name in PATH.findall(mentions)[-24:][::-1]:
        name = name.removeprefix(tree + "/")
        if name not in paths and (info := stamp(tree, name, excludes)):
            paths[name] = info
        if len(paths) == MAX_FILES:
            break
    return {
        "tree": tree,
        "branch": branch,
        "head": head,
        "time": meta["ended"],
        "files": paths,
        "size": len(raw),
        "hash": fingerprint(raw),
        "tools": pairs,
    }


def _tail(entry):
    mark = entry["handoff"]
    if not archive.owns(entry, entry.get("archive")):
        return b""
    with open(entry["archive"], "rb") as f:
        size = mark["size"]
        if not 0 < size <= TAIL:
            return b""
        f.seek(-size, os.SEEK_END)
        tail = f.read(size)
    return tail if fingerprint(tail) == mark["hash"] else b""


def references_excluded(source, entry, tree, excludes, folders=()):
    """Check named files even if they were missing, excluded or outside the four change stamps at capture."""
    if not excludes:
        return False
    bases = {tree, entry.get("start"), entry.get("last_cwd"), *folders} - {None}
    seen = set()
    for _, role, value in source:
        if role not in "UAT":
            continue
        for match in MENTION.finditer(value):
            name = os.path.expanduser(match[0].rstrip("."))
            if not name or name in seen:
                continue
            seen.add(name)
            if len(seen) > 64 or any(
                transcripts.under(os.path.realpath(os.path.join(b, name)), excludes) for b in bases
            ):
                return True
    return False


def rows(entry, excludes=()):
    """Only whole archived entries, with byte positions from the end. Reject a changed or ambiguous source."""
    source = parse_rows(_tail(entry))
    return [] if references_excluded(source, entry, entry["handoff"]["tree"], excludes) else source


def user_request(row):
    """A host interruption notice is sometimes the last user-shaped record in an unfinished turn."""
    return row[1] == "U" and row[2].strip() not in (
        "[Request interrupted by user]",
        "[Request interrupted by user for tool use]",
    )


def parse_rows(tail):
    """Parse complete, redacted archive-format lines, keeping multi-line messages together."""
    size = len(tail)
    out = []
    for raw in tail.split(b"\n")[:-1]:
        line = raw.decode("utf-8", errors="replace")
        if line.startswith("  ") and out:
            out[-1][2] += "\n" + line[2:]
        elif re.match("^[UATERS]: ", line):
            out.append([size, line[0], line[3:]])
        size -= len(raw) + 1
    return out


def anchor(row):
    return [row[0], fingerprint(row[2].encode())]


def step_sentence(role, text):
    """An earlier plan may have been carried out. Keep the closing sentence only, including any conditions."""
    sentence = re.split(r"(?<=[.!?])\s+|\n+", text.rstrip())[-1]
    if re.search(r"(?i)\b(?:optional|maybe|if|unless|might|would|but|already|done|nothing|none)\b|\?", sentence):
        return ""
    if role == "A" and re.search(r"(?i)\b(?:you|your)\b|(?:^|: )(?:I|we) (?:can|could)\b", sentence):
        return ""
    if role == "U" and re.search(r"(?i)\bI(?:['’]ll| (?:will|can|(?:still )?need to))\b|\bmyself\b", sentence):
        return ""
    return sentence


def _supports(row, quote, note, excerpt, step=False):
    """Reject unrelated quotes, invented numbers and evidence from a turn outside this model input."""
    if quote not in row[2] or row[1] + ": " + row[2].replace("\n", "\n  ") not in excerpt:
        return False
    if step:
        sentence = step_sentence(row[1], row[2])
    else:
        sentence = next((s for s in re.split(r"(?<=[.!?])\s+|\n", row[2]) if quote in s), "")
    if quote not in sentence or sentence.endswith("?"):
        return False
    # Include the surrounding sentence. A quote cut just after "don't" must not assert permission.
    deny = r"(?i)\b(?:not|never|no|avoid|without|unless|forbid|skip)\b|n['’]t\b"
    if set(re.findall(deny, sentence.lower())) != set(re.findall(deny, note.lower())):
        return False
    terms = set(memory.terms(quote))
    if quote.casefold() not in note.casefold() and len(terms.intersection(memory.terms(note))) < 2:
        return False
    return set(re.findall(r"\b\d+\b", note)) <= set(re.findall(r"\b\d+\b", sentence))


def link(entry, ops, memory_path, written, text):
    """Only cite a committed fact if the model's quote belongs to the right speaker in this excerpt.
    Verify the *stored* text and file. A rejected, deleted, unfiled or subsequently replaced op is no proof."""
    mark = entry.get("handoff")
    if not mark or not any(op.get("quote") for op in ops):
        return
    source = rows(entry)
    files = {}
    for op in reversed(ops):
        q = op.get("quote")
        if op.get("op") not in ("add", "update") or not isinstance(q, str) or len(q.strip()) < 8:
            continue
        kind = op.get("type") or {"d": "decision", "o": "open"}.get(str(op.get("id"))[:1])
        if kind not in ("decision", "open") or kind in mark or q not in text:
            continue
        scope = source if kind == "decision" else source[-1:]  # an earlier plan may have been carried out
        want = memory.clip_words(op.get("text", ""), whole=True)
        roles = "U" if kind == "decision" else "UA"
        row = next((r for r in reversed(scope) if r[1] in roles and _supports(r, q, want, text, kind == "open")), None)
        if not row:
            continue
        for path in [memory_path] if kind == "open" else written:
            if path not in files:
                files[path] = memory.parse(disk.read(path))["facts"]
            for f in files[path]:
                if f["type"] != kind or f.get("pin") or op.get("id") and op["id"] != f["id"]:
                    continue
                value = f["text"]
                if kind == "open" and not value.startswith("Agent: "):
                    continue
                if value == want or kind == "open" and value == "Agent: " + want:
                    mark[kind] = {
                        "path": os.path.relpath(path, os.path.dirname(memory_path)),
                        "id": f["id"],
                        "hash": fingerprint(value.encode()),
                        "source": anchor(row),
                        "at": row[2].rindex(q) if kind == "open" else row[2].index(q),
                    }
                    break
            if kind in mark:
                break


# Summarize an observed result, never send raw tool output. A successful tool call alone proves no test passed.
TEST = re.compile(
    r"(?:(?:uv run|python3? -m) )?(?:pytest|unittest)|(?:npm|pnpm|yarn|cargo|go) test|jest|vitest"
    r"|(?:/usr/bin/)?python3? (?:-I )?(?:-B )?tests/run\.py"
)
COUNT = r"\d+ (?:failed|passed|skipped|errors?|xfailed|xpassed)"
COUNTS = re.compile(r"\b" + COUNT + r"\b")
# The archive flattens stdout. Look for a short summary or the final pytest or Jest summary marker.
SUMMARY = re.compile(
    r"(?:^|(?:^| )(?:Tests:|\[100%\]|={3,}) )"
    rf"{COUNT}(?:, {COUNT})*"
    r"(?:(?:, \d+ warnings?)?(?: in \d+(?:\.\d+)?s)?(?: =+)?"
    r"|, \d+ total(?: Snapshots: \d+ total)?(?: Time: \d+(?:\.\d+)? ?s)?(?: Ran all test suites\.)?)$"
)


# Codex can wrap one shell call in JavaScript. Recognize the entire script, including what it printed.
EXEC = r"await\s+tools\.exec_command\(\s*\{(?P<args>[^{}]+)\}\s*\)"
ASSIGN = r"(?:const|let|var)\s+(?P<var>[a-zA-Z_]\w*)\s*=\s*"
PRINT = r"(?:\s*;\s*|[ \t]*\n\s*)text\(\s*(?P=var)(?P<output>\.output)?\s*\)"
ARG = re.compile(r"""(['"]?)(?P<key>\w+)\1\s*:\s*(?:(['"`])(?P<string>[\w :./=-]+)\3|[0-9]+)""")

# A script can name a runner even if the helper is opaque, still running or cut off. Only the
# fixed name at the start of a command literal is safe to quote. This cannot prove the command ran.
TEST_REFERENCE = re.compile(
    r"exec\s+(?:(?:text\(\s*\(?\s*|(?:const|let|var)\s+\w+\s*=\s*)?"
    r"""await\s+tools\.exec_command\(\s*\{\s*['"]?cmd['"]?\s*:\s*"""
    r"""|await\s+eval\(load\(['"]\w+['"]\)\)\(\s*)['"\x60]"""
    rf"""({TEST.pattern})(?=[\s'"\x60]|$)"""
)


def _exec_call(script):
    """Only literal arguments. A clipped call could omit another command or a fabricated result."""
    if len(script) >= transcripts.TOOL_INPUT_CHARS:
        return None
    script = script.strip().removesuffix(";").rstrip()
    wrapper = (
        re.fullmatch(r"text\(\s*" + EXEC + r"\s*\)", script)
        or re.fullmatch(r"text\(\s*\(\s*" + EXEC + r"\s*\)(?P<output>\.output)\s*\)", script)
        or re.fullmatch(ASSIGN + EXEC + PRINT, script)
    )
    if not wrapper:
        return None
    args = {}
    for part in wrapper["args"].rstrip().removesuffix(",").split(","):
        m = ARG.fullmatch(part.strip())
        if not m or m["key"] in args:
            return None
        allowed = ("cmd", "workdir") if m["string"] else ("yield_time_ms", "max_output_tokens")
        if m["key"] not in allowed:
            return None
        args[m["key"]] = m["string"]
    return args.get("cmd"), args.get("workdir", ""), bool(wrapper.groupdict().get("output"))


def _unique(items):
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError("duplicate object key")
    return obj


SCRIPT = re.compile(r"^Script completed(?: Wall time:? [0-9]+(?:\.[0-9]+)? seconds)? Output: ?")
# A clipped serialized exec_command result can still have its complete status before the cut in stdout.
CLIPPED = re.compile(
    r'\{"chunk_id":"[0-9a-f]+","wall_time_seconds":[0-9]+(?:\.[0-9]+)?(?:e[+-]?[0-9]+)?,"exit_code":([0-9]{1,3}),'
    r'(?:"original_token_count":[0-9]+,)?"output":"(?:[^"\\]|\\.)*\\?'
)


def _exec_result(value, output_only):
    clipped = len(value) >= archive.ARCHIVE_RESULT_CHARS
    value = SCRIPT.sub("", value)
    if output_only:
        if clipped or value.startswith(("Script ", "Process running ", "Warning: truncated output", "{")):
            return "", ""
        return value, ""  # text(r.output) omits process metadata
    if clipped:
        prefix = CLIPPED.fullmatch(value)
        return "", "exit " + prefix[1] if prefix else ""
    try:
        obj = json.loads(value, object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        return "", ""
    if not isinstance(obj, dict) or obj.get("session_id") is not None:
        return "", ""
    code, out = obj.get("exit_code"), obj.get("output")
    if type(code) is not int or not 0 <= code <= 999 or not isinstance(out, str):
        return "", ""
    return "" if out.startswith("Warning: truncated output") else out, f"exit {code}"


def _command(value):
    """Command, working directory and Codex output mode (None for a direct shell call)."""
    tool, _, body = value.partition(" ")
    if tool == "exec":
        return _exec_call(body)
    if tool == "Bash":
        return body, "", None
    if tool in ("exec_command", "shell_command"):
        try:
            obj = json.loads(body, object_pairs_hook=_unique)
        except (ValueError, RecursionError):
            return None
        if isinstance(obj, dict):
            return obj.get("cmd") or obj.get("command"), str(obj.get("workdir") or obj.get("cwd") or ""), None
    return None


def inspection(value):
    """Only familiar inspection tools or a single, literal shell command."""
    if re.match(r"(?:Read|Glob|Grep) ", value):
        return True
    call = _command(value)
    return bool(
        call
        and isinstance(call[0], str)
        and re.fullmatch(
            r"""(?:cat|rg|grep|head|tail|ls|sed -n|git (?:status|diff|show|log)) [\w.,: /'"=-]+""", call[0]
        )
    )


def checks(source, tools):
    """Two latest test results by invocation, even if parallel retries finish in reverse order."""
    results, seen, found = {}, set(), []
    records = [row for row in source if row[1] in ("T", "R", "E")]
    for key, record in zip(reversed(tools), reversed(records)):
        if record[1] != "T":
            results[key] = record
            continue
        call = _command(record[2])
        if not call:
            continue
        cmd, cwd, output_only = call
        if not isinstance(cmd, str) or not re.fullmatch(r"[\w :./=-]{1,160}", cmd):
            continue
        test = TEST.match(cmd)
        if not test or cmd[test.end() : test.end() + 1] not in ("", " "):
            continue
        # Even an unfinished or ambiguous retry supersedes an older result in the same directory.
        if (cmd, cwd) in seen:
            continue
        seen.add((cmd, cwd))
        if not key or tools.count(key) != 2 or key not in results:
            continue
        row = results[key]
        _, role, value = row
        if output_only is not None:
            if role != "R":
                continue
            value, exit_info = _exec_result(value, output_only)
            summary = SUMMARY.search(" ".join(value.split()))
            value = summary[0] if summary else ""
        else:
            code = re.search(r"\b(?:Process exited with code|Exit code:?)[ ]+(\d{1,3})\b", value)
            exit_info = "exit " + code[1] if code else "tool error" if role == "E" else ""
        counts = COUNTS.findall(value)
        if len(counts) > 4:
            counts.sort(key=lambda c: not re.match(r"[1-9]\d* (?:failed|errors?)", c))
        result = ", ".join(filter(None, [*counts[:4], exit_info]))
        if result:
            found.append((record, row, cmd, result))
            if len(found) == 2:
                break
    return found[::-1]
