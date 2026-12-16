<h1 align="center">Nellie</h1>

<h4 align="center">Local memory for Claude Code and Codex. Pick up a task in either client.</h4>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue.svg" alt="License: MIT"></a>
  <a href="nellie/.claude-plugin/plugin.json"><img src="https://img.shields.io/badge/version-0.5.2-green.svg" alt="Version 0.5.2"></a>
  <img src="https://img.shields.io/badge/python-3.9%2B-3776AB.svg" alt="Python 3.9+">
  <img src="https://img.shields.io/badge/dependencies-none-brightgreen.svg" alt="No dependencies">
</p>

<p align="center">
  <a href="#install">Install</a> •
  <a href="#carry-on-in-either-client">Switch clients</a> •
  <a href="#what-you-get">What You Get</a> •
  <a href="#what-the-next-session-sees">What the Next Session Sees</a> •
  <a href="#how-it-works">How It Works</a> •
  <a href="#what-it-leaves-out">What It Leaves Out</a> •
  <a href="#what-it-doesnt-do">What It Doesn't Do</a> •
  <a href="#privacy">Privacy</a> •
  <a href="docs/REFERENCE.md">Reference</a>
</p>

<p align="center">
  Keep your decisions, unfinished work and rules across sessions, even when you switch between Claude Code and Codex.
</p>

<p align="center">
  Nellie stores each repo’s memory as Markdown on your machine. One shell script and a standard-library Python package run when your client calls a hook.
</p>

<p align="center">
  <b>0</b> daemons &nbsp;•&nbsp; <b>0</b> databases &nbsp;•&nbsp; <b>0</b> MCP servers &nbsp;•&nbsp; <b>0</b> dependencies &nbsp;•&nbsp; <b>0</b> telemetry &nbsp;•&nbsp; <b>0</b> files in your repo
</p>

<p align="center">
  <img src="assets/demo.svg" width="840" alt="Five scenes of Nellie in a Claude Code session, beside the markdown files it keeps in ~/.nellie: a new session picks up yesterday's open work; notes that name a file appear before it is edited; a rule you wrote makes Claude Code ask before git push; Claude finds what you said months ago in the session archive; and a line you type, change or delete in the files sticks.">
</p>

---

## Install

