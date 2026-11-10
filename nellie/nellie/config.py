"""Where the store lives, the options you set, and the tunables the jobs share."""

import json
import os
import time

from nellie import disk

M = os.path.expanduser("~/.nellie")
STATUS = os.path.join(M, "status.json")
LEDGER = os.path.join(M, "ledger.tsv")
LOCK = os.path.join(M, "lock")
LOCK_STATE = os.path.join(M, "lock.state")
LOG = os.path.join(M, "nellie.log")
STATE2, VERSION = os.path.join(M, "state.v2.json"), 2
USER = os.path.join(M, disk.USER_MD)  # profile.md: every repo
RULES = os.path.join(M, disk.RULES_MD)  # every repo's rules
GLOBAL = os.path.join(M, "inject.global.json")  # their digest
PENDING = os.path.join(M, "pending.stamp")  # touched by every capture: the distill lock holder looks again
PLUGIN = "nellie@nellie"  # its key in settings.json: this repo is the marketplace
PATHS = os.path.join(M, "paths.tsv")  # the folder lookup
GH = os.path.join(M, "gh.json")  # PR and commit states
DAY_S = 24 * 3600


def opt(name, default):
    """A plugin option: what you saved (settings.json pluginConfigs, as /plugin or `claude plugin configure` writes
    it) first, so a terminal and a session started before the change see it too; else the hook's environment."""
    saved = disk.user_settings().get("pluginConfigs")
    saved = saved.get(PLUGIN) if isinstance(saved, dict) else None
    saved = saved.get("options") if isinstance(saved, dict) else None
    v = (
        saved[name]
        if isinstance(saved, dict) and name in saved
        else os.environ.get("CLAUDE_PLUGIN_OPTION_" + name.upper(), "")
    )
    if v in ("", None):  # Codex has no options screen: ~/.nellie/options.json, e.g. {"codex_model": "gpt-6.1-sol"}
        o = disk.load(os.path.join(M, "options.json"), {})
        v = o.get(name, "") if isinstance(o, dict) else ""
    v = ",".join(map(str, v)) if isinstance(v, list) else v  # paths as a list, if you edited them by hand
    try:  # a number option may come as "100.0"
        return default if v in ("", None) else type(default)(float(v) if isinstance(default, int) else v)
    except (ValueError, OverflowError, TypeError):
        return default


def save(path, obj):
    disk.atomic_write(path, json.dumps(obj, indent=1))


def disabled():
    """Nellie turned off in settings.json. A session keeps the hooks it loaded, so every job checks this first."""
    ep = disk.user_settings().get("enabledPlugins")
    return isinstance(ep, dict) and ep.get(PLUGIN) is False


def calls_today(now=None):
    """Model calls (attempts) since your local midnight; the ledger's times are UTC. A ledger that is there
    but can't be read raises: then the cap can't be checked, so no call is made."""
    midnight = time.mktime(time.localtime(now)[:3] + (0, 0, 0, 0, 0, -1))  # mktime: right on DST change days
    since = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(midnight))
    try:
        return sum(1 for line in open(LEDGER, errors="replace") if line[:19] >= since)
    except FileNotFoundError:
        return 0


def budget():
    """The digest's size: inject_chars, kept in plugin.json's range and under the hook output cap of 10,000 chars."""
    return max(1500, min(opt("inject_chars", 5000), 9000))
