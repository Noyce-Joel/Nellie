"""python3 -I <plugin>/nellie <command>: what hook.sh runs, and what you run (see cli)."""

import os
import sys

# Python puts this folder itself on sys.path; the package must come from the folder above it, imported once.
_pkg = os.path.dirname(os.path.realpath(__file__))
sys.path[:] = [os.path.dirname(_pkg)] + [p for p in sys.path if p and os.path.realpath(p) != _pkg]

if sys.argv[1:2] == ["allow"]:  # PreToolUse, before every tool call that names ~/.nellie: load nothing else
    from nellie import allow

    allow.allow()
elif sys.argv[1:2] in (["start"], ["edit"]):
    import json

    from nellie import config, disk, projects

    key = sys.argv[2]
    if projects.hook_blocked(key, json.load(sys.stdin)):
        sys.exit(1)
    if sys.argv[1] == "start":
        path = os.path.join(config.M, "projects", key, "inject.json")
        sys.stdout.write(disk.read(path if key and os.path.isfile(path) else config.GLOBAL))
elif sys.argv[1:2] == ["recall"]:  # UserPromptSubmit, every prompt: the same
    from nellie import recall

    recall.prompt(sys.argv[2] if len(sys.argv) > 2 else "")
elif sys.argv[1:2] == ["gate"]:  # PreToolUse on Bash, when a gate's words are in the call: the same
    from nellie import recall

    recall.gate(sys.argv[2])
else:
    from nellie import cli

    cli.main()
