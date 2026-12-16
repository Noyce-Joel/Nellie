"""The store on disk: its file names, atomic writes, reads that never raise, the .last copy, and
Claude Code's settings.json."""

import datetime as dt
import glob
import json
import os

USER_MD = "profile.md"  # the user layer: one file for every project
# rules.md: ~/.nellie/rules.md for every project, projects/<key>/rules.md for one. Rules are shown first in every
# digest; Candidates are kept with their proof and never shown. A line is "<rule> · <proof>": only the rule is shown.
RULES_MD = "rules.md"  # active lines per file
# forgotten.md, beside the files it is for (the store's root, or a project's folder): the lines you deleted. Never
# shown, never sent to a model; delete a line there to let Nellie store it again.
FORGOTTEN = "forgotten.md"
# trash.md, beside forgotten.md: every line a model op or a cap took out of a file there, or rewrote, verbatim. Never
# shown or sent to a model. Task allocation checks recent retirements locally. Copy a line back to restore it.
TRASH = "trash.md"


def read(path):
    """A file's text, or "" if there is no such file. Anything else raises: a file that exists but can't be read (no
    permission, a link to a volume that isn't mounted, bad encoding) is never taken for an empty one, and written over."""
    if not path:
        return ""
    try:
        with open(path, encoding="utf-8", newline="") as f:
            return f.read()
    except FileNotFoundError:
        if os.path.islink(path):
            raise
        return ""


def load(path, default):
    """A JSON file's value, or `default` if it can't be read or parsed."""
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError, RecursionError):
        return default


def store_glob(store, *tail):
    """The paths that match projects/*/<tail> under `store` (the store's own path escaped, not matched)."""
    return glob.glob(os.path.join(glob.escape(store), "projects", "*", *tail))


def utc_today():
    return dt.datetime.utcnow().date().isoformat()


def user_settings():
    """Claude Code's user settings.json ($CLAUDE_CONFIG_DIR, else ~/.claude), read only; {} if it can't be read."""
    s = load(os.path.join(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude"), "settings.json"), {})
    return s if isinstance(s, dict) else {}


def last_written_path(path):
    """nellie's copy of memory.md (.memory.last) or profile.md (.profile.last) as it last wrote it: what tells a hand
    edit from nellie's own text."""
    return os.path.join(os.path.dirname(path), f".{os.path.splitext(os.path.basename(path))[0]}.last")


def stat(path):
    try:
        st = os.stat(path)
        return st.st_mtime_ns, st.st_size
    except OSError:
        return None


def atomic_write(path, text):
    import tempfile  # here, not at the top: the PreToolUse hook loads this module and never writes (22 ms)

    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or ".", prefix=".tmp.")
    with os.fdopen(fd, "w", encoding="utf-8", errors="replace", newline="") as f:
        f.write(text)
    os.replace(tmp, path)