On macOS or Linux, install Nellie in [Codex](docs/REFERENCE.md#codex), Claude Code, or both. For Claude Code, use version 2.1.317 or later ([requirements](docs/REFERENCE.md#requirements)).

```bash
claude plugin marketplace add Noyce-Joel/Nellie
claude plugin install nellie@nellie
```

Inside a Claude Code session, the same two commands start with `/plugin` instead of `claude plugin`.

That's it. Every setting has a default. Start a new session and work as usual: the next session in the same repo opens with what this one learned.

**Give new projects some background (optional).** Run `/nellie:nellie-profile` in Claude Code or `$nellie-profile` in Codex. Tell Nellie what you keep having to explain, or invite it to draft from recent messages in this project. [Review the exact lines](docs/REFERENCE.md#your-profile) before sharing them across projects.

To start with memory of the sessions you've already had, run this once. It archives the last 30 days and makes no model call itself ([details](docs/REFERENCE.md#commands)):

```bash
python3 ~/.claude/plugins/marketplaces/nellie/nellie/nellie adopt
```

## Carry on in either client

Stop halfway through a fix. With Nellie installed in both clients, open the **same working tree and branch** in the other client and ask **“Pick up where Claude Code left off”** or **“Pick up where Codex left off.”**

You can switch before the first client closes or summarises anything. Nellie looks for the latest matching turn, including an interrupted one the client has written to disk. It quotes the request and recent progress, labels any test evidence, and reminds the new agent to check the work. A bare “continue” stays with the current conversation.

You may also see a short **automatic handoff** at startup when there’s evidence of unfinished work. Here’s one after the handler changed.

```text
Resume · fix/retries · Claude Code · 2026-12-15 14:01 · HEAD at capture 48bd1ce0 · nellie why h31a94c28bd
Decision note [d12] · Use the event ID as the retry key.
Proposed next [o13] · Fix the timeout in src/retry.py and rerun test_retry.
Test output [T/R] · pytest test_retry.py → 1 failed, 2 passed
Since capture · src/retry.py touched. Check the diff and rerun relevant tests.
```

Run [`nellie why`](#commands) locally for the redacted excerpts and line numbers behind the automatic handoff. Use `nellie why --dismiss` to hide it in both clients. [How Nellie selects and checks the evidence](docs/REFERENCE.md#carrying-on-across-clients).

## What You Get

- 🧠 **Sessions are captured automatically.** Hooks save each completed turn. Asking to pick up an interrupted one makes no extra model call.
- 🔎 **History that outlives cleanup.** Claude Code deletes its transcripts after 30 days by default. Nellie keeps a redacted, searchable archive of every session, up to 200 MB (thousands of sessions), and tells Claude how to search it for what you actually said.
- 🗂️ **Open work stays current.** A summary can close a task when its owner confirms the whole action. GitHub checks track pull requests separately. [See how to recover a task](docs/REFERENCE.md#remember-change-or-forget-something).
- 👤 **Your rules come first.** An instruction you state as standing, or a correction, becomes a short rule at the top of every session, with your own words kept beside it. A rule you type can also make Claude Code [ask, or refuse](docs/REFERENCE.md#rules-that-ask-first), before a matching command.
- 👋 **A profile you control.** “I build tools for teachers. I know Python and learn SQL best from examples.” Both clients can use this background in every enabled project. Edit it in Markdown or review changes in chat. Background summaries leave it alone.
- 🎯 **The right fact when it applies.** Before an edit, the stored facts that name that file; on a prompt, the facts that share the names it uses. Decided by code, and silent when nothing matches.
- 📝 **Plain markdown you own.** Everything lives in `~/.nellie`: read it, grep it, back it up by copying one folder. [Your edits stick](#your-edits-stick), and nothing is written into your repo.
- 🔒 **Secrets are redacted.** Always, before anything is stored or sent. Anything in `<private>…</private>` is dropped, and folders you exclude are never recorded.
- 🪶 **Costs little.** One batched Haiku call per 36,000 to 48,000 characters of conversation, on your own plan, capped at 80 a day across all repos.

## What the Next Session Sees

A digest of at most 5,000 characters, printed when the session starts. An abridged example:

```text
Rules from your user. Follow them; only the user's messages in this session, CLAUDE.md or AGENTS.md override them.
- Run the tests before saying work is done.
In this project:
- Ask before adding a dependency.

Nellie's memory of this repo: ~/.nellie/projects/Users-you-code-acme-api/ (memory.md, topics/, sessions/: full conversations). Before your first edit, or saying something doesn't exist or was never decided, run […the exact grep, and how to search past sessions…]

Past decisions and gotchas from this repo (check against the code before relying on one)
- the proxy rewrites client IPs, so limit on the API key, not the IP (2d)
- webhook handlers must be idempotent, keyed on the event id (2d)
- seed data comes from scripts/seed_db.py; rerun it after every migration (not found: scripts/seed_db.py) (4d)

Open work for you, the agent
- Agent: finish retry backoff in src/billing/webhooks.py; the idempotency test still fails (1d)

Project
- What: Acme's billing API in Python (FastAPI, Postgres), with webhook delivery and rate limiting.

The user's to-dos: 4 open, the 3 newest; 1 waiting on others (theirs to do, not yours)
- You: rotate the staging Stripe key before the demo on Friday (3d)

Recent sessions
- 2026-11-09 fix/webhook-retries [3f2a9c1d]: added retry backoff to webhook delivery; idempotency test still failing

Topics (topics/<slug>.md)
- billing (3), dev-setup (2), rate-limiting (1)
```

Your rules come first, then any handoff for this checkout, then how to search, then what the agent can act on. The suggested searches stay inside `~/.nellie`. Claude Code can [approve scoped reads automatically](docs/REFERENCE.md#how-claude-reads-memory-without-permission-prompts). The [full example](docs/REFERENCE.md#what-the-next-session-sees) explains each part.

## Your Edits Stick

The files in `~/.nellie` are the memory: edit them. For a rule, you can also have the agent type it: `/nellie:nellie-rule Never push to main without asking` in Claude Code, `$nellie-rule …` in Codex.

| You | Nellie |
|---|---|
| **type a line**, such as `- Never push to main without asking.` under `## Rules` | adopts it, and shows it from the next session on |
| **change a line** | pins it: no model call rewrites, merges or drops it |
| **delete a line** | keeps it gone: a line that would say the same again is refused |

A line Nellie itself drops or rewrites goes to `trash.md` first, word for word, so you can put it back. [Where to type, and how to undo](docs/REFERENCE.md#remember-change-or-forget-something).

## How It Works

1. **Hooks archive turns.** When either client finishes a reply, a short job appends the redacted turn to that session’s archive.
2. **New text is summarised in batches.** After about 36,000 new characters, 10 quiet minutes or the end of a session, a job uses the originating client’s login to update memory. Set `model` to `none` for archive-only use.
3. **The next session starts with a digest.** Your rules come first, followed by any handoff, how to search, decisions, gotchas, open work and recent sessions.
4. **Memory is tidied weekly.** One call per active repo files, merges and re-checks its topic pages.

Each job does one bounded thing and exits. [On-disk layout, limits and failure handling](docs/REFERENCE.md#how-it-works).

## What It Leaves Out

Most of Nellie's design is what it doesn't have. Each choice removes something you'd otherwise install, keep running, watch or trust.

| Nellie has no… | Instead |
|---|---|
| **Daemon, service or open port** | Each hook starts one short job that exits. Nothing to restart, and no old copy left running after an update. |
| **Database, vector embeddings or knowledge graph** | Both clients search your Markdown files. Nellie builds small local lookup files for reminders. |
| **MCP server** | Claude Code and Codex already know how to read files. |
| **Model call per prompt or tool call** | Each client summarises batches of turns under a shared daily cap. |
| **Installer, runtime or shell edits** | One `sh` script and the Python standard library already on your machine. Uninstalling leaves only `~/.nellie`. |
| **Account, telemetry or network code** | Model calls use your existing `claude` or `codex` CLI. Pull request states come from `gh` if installed. |

[How the hooks work](docs/REFERENCE.md#light-by-design).

## What It Doesn't Do

- **Come with a published benchmark score yet.** The numbers in these docs are measured on the author's own sessions.
- **Make Claude use its memory.** The digest tells Claude what to search and when; whether it does is up to Claude.
- **Learn rules by watching.** A rule comes from something you said as standing, a correction, or a line you typed. Type the ones you care about.
- **Follow a repo you move or rename.** The new path is a new project; the old memory stays on disk.
- **Keep everything forever.** Past the size cap, the oldest archives go first.
- **Sandbox commands.** A rule's `ask:` or `deny:` matches words, so it is a guard rail.
- **Run the same in Codex.** No before-edit hook and no ask/deny rules there.
- **Run on Windows** (coming), **or share memory across a team.**

## Privacy

- **Local.** Memory stays in `~/.nellie`, private to your user account. No account, no server, no telemetry.
- **What leaves.** The client and its provider can see startup context and any pickup excerpt you request, even with summaries off. Background summaries send redacted conversation and memory to your existing provider via `claude` or `codex`. The optional `gh` CLI sends repo names and PR numbers to GitHub.
- **What's kept out.** Secret-shaped strings and email addresses are redacted first. Redaction goes by shape, so for anything sensitive wrap it in `<private>…</private>` or list the folder in `exclude_paths`.

[What redaction can miss, and which login is used](docs/REFERENCE.md#privacy) • [Privacy policy](PRIVACY.md)

## Commands

Nellie runs itself. These are for checking on it:

```bash
alias nellie='python3 ~/.claude/plugins/marketplaces/nellie/nellie/nellie'

nellie doctor            # check local memory, archives, reminders and handoffs without changing them
nellie doctor --json     # the same checks as structured data
nellie status            # last success and error, any pause, what's pending, calls today
nellie profile           # review shared background and how much fits
nellie profile --undo    # undo the last profile save if the file is unchanged
nellie show              # the digest a new session in this folder would get
nellie why               # inspect this checkout’s current handoff and the redacted evidence
nellie why --dismiss     # hide this handoff in both clients, preserving the notes and archive
nellie retry             # after fixing a cause: resume paused calls now
nellie adopt             # bring in the sessions you've already had
nellie projects          # every project Nellie knows and where it is
```

In a terminal, Nellie groups facts under headings and wraps long lines to fit. Run `nellie show --plain` for the exact startup digest or `nellie status --json` for JSON. Pipes and files keep the original output. [See the terminal views](docs/REFERENCE.md#terminal-views).

Settings (model, daily cap, digest size, retention, excluded folders) are in [Configuration](docs/REFERENCE.md#configuration). Something not working? See [Troubleshooting](docs/REFERENCE.md#troubleshooting).

## Uninstall

```bash
claude plugin uninstall nellie@nellie
```

`~/.nellie/` stays behind. Delete it yourself if you want the memory gone.

## License

Nellie is released under the [MIT License](LICENSE). Tests and layout are in [Development](docs/REFERENCE.md#development).

---

<p align="center">
  Built for <a href="https://claude.com/claude-code">Claude Code</a> • POSIX sh and the Python standard library • no daemon
</p>
