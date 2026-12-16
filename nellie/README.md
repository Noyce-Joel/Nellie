# Nellie

Local memory for Claude Code and Codex. Nellie keeps Markdown for each repo in `~/.nellie` and hands
it to the next session. [Read the full documentation](https://github.com/Noyce-Joel/Nellie#readme).

```
/plugin install nellie --marketplace Noyce-Joel/Nellie
```

## What it runs

Every hook runs `hook.sh` (POSIX `sh`). Some hooks then run the standard-library Python package in `nellie/` with
the system's `/usr/bin/python3`. Nothing is downloaded or installed.

- **Session start** prints the repo’s digest and any handoff for this checkout, then starts a short job.
- **Turn and session end** hooks save redacted conversation in `~/.nellie`.
- **Before an Edit, Write or MultiEdit** in Claude Code, Nellie looks up facts that name that file.
- **On a prompt**, Nellie looks up stored facts that share the prompt’s identifiers. In either client,
  ask “Pick up where Claude Code left off” or “Pick up where Codex left off” in the same checkout and branch.
  Nellie can quote a recent turn before the source session closes, even without a summary.
- **Before a Bash call**: a rule you typed with `ask:` or `deny:` makes Claude Code ask or refuse. A command that
  only reads inside `~/.nellie` (grep, find, ls, cat, head, tail, wc), and a Read there, is approved without a prompt.

Two optional skills run only when you call them. `nellie-rule` saves a rule you dictate.
Use `/nellie:nellie-profile` in Claude Code or `$nellie-profile` in Codex to draft and review the background
shared with both clients in every enabled project. You can also edit `~/.nellie/profile.md` directly.

## What it sends, and where

- **Model calls.** A background job sends redacted conversation text to a `claude -p --model haiku` call (for Codex
  sessions, `codex exec`), through the login or provider that CLI already uses. At most 80 calls a day by default.
  When the `claude` CLI has no saved login, it passes your existing `ANTHROPIC_API_KEY` on to that CLI.
- **GitHub.** If `gh` is installed, the job runs `gh pr view` for pull requests named in open work (at most 10 a
  job), which sends the repo name and PR number to GitHub.
- **Client context.** The receiving client and its provider can see the digest, reminders and any pickup excerpt
  you request, including redacted text from the other client. Set `"handoff": "off"` in `~/.nellie/options.json`
  to disable both forms of handoff.
- **Profile review.** Your current provider sees the draft and any project excerpts you request in chat.
  Skipping the save leaves the chat history intact. Profile review adds no background calls.

Secrets are redacted by shape before anything is stored or sent, and text inside `<private>…</private>` is dropped.
Set `model` to `none` to stop background model calls. [Privacy policy](https://github.com/Noyce-Joel/Nellie/blob/main/PRIVACY.md).

MIT licence.
