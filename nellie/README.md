# Nellie

Local memory for Claude Code (and Codex). Nellie keeps a small markdown memory for each repo in `~/.nellie` and hands
it to the next session. Full documentation: https://github.com/Noyce-Joel/Nellie#readme

```
/plugin install nellie --marketplace Noyce-Joel/Nellie
```

## What it runs

Every hook runs `hook.sh` (POSIX `sh`). Some hooks then run the standard-library Python package in `nellie/` with
the system's `/usr/bin/python3`. Nothing is downloaded or installed.

- **Session start** prints the repo's ready-made digest, then starts a background job.
- **End of each turn, session end**: a background job archives the turn, redacted, into `~/.nellie`. No model call.
- **Before an Edit, Write or MultiEdit** (`sh` only): the stored facts that name that file.
- **On a prompt**: the stored facts that share the prompt's identifiers.
- **Before a Bash call**: a rule you typed with `ask:` or `deny:` makes Claude Code ask or refuse. A command that
  only reads inside `~/.nellie` (grep, find, ls, cat, head, tail, wc), and a Read there, is approved without a prompt.

It ships one skill, `nellie-rule`, which runs only when you call it: the agent types a rule you dictate into
`~/.nellie`. It is a markdown file, with no code of its own.

## What it sends, and where

- **Model calls.** A background job sends redacted conversation text to a `claude -p --model haiku` call (for Codex
  sessions, `codex exec`), through the login or provider that CLI already uses. At most 80 calls a day by default.
  When the `claude` CLI has no saved login, it passes your existing `ANTHROPIC_API_KEY` on to that CLI.
- **GitHub.** If `gh` is installed, the job runs `gh pr view` for pull requests named in open work (at most 10 a
  job), which sends the repo name and PR number to GitHub.
- Nothing else. No telemetry, no server, no network code of its own. Memory never leaves `~/.nellie` otherwise.

Secrets are redacted by shape before anything is stored or sent, and text inside `<private>…</private>` is dropped.
Set `model` to `none` to make no model calls at all. Privacy policy: https://github.com/Noyce-Joel/Nellie/blob/main/PRIVACY.md

MIT licence.
