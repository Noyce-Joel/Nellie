"""PreToolUse: approve reads that stay inside ~/.nellie, so you are never asked."""

import json
import os
import re
import shlex
import sys

from nellie import config, projects

READ_ONLY = {"grep", "egrep", "fgrep", "find", "ls", "cat", "head", "tail", "wc"}
FIND_ACTS = {"-exec", "-execdir", "-ok", "-okdir", "-delete", "-fprint", "-fprint0", "-fprintf", "-fls", "-files0-from"}


def allow():
    """PreToolUse, so there's no setup step: approve a Read inside ~/.nellie, or a Bash command
    that can only read there. That's one of READ_ONLY (find without FIND_ACTS), optionally piped into head, tail,
    wc or cut, with no other shell syntax and every file it may open inside ~/.nellie, bare words too. A list may
    start with `cd <a folder inside>`: the parts after it read relative to that folder. A | inside quotes is
    part of a word ("grep -E 'a|b'"), 2>/dev/null only silences errors, and a Bash path may end in a glob whose
    folder is inside (sessions/*.md). Anything else gets no answer, so Claude Code's own rules decide, and your deny
    rules still win."""
    base = os.path.realpath(config.M)
    exclusions = projects.excluded()

    def inside(p, glob=False, cwd=None):  # absolute or ~/, or relative to a cwd known to be inside (after a cd)
        if cwd and not p.startswith(("/", "~")):
            p = os.path.join(cwd, p)
        head, tail = os.path.split(p)
        if glob and any(ch in tail for ch in "*?[") and ".." not in p.split("/"):  # what a glob matches is in head
            p = head  # ponytail: a planted symlink it matches is the open symlink gap, as for grep -R and find -L
        real = os.path.realpath(os.path.expanduser(p))
        if exclusions:
            rel = os.path.relpath(real, base).split(os.sep)
            if rel in (["."], ["projects"]) or rel[0] == "projects" and projects.blocked(rel[1]):
                return False  # a broad store read may include excluded memory
        return (
            p.startswith(("/", "~/"))
            and not any(ch in p for ch in "*?[")
            and (real == base or real.startswith(base + os.sep))
        )

    def opened(cmd, *args):  # every word the command may open as a file; an option that may name one fails inside()
        if cmd == "find":  # find [-HLPEXdsx]... path... expression: -f names a path, so any other option refuses
            i = 0
            while i < len(args) and re.fullmatch(r"-[HLPEXdsx]+", args[i]):
                i += 1
            ps = []
            while i < len(args) and args[i][:1] not in "-!(":
                ps.append(args[i])
                i += 1
            return ps + ["/"] * (i < len(args) and re.fullmatch(r"-[A-Za-z]", args[i]) is not None)  # "/": refused
        words = [
            a
            for i, a in enumerate(args)
            if a[:1] != "-"
            and not (cmd in ("head", "tail") and i and args[i - 1] in ("-n", "-c"))
            and not (cmd == "cut" and i and args[i - 1] in ("-b", "-c", "-f"))
        ]  # not find's expression, a count or cut's list
        hidden = [
            a
            for a in args
            if re.match(r"--($|.*(file|from|regexp))", a) or "grep" in cmd and re.match(r"-[^-]*[ef]", a)
        ]
        return hidden + (words[1:] if "grep" in cmd else words)  # grep's first plain word is its pattern

    def reads_memory(cmd, cwd=None):
        cmd = re.sub(r"(?<!\S)2>(/dev/null|&1)(?!\S)", "", cmd)  # silence errors, or join them to the output
        lex = shlex.shlex(cmd, posix=True, punctuation_chars="|")  # a | in quotes stays in its word
        lex.whitespace_split, lex.commenters = True, ""
        toks, stages = list(lex), [[]]
        for t in toks:
            stages.append([]) if t == "|" else stages[-1].append(t)
        first, *rest = stages
        if not first or any(t != "|" and t.strip("|") == "" for t in toks):
            return False  # nothing before a pipe, or ||
        # what the shell acts on: '…' is literal, and in "…" only $, ` and \ (other than grep's \| ) can act
        # one left-to-right pass, so whichever quote opens first wins, as in the shell
        bare = re.sub(
            r"'[^']*'|\"([^\"]*)\"",
            lambda m: "''" if m.group(1) is None else '"' + re.sub(r"[^$`\\]", "", m.group(1).replace("\\|", "")) + '"',
            cmd,
        )
        if any(
            re.search(r"[*?[]", w)
            and not re.match(r"/|~/|--[a-z-]+=", w)
            and not (cwd and re.match(r"[A-Za-z0-9_]", w) and ".." not in w.split("/"))
            for w in bare.split()
        ):
            return False  # an unquoted glob the shell expands in the cwd (grep .* x): only a checked path may glob,
            # or --opt=glob, which could only match a file named "--opt=…"; after a cd into memory, a glob that
            # starts with a plain character expands to names in that folder, never to a dot name or an option
        if (
            any(ch in bare for ch in "$`\\{}<>;&()\n\r")
            or first[0] not in READ_ONLY
            or first[0] == "find"
            and FIND_ACTS & set(first)
        ):
            return False  # expansion, escapes, redirection, lists or subshells; or a command that can write or run
        if not all(
            s
            and s[0] in ("head", "tail", "wc", "cut")
            and not opened(*s)
            and all(
                re.fullmatch(r"-[A-Za-z0-9]+|[0-9]+" + (r"|-?[bcf]?[0-9][0-9,-]*" if s[0] == "cut" else ""), a)
                for a in s[1:]
            )
            for s in rest
        ):  # a filter reads nothing but the pipe
            return False
        paths = opened(*first) + [a for a in first[1:] if "/" in a or a.startswith("~")]
        return bool(paths or cwd) and all(inside(a, glob=True, cwd=cwd) for a in paths)

    def parts(cmd):  # split on ; and && outside quotes; anything odd (a stray &, ;;, an empty part) gives None
        out, cur, q, i = [], "", None, 0
        while i < len(cmd):
            ch = cmd[i]
            if q:
                q = None if ch == q else q
            elif ch in "'\"":
                q = ch
            elif ch == ";" or cmd.startswith("&&", i):
                out.append(cur)
                cur, i = "", i + (2 if ch == "&" else 1)
                continue
            cur += ch
            i += 1
        out.append(cur)
        return None if q or any(not p.strip() for p in out) else [p.strip() for p in out]

    def reads_all(cmd):  # a list of searches: every part reads memory, or is an echo of plain words
        if re.search(r"[^\x20-\x7e]", cmd):
            return False  # tabs, newlines, other controls and non-ASCII: whitespace Python and the shell split apart
        # `cd <folder> && …`: an existing folder inside memory, given absolutely and without .. (the shell's cd
        # walks .. through a symlink as typed, not as resolved), and && so the rest never runs if the cd fails
        # Only the literal form printed by the digest: an optional unquoted ~/ and one single-quoted
        # string, with shlex.quote's escape for an apostrophe. Never expand a quoted tilde or accept a substitution.
        m = re.match(r"""cd ([~/][A-Za-z0-9_./~-]*|(?:~/)?'(?:[^']|'"'"')*') && """, cmd)
        cwd = None
        if m:
            folder = shlex.split(m[1])[0]
            if not (folder.startswith("/") or m[1].startswith("~/")) or ".." in folder.split("/") or not inside(folder):
                return False
            cwd = os.path.realpath(os.path.expanduser(folder))
            cwd = cwd if os.path.isdir(cwd) else None
        if m and not cwd:
            return False
        ps = parts(cmd[m.end() :] if cwd else cmd) or []

        def echo(p):  # a separator: no glob, ~ or quote
            return re.fullmatch(r"echo( [A-Za-z0-9_=-]+)*", p) is not None

        return any(reads_memory(p, cwd) for p in ps) and all(reads_memory(p, cwd) or echo(p) for p in ps)

    try:
        ev = json.load(sys.stdin)
        ti = ev["tool_input"]
        ok = (
            inside(ti["file_path"])
            if ev["tool_name"] == "Read"
            else ev["tool_name"] == "Bash" and reads_all(ti["command"])
        )
        if ok and not projects.hook_blocked(None, ev):
            print(
                json.dumps(
                    {
                        "hookSpecificOutput": {
                            "hookEventName": "PreToolUse",
                            "permissionDecision": "allow",
                            "permissionDecisionReason": "nellie: reads only inside ~/.nellie",
                        }
                    }
                )
            )
    except Exception:  # noqa: BLE001 - no output = Claude Code's normal permission flow
        pass
