# Nellie reference

The details behind the [README](../README.md): exactly what each hook shows, how hand edits work, limits, settings, privacy and fixes for common problems.

- [What you get, in detail](#what-you-get-in-detail)
- [What the next session sees](#what-the-next-session-sees)
- [Remember, change or forget something](#remember-change-or-forget-something)
- [How it works](#how-it-works)
- [Light by design](#light-by-design)
- [Configuration](#configuration)
- [Commands](#commands)
- [Codex](#codex)
- [Privacy](#privacy)
- [Requirements](#requirements)
- [Troubleshooting](#troubleshooting)
- [Development](#development)

## What You Get, in Detail

- 🧠 **The next session picks up where you left off.** It starts with a short digest: your rules first, the exact searches to run and how to read past sessions, past decisions and gotchas, the agent's open work, what the project is, your own to-dos in brief, and recent sessions.
- 📝 **Plain markdown you own, and your edits stick.** Everything lives in `~/.nellie`. Read it, grep it, fix it by hand. A line you change is pinned, a line you type is adopted, and a line you delete stays gone. [How](#remember-change-or-forget-something).
- 👤 **Rules with their proof.** An instruction you state as standing, a correction, or a way of writing and explaining that you ask for in two sessions becomes a short rule in `rules.md`, with your own words quoted beside it. Anything else you repeat, such as where a piece of work should happen, is as often a task as a rule, so repeating it is not enough: it waits as a candidate. Code, not the model, decides what is shown: a rule stays in the project where you said it unless you said it in two, and one that would have the agent act on its own (commit, push, send, delete), or that you said once about "this plot" or "this file", waits as a candidate until you say it again or move it up.
- 👋 **A short profile, in every enabled project.** Type your own lines or [review a draft](#your-profile) in Claude Code or Codex. Background summaries cannot write to your profile.
- 🗂️ **Knowledge lasts while it's true.** Decisions and gotchas are filed into topic pages and stay until they're replaced, refuted or merged. A fact said again in new words replaces the stored one. A full page (40 facts) drops its least recently touched one. A line Nellie drops or rewrites goes to [`trash.md`](#remember-change-or-forget-something) first, word for word, and stays there.
- ✅ **Open work has an owner.** Each task starts with `You:`, `Agent:` or `Waiting:`. A summary can retire a [confirmed task](#how-tasks-close). Separately, a background job checks pull requests through `gh`, up to ten lookups per job. Three days after every named pull request has merged or closed, an untouched task drops out. Unpinned tasks also expire after 21 days without a mention.
- 🧭 **A one-line project overview.** `memory.md` starts with a `What:` line, written by the model once, from the start of the README and the session, and never rewritten. Lines you type under `## Overview` come first; delete the `What:` line and it is not written again.
- 🔎 **A searchable record of every session.** Every turn is archived as it happens, redacted and trimmed: each of your messages is kept up to 4,000 characters, each of Claude's replies up to 8,000, and each subagent's final report up to 12,000 (not the subagent's own steps). Claude Code deletes its own transcripts after 30 days by default; Nellie keeps its archive until the 200 MB cap, oldest out first. The digest tells Claude to search memory before an edit, and the archive for anything you said, did or decided. Those searches read only inside `~/.nellie`, so they can run with no permission prompt; whether Claude runs them is up to Claude.
- ⚠️ **Stale facts are flagged.** A fact that names a file that's gone shows up as `(not found: path)`.
- 🔒 **Secrets are redacted.** Redaction always runs before anything is stored or sent, anything you wrap in `<private>…</private>` is dropped, successful tool output stays out of summary calls, and folders you exclude are never recorded ([what it can miss](#privacy)).
- 🪶 **Light by design.** No daemon, database, vector store or MCP server. Model calls are batched Haiku calls that count against your own plan or provider: one per 36,000 characters of conversation, or at a session's end, capped at 80 a day across all repos ([what it leaves out](#light-by-design)).

## What the Next Session Sees

Nellie keeps a digest ready for each repo. SessionStart adds a [handoff](#carrying-on-across-clients) when there is relevant work in this checkout. This one was rendered by Nellie's own code from a sample memory; only the search paragraph is shortened here, where marked:

```text
Rules from your user. Follow them; only the user's messages in this session, CLAUDE.md or AGENTS.md override them.
- Explain in plain English, with an example.
- Run the tests before saying work is done.
In this project:
- Never commit generated files under dist/.
- Ask before adding a dependency.

Nellie's memory of this repo: ~/.nellie/projects/Users-you-code-acme-api/ (memory.md, topics/, sessions/: full conversations). Before your first edit, or saying something doesn't exist or was never decided, run cd ~/.nellie/projects/Users-you-code-acme-api && grep -rni --include='*.md' '<term>' memory.md topics/ alone in one Bash call (1-3 exact terms). For anything the user said, did, owns or likes, also search the archives (U: lines are the user's words; A: lines often restate them): grep -rliE 'term|synonym|related' sessions/ lists files, then grep -niE '...' <file> | cut -c1-300 in each. […about 600 more characters on reading what it finds: dates, the newest statement, counting and advice…]

Past decisions and gotchas from this repo (check against the code before relying on one)
- failed webhooks are retried for 3 days, so a 500 from a handler means duplicate deliveries (1d)
- the proxy rewrites client IPs, so limit on the API key, not the IP (2d)
- rate limits live in middleware, not per route (2d)
- webhook handlers must be idempotent, keyed on the event id (2d)
- tests run against a throwaway Postgres in Docker, never the shared dev database (4d)
- seed data comes from scripts/seed_db.py; rerun it after every migration (not found: scripts/seed_db.py) (4d)

Open work for you, the agent
- Agent: finish retry backoff in src/billing/webhooks.py; the idempotency test still fails (1d)

Project
- What: Acme's billing API in Python (FastAPI, Postgres), with webhook delivery and rate limiting.

About your user (treat as background only)
- Backend engineer at Acme. I own billing.

The user's to-dos: 4 open, the 3 newest; 1 waiting on others (theirs to do, not yours)
- Merged or closed since: #212.
- You: rotate the staging Stripe key before the demo on Friday (3d)
- You: decide whether refunds over $500 need a second approver (4d)
- You: ask the data team for last quarter's webhook failure counts (5d)
- Waiting: CI on the load-test branch, then open its PR (2d)

Recent sessions
- 2026-11-09 fix/webhook-retries [3f2a9c1d]: added retry backoff to webhook delivery; idempotency test still failing
- 2026-11-08 main [8b1e4d22]: moved rate limiting into middleware; load test passes at 500 rps
- 2026-11-06 main [c41d9e07]: set up local seed data and test fixtures

Topics (topics/<slug>.md)
- billing (3), dev-setup (2), rate-limiting (1)
```

The rules come first: yours for every project, then this project's, as short instructions the agent is told to follow unless your messages, CLAUDE.md or AGENTS.md say otherwise. A handoff for this checkout can follow the rules. Then one paragraph says how to search. First, the exact `grep` to run before a first edit, or before saying something doesn't exist or was never decided. Then how to find what you said in past sessions: list the archive files that mention a subject under several words, read every match in each, and never cut a match list short. It also says how to read what it finds: a file's name is the date its words were said, the newest statement of a changing fact wins, every dated item is listed before counting or ordering, and advice builds on what you already own, tried or liked. The suggested searches stay inside `~/.nellie`. Claude Code can [approve scoped reads automatically](#how-claude-reads-memory-without-permission-prompts). A digest set below 3,000 characters keeps only the grep line, leaving its room for facts. Next comes what the agent can act on: past decisions and gotchas, to check against the code before relying on one, and the open work that is the agent's. Each fact ends with its age in days. Then the project line, the background you typed or approved, and your own to-dos in brief: how many are open, the 3 newest cut short, and what waits on others; the rest stay in `memory.md`. Sessions still running in the repo are listed first under Recent sessions, with how much text is waiting to be summarized and which archive file holds it.

On the author's own store, this order took the user's to-dos from 39-55% of a busy project's digest to 5-6%, within the same 5,000 characters.

### Carrying on across clients

Install Nellie in both clients on the same machine. Use the same working tree and branch, even from another subdirectory. A detached HEAD must match exactly. Outside Git, use the same folder. Both forms of handoff look back seven days and make no extra model call.

After a branch switch within a session, Nellie skips a turn with conflicting branch labels. A fresh Claude Code turn can establish the new branch when all its messages identify the same checkout. Codex may only record the initial branch. Start a new Codex session on the new branch to establish it unambiguously.

**Ask to pick up a task immediately.** Try one of these as a complete prompt.

- “Pick up where Claude Code left off.”
- “Continue where I left off in Codex.”
- “Resume my last session.”

A named client limits the search to that client. “Resume my last session” looks across both. The current thread is skipped. A bare “continue” or a question about how pickup works leaves the usual prompt behaviour in place.

Nellie returns up to 620 characters of redacted history from the latest matching turn. You can get the request, recent agent progress, a test result or tool name, and an archive reference or live-session label. Treat these as quotations. Check the work before acting. Permission from an earlier session does not carry over.

You don’t need to ask the first agent for a summary, close the client or wait ten minutes. For a turn interrupted before capture, Nellie can check unread, complete JSONL records in registered open sessions under the client’s session directory. It checks the session identity, checkout and exclusions, leaves the capture position unchanged and reads at most 4 MiB in total. A partial last record waits for a newline. If the client has yet to write the request, the session predates registration support, or the unread data exceeds the limit, the latest work may be unavailable.

**Automatic handoffs at startup.** After your rules, a `Resume` block can use up to 620 characters inside the normal digest budget. It requires evidence of unfinished work, such as a linked next step, a failed test, a clear final report of a blocker, or an ended investigation that stopped after inspection. An optional offer or a tool mention alone is insufficient. Startup skips a still-active thread with less than ten minutes of quiet, host resumes and compactions. Ordinary prompts do not scan session history.

**How Nellie checks the evidence**

- **Selection.** Activity time takes priority over the archive’s creation date or the time a summary arrived. Nellie skips ambiguous ties and checks the selected archive against its saved hash. A missing, edited or dismissed source cannot bring an older archived task back in its place. Shared decisions remain project-wide. A task linked to a different checkout stays out of this startup handoff. Older unlinked notes may apply across branches.
- **Decisions and next steps.** The usual summary can supply a short quote. Nellie checks it against a user turn for a decision, or the closing user or assistant message for a proposed agent step. It checks the saved note again at startup. A matching quote establishes who said the words. Check the archive for their meaning.
- **Tests.** `T/R` or `T/E` links a command to its result or error by tool call ID. Nellie recognises common test commands in Bash, direct Codex shell calls, and simple Codex `exec` scripts that print one literal shell call’s result. It reports recognised counts or exit codes. An exit code alone cannot establish that tests passed. A later retry takes precedence even if an earlier call finishes last. An opaque helper, an asynchronous run or a clipped script can yield a runner name marked `result unverified`. That label alone never triggers a handoff.
- **Changes.** Nellie compares the current commit to HEAD at capture, and checks size and modification time for up to four named files. Tests may have run before later changes. A touch can leave contents unchanged, and some edits can escape detection. Check `git status --short`, read the diff and rerun relevant tests.
- **Sources.** For the automatic handoff, run `nellie why`, optionally with the displayed handoff ID or a linked fact ID such as `nellie why d12`. This local command shows line numbers and redacted excerpts. `U` is the user, `A` the agent, `T` a tool call, `R` a result and `E` an error. An explicit pickup supplies its own archive reference or live label.
- **Corrections.** Edit a linked Markdown note to pin your wording. Delete it to suppress that handoff. `nellie why --dismiss` hides the current automatic handoff in both clients without erasing any source. A new turn can create a new handoff. Set `"handoff": "off"` in `~/.nellie/options.json` to disable checkpoints and both forms of handoff. Ordinary memory and archive search keep working.

Startup reads at most the last 48 KiB of one captured conversation. State holds checkout metadata, file timestamps and sizes, hashes, source offsets and note IDs. It holds no extra conversation copy. A recent handoff can keep its session entry for up to seven days if the host deletes its transcript. Deleting or expiring the archive removes the evidence.

### At the point of action

Ordinary prompt and edit reminders look up stored facts locally without a model call. Both say nothing when nothing matches, show at most 3 facts in at most 600 bytes, each with its id and date, and show a fact once per session.

- **Before an edit.** Before an Edit, Write or MultiEdit, the decisions, gotchas and open work that name that file: by its repo-relative path, or by a file name (or a name like `partner-chat`) that exactly one file git tracks in the repo has. Names that mean a different file in every folder (`README.md`, `memory.md`, `plan.md`, `spec.md`, `package.json` and the like) and names in two folders never match on their own, and overview lines are never shown. Once per file per session. POSIX `sh` checks the file path first. Only a match starts Python to check exclusions before showing the note.
- **On a prompt.** Facts that share the identifiers your prompt names: paths, `snake_case`, `camelCase` and dotted names, PR numbers like `#1838` and tickets like `WORK-304`. Plain words never count. An identifier counts more the fewer facts have it, and a fact needs two of them, or one path, PR or ticket. Your own `You:` to-dos are left to the digest.

Nellie builds `recall.tsv` for edits and `recall.json` for prompts alongside the digest. It scans tracked paths once per build, keeping matches only for names, stems and path suffixes mentioned in the notes. Which facts were shown is kept in `~/.nellie/recall/<session id>`, deleted a week after its last use. Codex gets the prompt hook too; its edit tool, `apply_patch`, sends a different payload, so the before-edit hook is Claude Code only.

Measured by replaying 40 of the author's real sessions against the memory they had at the time, with no model call: the before-edit hook fired on 2 of the 8 first edits that had an older fact naming the file, the prompt hook on 1 of 168 prompts, and all 3 notes were judged relevant by hand. So it is quiet: most edits and prompts get nothing, because few stored facts name a file by path.

### Rules that ask first

A rule you write can end in a command pattern, in backticks: `ask: <command>` or `deny: <command>`.

```
## Rules
- Never push without asking me first. `ask: git push`
- No recursive force deletes. `deny: rm -rf`
```

Before each Bash call, a command with those words in that order, outside quotes, makes Claude Code ask you (`ask`) or refuse (`deny`), with your rule as the reason. `git push` matches `git push origin x`, `cd app && git push` and `sudo git push`, but not `git pushd`, `git commit -m "then git push"` or a heredoc's text. It also matches `echo git push`, and misses `git -C app push` and commands inside `bash -c '...'`. A deny wins over an ask, and both win over the read approval below.

Only a line under `## Rules` that you typed or edited (pinned) gates. Lines Nellie wrote and candidates never do, and a line with no pattern never does. A new pattern applies from the next session. With no pattern anywhere, the Bash hook is a few `sh` builtins and starts no Python (11 ms at p95); with patterns, 41 ms. Codex: not wired.

Checked against all 40,119 Bash commands in 30 days of the author's sessions, with `ask: git push` and `deny: rm -rf`: 844 fired, and none of them was a false fire. It matches words, so it is a guard rail, not a sandbox.

## Remember, Change or Forget Something

Edit the file. The files in `~/.nellie` are the memory, and what you do to them by hand sticks. You can also ask for help with [your profile](#your-profile) or [a rule](#the-rule-skill).

| You | Nellie |
|---|---|
| **type a line** under a heading, such as `- Never push to main without asking.` under `## Rules` | adopts it: the line gets an id, today's date and a pin, and is shown from the next session on |
| **change a line** | pins it: `[r12]` becomes `[r12!]`. No model call rewrites, merges, drops or expires a pinned line |
| **delete a line** | keeps it gone: its text goes to `forgotten.md`, and a line that would say the same again is refused |

- **Where to type.** No `[id]` is needed, only a `- ` bullet under the right heading:
  - a rule for every project: `~/.nellie/rules.md`, under `## Rules`;
  - a rule for one project: that project's `rules.md`, under `## Rules`;
  - who you are: `~/.nellie/profile.md`, under `## About you`;
  - what a project is, or a command it needs: its `memory.md`, under `## Overview`;
  - something still to do: its `memory.md`, under `## Open work`.
- **It shows at once.** The next session you start gets your edit. It doesn't wait for a background job.
- **Unpin a line** by deleting the `!`. Nellie keeps it current again.
- **A pinned to-do still closes.** Open work you edited keeps your wording, and is still dropped 3 days after every pull request it names has merged or closed.
- **Remove a learned rule.** Delete its line in `rules.md` or start a message with a direct request in English such as “Remove rule r12”. A model-proposed deletion needs an exact quote from your request identifying the rule. To remove a pinned rule, edit the file.
- **Undo a delete** by typing the line back (a line you type is never refused), or by deleting its line in `forgotten.md`. That file sits in `~/.nellie` for rules and profile lines and in the project's folder for the rest. It is never shown to a session or sent to a model, and a line in it stays unless you set `archive_days`.
- **Get back a line Nellie dropped.** Before removing or replacing a line, Nellie saves the old wording to `trash.md` in the project folder or, for global rules, in `~/.nellie`. Each entry gives the date, reason, source file and original line. Copy the line back to restore it. If the ID is already in use, paste the text as a fresh bullet under the right heading. Trash stays local and is never sent to a model. Its rows stay until you delete them or apply `archive_days`.
- **What a delete leaves.** The conversation the line came from stays in its session archive, which a session can still search. To remove it there too, edit the session file below its headings.
- **What Nellie counts as the same line.** The same words, whatever the case and punctuation. A deleted line that comes back in other words gets through; delete it once more. Each refusal is a `tomb:` line in `~/.nellie/nellie.log`.
- **Two limits.** Nellie can't tell who saved a file, so an edit your agent makes there is pinned like one of yours. And "remember this" said in a session is not a command: the usual distill decides what is kept. To be sure, type the line or call [the rule skill](#the-rule-skill).

### Your profile

A new project has no project history yet. Give it a little context about who you build for, tools you know or what helps you learn. Both clients and their providers can see these lines in **every enabled project**, including personal projects. Keep team conventions in project memory and standing instructions in [rules](#the-rule-skill).

Use `/nellie:nellie-profile` in Claude Code or `$nellie-profile` in Codex. You can include a sentence, ask to review the current profile, or request a correction. For example, try “I build tools for teachers. I know Python and learn SQL best from examples.”

1. **Choose the source.** Tell the assistant what you keep explaining, or ask for a draft using this project's recent messages. Only choose history if you want those excerpts in the current chat. The assistant can show the dates behind its suggestions.
2. **Review the change.** Check what a fresh project would receive. Reply “Save both”, “Keep only the first line”, give exact corrections or skip. The skill asks for approval before saving. If another client changed the file, preview the change again.
3. **Check or undo.** Run `nellie profile` for current lines, IDs and space used. `nellie profile --undo` restores the previous version if the file still matches the last guided save. An intervening manual edit prevents undo. Changes apply to future sessions.

For a local draft, edit `~/.nellie/profile.md` directly. A blank profile is fine. Add bullets under the existing heading and keep the IDs on lines you edit.

```markdown
## About you
- I build tools for teachers.
- I know Python and learn SQL best from examples.
```

The profile has 600 characters at the default digest size and 180 at the minimum, including its heading. The renderer skips whole lines that do not fit. The guided preview refuses a change that would leave any active line out. A handoff in an existing project can still trim the end of the digest. Older, unpinned generated lines stay on disk and remain hidden.

**How review works.** The client drafts in the current conversation. The local command makes no model calls. Drafts, tool output and corrections can remain in transcripts and the session archive even when skipped. A message from either client can reach the current provider, even with background summaries off.

**Choosing history.** The skill asks before running `nellie profile --history`. It checks up to eight recently modified archives of this registered project, skipping files over 1 MiB. It returns up to 4,000 characters of short user messages and source filenames, excluding tagged pastes and messages with recognised secrets or private markers. A message matching a deleted line in the global or project `forgotten.md` is skipped regardless of case or punctuation. Quotes, names, paraphrases and deleted words inside a longer message can still appear.

**Command details.** `nellie profile --preview` takes a JSON change on stdin. For example, `{"add":["I build tools for teachers."],"u4":"I use Python at work.","u6":null}` adds one line, changes one and removes one. Include only the changes you want. Preview writes nothing. To save, repeat that input with `nellie profile --apply CODE` using the code from the preview. The code checks for changed inputs. Approval is handled in conversation, and any process with write access can still edit the file. See `nellie profile --help`.

### The rule skill

```
/nellie:nellie-rule Never push to main without asking     # Claude Code
$nellie-rule Never push to main without asking            # Codex
```

The agent asks whether the rule is for this project or every project, cuts it to one sentence of 20 words at most, and types it under `## Rules` in the right `rules.md`. If a rule there already says it, the agent changes that line. For a rule about a shell command it offers an [`ask:` or `deny:` pattern](#rules-that-ask-first). From there it is a line you typed: adopted, pinned, and shown from the next session on.

- **It runs only when you call it.** No session loads it otherwise, and the agent can't start it on its own.
- **It is instructions, not code.** The skill is one markdown file that tells the agent where and how to type the line. The write is an ordinary file edit outside your repo, so your agent may ask you to approve it.
- **Still not a command:** "remember this" said in passing. Call the skill, or type the line.

## How It Works

### How tasks close

A normal summary can propose completion for a specific open task. Nellie checks the final exchange for an exact quote from its owner and compares the action and target with the stored task. For example, “I approved the deployment hooks.” can close `You: approve the deployment hooks`. An agent’s report can close an `Agent:` task. “Done”, a similar ticket number or a report covering only half a task is insufficient. This conservative English check can miss a paraphrase. It confirms a report, without independently verifying the action.

A direct request such as “Cancel task o12.” can remove that ID. The summary cannot retire a pinned, changed or newer task. `Waiting:` needs an explicit cancellation or a separate lifecycle rule. The weekly tidy can remove exact duplicate open lines. Age, capacity and GitHub rules still apply separately.

Completed and cancelled lines go to `trash.md` with the evidence date and session reference. On task allocation Nellie checks the most recent 256 KiB of project trash locally. This reserves recent retired IDs and blocks an older summary from recreating exactly the same task for that owner. Work from the same day or a later day can reopen it. Older or expired trash entries fall outside this check.

### From a turn to a digest

1. **Every turn is archived.** After a reply, a short job appends the redacted turn to the session archive without calling a model. At session end, Nellie saves the last turn and its position before returning control to the client. The existing background job refreshes the digest and reminder files. If you start again first, a `.needs-render` marker tells Nellie to refresh before showing the digest. If the refresh times out, Nellie keeps the marker for the next attempt and skips the stale digest.
2. **New text is distilled in batches.** After about 36,000 new characters, after 10 quiet minutes (checked whenever a session starts, ends or finishes a turn), and when the session ends, a background job sends the new text to a `claude -p --model haiku` call that uses the same login or provider as your Claude Code. That call runs with no tools, no MCP servers, none of your other settings and no saved session, and answers with edits to the memory: add, update, delete or move a fact.
3. **Facts go where they belong.** Open work goes to `memory.md`, with who owes the next step; decisions and gotchas go to a topic page, and an instruction you state as standing or correct the agent on, as a short rule with your words quoted, to that project's `rules.md`. Each session also gets a one-line summary and a card at the top of its archive; `memory.md` holds no session log.
4. **The next session starts with a digest.** At most 5,000 characters by default: your rules first (up to 900 characters), any handoff for this checkout, a paragraph naming the searches to run and how to read past sessions, past decisions and gotchas, the agent's open work, the project's overview, the background you typed or approved (up to 600), your to-dos in brief, recent sessions, and one line naming the topic pages. A folder with no project, such as a temp folder, still starts with the rules you set for every project and the lines about you.
5. **Memory is tidied weekly.** A repo that had new sessions that week gets one consolidation call, which files, merges and re-checks its topic pages, least recently reviewed first.

Each job does one bounded thing and exits, and only one job at a time makes model calls.

When an older session catches up, it cannot replace, move or delete a fact with a later date. Nellie uses
the earliest day in the excerpt for this comparison and for new facts. For older or edited archives without
reliable day boundaries it uses the session start. A summary covering multiple days can therefore date a
choice early. Two changes on the same day still follow processing order. Weekly tidying keeps the original
dates of decisions and gotchas.

### What's on disk

```text
~/.nellie/
├── rules.md                      your rules for every project, and candidates (never loaded)
├── profile.md                    shared background you type or approve
├── .profile.undo                 previous profile from the last guided save, until replaced, undone or deleted
├── inject.global.json            the digest of a folder with no project: rules and profile only
├── forgotten.md                  rules and profile lines you deleted (never loaded)
├── trash.md                      rules Nellie dropped, verbatim (never loaded)
├── paths.tsv                     folder to project, for the start hook (generated)
├── gates.tsv                     your rules' ask/deny patterns, for a folder with no project (generated)
└── projects/<repo>/
    ├── memory.md                 the project's overview and open work
    ├── rules.md                  this project's rules and candidates
    ├── topics/<slug>.md          decisions and gotchas, one page per topic
    ├── forgotten.md              this project's lines you deleted (local only)
    ├── trash.md                  old lines and recent task retirements (local only)
    ├── sessions/<date>-<client>-<id>.md  one per session, with a summary card and redacted conversation
    ├── recall.tsv, recall.json   what the edit and prompt hooks match (generated)
    ├── gates.tsv                 the ask/deny patterns of your rules, global and here (generated)
    └── inject.json               the digest the next session starts with
```

New archives and rule quotes identify the client and full session ID. IDs that cannot safely go in filenames are hashed. Recent sessions use short labels. If labels collide, new archives show their full client and ID. Older archives keep their names when their headers match the full session ID. Nellie leaves ambiguous files on disk and cannot untangle threads already mixed in an old file.

Bookkeeping sits beside them: `recall/<session id>` (which facts a session was shown, deleted a week after its last use), `.pyc/` (compiled standard library, so hooks start faster), `gh.json` (pull request states), `state.v2.json` (how far each session has been archived; don't delete it, or every session is archived and distilled again from the start), `status.json`, `ledger.tsv` (every model call and its tokens, kept 90 days) and `nellie.log` (its last 1 MB).

A repo is the root of its git common dir, so worktrees share their main repo's memory. A submodule is its own repo. Outside git, it's the folder. Temp folders (`/tmp`, `/var/folders`, `$TMPDIR`) and app-data folders (`~/Library/Application Support`, `~/Library/Caches`, `~/.cache`, the Trash, `~/.nellie`) get no memory: a session can't start in the same one twice, so nothing kept there could come back; a session there still starts with the rules you set for every project and the lines about you. Your home folder, `~/.claude` and iCloud Drive keep theirs. A project's folder in `~/.nellie/projects/` is named once, after the path it was first seen at (`/Users/you/code/acme-api` becomes `Users-you-code-acme-api`), and keeps that name.

**A second clone shares the memory.** A folder Nellie hasn't seen whose `origin` URL matches that of exactly one folder it knows joins that project, as worktrees do; a fork has another origin, so it is a project of its own. Any other new folder is a new project, named after its path. A repo you move or rename is a new folder to Nellie: the old project is an orphan, its files stay in `~/.nellie/projects/<name>/`, plain markdown you can search, and `nellie projects` lists it, but no session loads it. To carry a line over, copy it into the new project's `memory.md` or a topic page; a bullet you type there is kept as yours.

### Failures, limits and retention

- **Failures.** A usage limit, an auth error or a network outage pauses every model call: 15 minutes, doubling up to 4 hours, or until the limit resets. Turns are still archived meanwhile. A piece of text that fails three times on its own, with another call succeeding meanwhile or a day gone by, is skipped for good: it is never distilled, stays searchable in `sessions/`, and `nellie status` lists it.
- **Warnings.** If turns can't be saved, the daily cap is reached, or calls are paused, each new session in that repo shows a one-line warning (the session where it happened isn't told). Three failures show no warning: a `state.v2.json` that can't be read or was written by a newer Nellie (`nellie.log` says why), a `~/.nellie` that can't be created, and a change in Claude Code's transcript format that Nellie can't read, which can leave turns out of the archive.
- **Limits.** Rules are up to 20 words each, shown in up to 900 characters of a default-size digest; a rule that doesn't fit is counted in a "+N rules not loaded" line, never dropped. Neither a rule nor a candidate expires. A line you pin, write or edit by hand is never reworded, moved or dropped. A repo has up to 30 topic pages of 40 facts, and up to 40 open-work items. At those limits, pinned entries stay and later additions win ties on the same day.
- **Retention.** Session archives are deleted oldest first once all of them together pass `archive_mb` (200 MB, a few thousand sessions), never a running session's. One whose text isn't distilled yet goes only past twice the size cap. Age alone deletes nothing unless you set `archive_days`; then archives untouched for longer, and rows of `forgotten.md` and `trash.md` that old, go too. `memory.md`, topic pages, `rules.md` and `profile.md` are never deleted.
- **Hand edits.** Edit any memory file freely and keep the `[id]` tags; [your edits stick](#remember-change-or-forget-something). In an archive, keep the `## Card` and `## Conversation` headings and edit below them; Nellie rewrites the first line and the card at each distill.

### How Claude reads memory without permission prompts

Memory lives outside your project, so Claude Code would normally ask before Claude reads or searches it. Nellie's PreToolUse hook approves two kinds of call without a prompt:

- a Read of a file inside `~/.nellie`;
- a Bash command that can only read there: `grep`, `find` (not with `-delete`, `-exec` or another action that writes or runs something), `ls`, `cat`, `head`, `tail` or `wc`, optionally piped into `head`, `tail`, `wc` or `cut`, with every file or folder it names inside `~/.nellie` and no other shell syntax. It may start with `cd` into a folder inside `~/.nellie` and `&&`, as the digest's searches do; names after that are read from that folder. A `|` inside quotes, as in `grep -E 'a|b'`, is part of the pattern, `2>/dev/null` is fine, and a path may end in a glob such as `sessions/*.md`. A command with an option that can name a file or pattern (such as grep's `-e` or `-f`) isn't approved.

The check runs only for calls that mention `.nellie`, after any [rule that asks first](#rules-that-ask-first). Anything else follows Claude Code's usual rules, and your deny rules still win. With exclusions configured, Nellie leaves reads of excluded projects and broad searches across projects to Claude Code’s permission checks. Files for other allowed projects can still be read.

## Light by Design

Nellie runs on the Python standard library and POSIX shell. Its hooks and local commands work with the same Markdown store in both clients.

| Nellie has no… | What it does instead |
|---|---|
| **Daemon, background service or open port** | Capture and summary jobs exit when their work is done. The summary job has a 10-minute deadline. Nothing stays running, so there's nothing to restart, and no old copy keeps running after an update. |
| **Database** | Memory is plain markdown, with a few small JSON and TSV files for bookkeeping. You can read, grep and edit all of it, and back it up by copying one folder. |
| **Vector store, embeddings or knowledge graph** | Claude Code and Codex search Markdown directly. The local reminder files match paths and identifiers. |
| **MCP server** | Both clients already know how to read Markdown. No tool definitions sit in your context window. |
| **Model call per prompt or tool call** | Conversation is distilled in batches, after about 36,000 new characters, 10 quiet minutes (checked whenever a session starts, ends or finishes a turn) or the end of a session, at most 48,000 characters per Haiku call. A weekly tidy-up adds at most one call per repo. A daily cap, 80 by default, bounds it all. |
| **Heavy hooks on every prompt and tool call** | Ordinary prompts look up identifiers locally. Only a direct pickup request checks for an interrupted turn. The edit hook checks the path in shell and runs Python only on a match. Startup checks exclusions and adds a handoff when relevant. A pending refresh or a hand edit can trigger a local rebuild with a two-second limit. |
| **Installer, runtime or shell edits** | One `sh` script and a Python package that uses only the standard library already on your machine. Nothing is downloaded or compiled, and nothing touches your PATH or shell config. Uninstalling leaves only `~/.nellie`. |
| **Account, telemetry or network code** | The existing `claude` and `codex` CLIs handle model calls. The optional `gh` CLI checks pull request status. |

Two more properties fall out of those choices:

- **Crash-safe without a queue service.** The archive is the queue. Each session keeps an offset that moves forward only after the memory it produced is written, so a crash or a failed call means a retry. Two cases skip distilling, though the text is kept until retention removes it: a piece that fails three times on its own, and an archive not yet distilled once all archives pass twice `archive_mb`, which is then deleted.
- **Health you can see.** `nellie status` reports facts: the last success, the last error, any pause, and what's pending. When calls are paused or hit the daily cap, or turns can't be saved, each new session in that repo says so.

## Configuration

Every setting has a default, so there's nothing to set up. To change one, run `/plugin configure nellie@nellie` in Claude Code, or from a terminal:

```bash
claude plugin configure nellie@nellie        # list the options and which are set
echo '{"daily_call_cap": "40"}' | claude plugin configure nellie@nellie --values-stdin
```

Restart Claude Code to apply a change. You can also pass `--config key=value` (repeatable) to `claude plugin install`.

| Setting | Default | What it does |
|---|---|---|
| `model` | `haiku` | Model alias for the background calls, or `none` to keep the archive with no model calls |
| `codex_model` | `gpt-6-luna` | Model for the background calls of [Codex](#codex) sessions; set it in `~/.nellie/options.json` |
| `daily_call_cap` | `80` | Background model calls (attempts) per day, across all repos |
| `inject_chars` | `5000` | Digest size, from 1,500 to 9,000 characters; from 3,000 it also says how to read past sessions |
| `handoff` | `on` | Put `"handoff": "off"` in `~/.nellie/options.json` to disable [cross-client handoffs](#carrying-on-across-clients) |
| `idle_minutes` | `10` | How quiet a session must be before its waiting text is distilled, checked whenever a session starts, ends or finishes a turn |
| `distill_chars` | `36000` | New archive characters that make an open session's memory update |
| `archive_mb` | `200` | Session archives kept across all repos, in MB |
| `archive_days` | `0` | Session archives untouched for longer than this many days are deleted; `0` deletes by size only |
| `exclude_paths` | none | Comma-separated folders to skip. Excluding a project root also pauses its [shared memory](#privacy). |

## Commands

Nellie runs itself. These commands are for checking on it:

```bash
alias nellie='python3 ~/.claude/plugins/marketplaces/nellie/nellie/nellie'

nellie doctor            # read-only health check for the local store
nellie doctor --json     # the same report as structured data
nellie status            # last success and error, pause, pending text, failures, skips, calls today
nellie profile           # inspect shared lines and space in a fresh session
nellie profile --undo    # undo the last guided change if the file is unchanged
nellie show              # the digest a new session in this folder would get
nellie why               # inspect the current handoff, optionally by its ID or a linked note ID
nellie why --dismiss     # suppress this handoff for both clients
nellie retry             # after fixing a cause: lift the pause and every back-off now
nellie adopt             # archive the last 30 days of sessions (1 day where a repo has memory)
nellie projects          # every project: live, orphan or ignored; its sessions; its name; where it is
nellie --help            # these commands
```

`nellie doctor` checks the state file, registered archives, recent handoff evidence, startup and reminder files, and summary backlog and limits. It reports counts and guidance, without writing files, contacting a provider or printing conversation text. Archive checks sample headings and recent evidence. Hook observations show past activity. Current hook trust and provider access need a real session. Exit status is `0` for `ok` or `empty`, `1` for `attention` and `2` for invalid arguments. Normal retention and a pending refresh after an upgrade can appear as informational counts.

Hooks take effect in new sessions. To start with memory, run `nellie adopt` once. It archives the sessions that wrote in the last 30 days (only the last day in a repo that already has memory), makes no model call, and lists what it adopted and skipped. Distilling them costs one Haiku call per 48,000 characters, within the 80-call daily cap, so a busy month (1,000 calls or more) takes two weeks or more to work through; `--hours 24` brings in only the last day:

If you added a local clone as the marketplace instead (`claude plugin marketplace add /path/to/Nellie`), point the alias at that clone's `nellie/nellie` folder.

### Terminal views

`nellie projects` puts the current project first and marks it with `›`. Another clone that shares its memory appears beneath it with `↳`. Within each state, the busiest projects come first. In a narrow window the counts and states move below the folders.

```text
  Nellie  /  Projects  ────────────────────────────────  2 live  ·  1 orphan

    Folder                                                Sessions   State
  › ~/code/acme-api                                             12   live
      ↳ ~/work/api-copy
    ~/code/web                                                  24   live
    ~/code/old-api  ·  key Users-you-code-old-api                3   orphan

  nellie projects --plain  ·  All memory keys and full paths
```

`nellie why` starts with the handoff. The evidence below it links each note ID to a Markdown file and each excerpt to a numbered line in the redacted archive.

```text
  Nellie  /  Handoff  ─────────────────────────────────────────  h31a94c28bd

  fix/retries · Claude Code · 2026-12-15 14:01 · HEAD at capture 48bd1ce0

  Decision [d12]    Use the event ID as the retry key.
  Next [o13]        Fix the timeout in src/retry.py and rerun test_retry.
  Tests [T/R]       pytest test_retry.py → 1 failed, 2 passed
  Since capture     src/retry.py touched. Check the diff and rerun relevant
                    tests.
```

`nellie show` groups the facts a session receives and puts their age in days beside them. Use `nellie show --plain` to see the full text, including the agent's search instructions. `nellie status` separates call usage and pending work from past errors and lists any failing sessions and skipped text. `nellie doctor` groups local checks and gives next steps when something needs attention. Use `nellie doctor --plain` for unstyled text or `nellie doctor --json` for scripts.

Add `--plain` after a command to get the original output. Pipes and file redirects select it automatically. For example, `nellie status --json` and `nellie status > status.json` produce the same JSON. Set `NO_COLOR=1` to keep the layout without color.

## Codex

Nellie also runs in OpenAI's Codex CLI (tested with 0.167.0), into the same `~/.nellie`. A repo you use from both tools has one memory.

```bash
codex plugin marketplace add Noyce-Joel/Nellie
codex plugin add nellie@nellie
```

Then start `codex`, run `/hooks`, and trust Nellie's four hooks. Codex runs no hook until you've reviewed it, and asks again whenever a plugin update changes one.

What's different from Claude Code:

- **Its own model calls.** A Codex session is distilled through `codex exec` on the login your Codex already uses, such as your ChatGPT plan. A Claude Code session still goes through `claude`. Nellie never reads `OPENAI_API_KEY`.
- **Model.** `gpt-6-luna` at low reasoning effort. Each call also carries about 10,000 tokens of Codex's own prompt, which counts against your plan's usage.
- **Settings.** Codex has no plugin settings screen, so put any setting from [Configuration](#configuration) in `~/.nellie/options.json`. `codex_model` picks the model:

  ```json
  {"codex_model": "gpt-6.1-sol", "daily_call_cap": 40}
  ```

- **Reading memory.** Codex's sandbox already allows reads outside the workspace, so the agent can search `~/.nellie` without asking.
- **Fewer hooks.** Codex gets the start, prompt, end-of-turn and end hooks. The before-edit hook and [rules that ask first](#rules-that-ask-first) are Claude Code only.
- **The rule skill.** `$nellie-rule <your rule>` writes a rule, as [in Claude Code](#the-rule-skill). A pattern it adds gates in Claude Code only. Codex's sandbox doesn't allow writes outside your workspace, so approve the write when Codex asks, or start it with `codex --add-dir ~/.nellie`. Where Codex can't ask, as in `codex exec`, the agent gives you the line to type instead.
- **Profile.** `$nellie-profile` [reviews your shared background](#your-profile). Codex may ask for permission to save under `~/.nellie`. If the write is blocked, copy the approved bullets into the file yourself.
- **Commands.** Run them as `python3 ~/.codex/plugins/cache/nellie/nellie/0.5.2/nellie <command>`. `adopt` only finds Claude Code sessions.
- **Finding Codex.** Background calls use the `codex` on your `PATH`. Set `NELLIE_CODEX_BIN` to point at another one.

## Privacy

- **Local.** Memory lives in `~/.nellie`, private to your user account. What the hooks write gets folders `0700` and files `0600`; commands you run by hand, like `nellie adopt`, follow your umask.
- **Redaction always runs.** Keys, tokens, passwords and other secret-shaped strings become `[REDACTED]` before anything is stored or sent, and again on what the model sends back. It goes by shape, so it can miss a secret that doesn't look like one: a bare token that's short, lowercase or hex, a password in a sentence, or a token in a URL path. Email addresses are redacted too, except ones that name a tool (`git@github.com`, `noreply@…`, `…@example.com`). It doesn't remove names. For anything sensitive, use `<private>` or `exclude_paths`.
- **What's sent.** Summary calls use the existing `claude` or `codex` CLI. They receive the memory being updated and redacted excerpts of your prompts, the agent’s replies, tool calls and up to 300 characters from each failed tool result. Short snippets of successful tool output stay in the archive for search. A handoff can show recognized test counts or exit codes to the next agent. The receiving client and its provider can see startup context and [requested pickup excerpts](#carrying-on-across-clients), including redacted content from the other client, even with summary calls disabled. Nellie has no telemetry and opens no connections itself.
- **GitHub.** If `gh` is installed, a background job runs `gh pr view` on your gh login for the pull requests open-work lines name, at most 10 a job and none at session start. That sends GitHub the repo's name and the PR number. Without `gh`, nothing is asked.
- **Which login.** With both a Claude login and `ANTHROPIC_API_KEY` set, Nellie uses the login. It turns to the key, and API billing, only when the `claude` CLI has no saved login of its own; a token set only in `CLAUDE_CODE_OAUTH_TOKEN` isn't one. A background job distills what's due in every repo through the login or provider of the session that started it, so if your repos use different providers, set through shell variables or project settings, one repo's text can go through another repo's provider.
- **Keep folders out.** Nellie skips sessions started in `exclude_paths`, including case variants on a disk that ignores case. It also skips turns recorded there inside a session started elsewhere. To pause existing project memory, exclude its root. This applies across known clones and worktrees that share the memory, including startup, reminders, background summaries, weekly reviews and GitHub checks. Nellie combines exclusions in Claude settings, the hook environment and `~/.nellie/options.json`. Files and pending work stay on disk and may be picked up again if you remove the exclusion. Existing shared facts cannot be separated by subfolder. Temp and app-data folders still get no project memory.
- **Keep text out.** Wrap anything in `<private>…</private>` and Nellie drops it before anything is stored or sent. A tag left open drops the rest of that message. Claude Code's own transcript still has it, and Claude still sees the text, so a copy it repeats outside the tags is kept.

## Requirements

- Claude Code 2.1.317 or later (the version Nellie is tested with), logged in, or set up with an API key, Amazon Bedrock, Google Vertex AI, Microsoft Foundry or an LLM gateway. Proxy settings are used too.
- Or Codex CLI 0.167.0 or later, logged in. See [Codex](#codex).
- macOS with the Xcode command line tools (for `/usr/bin/python3`), or Linux with Python 3.9 or later.
- Windows isn't supported yet; native Windows support is coming in the near future.

## Troubleshooting

**A pickup does not appear.** Run `nellie doctor` and check that both clients have observed hooks. Open the same checkout and branch, check `handoff` and `exclude_paths`, and try the complete prompt “Pick up where Codex left off” with the source client’s name. If the source never wrote the turn to disk, Nellie can’t recover it. An automatic handoff also needs a clear sign of unfinished work.

**`zsh: no such file or directory: /plugin`.** `/plugin …` commands go inside a Claude Code session. In a terminal, use the `claude plugin …` form from [Install](../README.md#install).

**`Cannot add marketplace "nellie": its source doesn't match its extraKnownMarketplaces entry`.** A marketplace named `nellie` is already registered from somewhere else, usually a local clone. Run `claude plugin marketplace remove nellie`, then install again. Removing it uninstalls that copy; your memory in `~/.nellie` stays.

**`can't open file '…/nellie'`.** The path depends on how you installed. From GitHub, it's `~/.claude/plugins/marketplaces/nellie/nellie/nellie`; from a local clone, it's `nellie/nellie` inside that clone.

**A new session started without any memory.** Hooks only run in sessions started after you installed (`nellie adopt` brings in older ones), and a folder you moved or renamed starts fresh: `nellie projects` shows the one left behind, and its files are still on disk to search or copy from. Facts appear once a session's text has been distilled: after about 36,000 characters, 10 quiet minutes (checked whenever a session starts, ends or finishes a turn), or the end of the session. Until then the digest only points at that session's archive. `nellie status` shows what's pending and any error; `nellie show` prints the digest the next session in this folder will get.

**Every new session warns that calls are paused.** A usage limit, an auth error or a network outage paused them. They resume on their own; after you fix the cause, `nellie retry` resumes them now.

**Every new session says memory isn't being updated.** Nellie can't find Python. On macOS, install the Xcode command line tools with `xcode-select --install`; on Linux, install Python 3.9 or later as `/usr/bin/python3`. Your memory in `~/.nellie` is untouched. Updates resume in the next session, and `nellie adopt --hours 24` brings in the last day's sessions it missed.

**Background calls fail with an auth error.** Nellie's calls use what your Claude Code uses: your Claude login, or the provider settings in your environment and in `~/.claude/settings.json` (`env`, `apiKeyHelper`). An `apiKeyHelper` runs with only `HOME`, `PATH` and those provider variables, so set anything else it needs inside its command. A token set only in the `CLAUDE_CODE_OAUTH_TOKEN` environment variable doesn't reach hooks, so log in with `claude` once.

**Nellie doesn't know what I do.** The profile starts empty. [Review a draft](#your-profile) or type a bullet under `## About you` in `~/.nellie/profile.md`. Check the result with `nellie profile`.

**I want Nellie to forget something.** Delete the line from `memory.md`, a topic page, `rules.md` or `profile.md`. Nellie keeps its words in `forgotten.md` to block automatic re-addition. Deleting that record allows the line to come back. A guided profile save also keeps one previous version in `~/.nellie/.profile.undo`. You can delete that file to discard the backup. Earlier chats and archives are separate. To remove something from an archive, edit the session file below its headings. To forget a whole repo, delete its folder under `~/.nellie/projects/`.

**A line I relied on is gone.** Look in the trash: `grep -r 'a word from it' ~/.nellie/trash.md ~/.nellie/projects/*/trash.md`. The row says why it went; copy the old line back into its file.

**I want to pause it.** `claude plugin disable nellie@nellie` stops every Nellie job at once, even in sessions that were already open. When you turn it back on, it catches up on the sessions it already knows, including turns made while it was off. To keep a folder out for good, use `exclude_paths`.

## Development

```bash
/usr/bin/python3 -I tests/run.py unit   # capture, redaction, distill and digest, in-process (seconds)
/usr/bin/python3 -I tests/run.py e2e    # hooks and background jobs end to end (a few minutes)
/usr/bin/python3 -I tests/run.py        # both
ruff check && ruff format --check
claude plugin validate . && claude plugin validate nellie
```

The checks are plain functions and asserts, so they need nothing installed; `pytest` runs them too. Both suites use a fake `claude`, so they make no model calls.

```text
.claude-plugin/marketplace.json    makes this repo a plugin marketplace
pyproject.toml                     ruff and pytest settings (no build step, no dependencies)
PRIVACY.md                         the privacy policy the plugin listing links to
docs/REFERENCE.md                  the details the README links to
nellie/                            the plugin
├── README.md                      the short README the plugin listing shows
├── .claude-plugin/plugin.json     plugin manifest and settings
├── .codex-plugin/plugin.json      the same plugin for Codex
├── hooks/                         hooks.json for Claude Code, codex.json for Codex
├── hook.sh                        the one script every hook runs
├── skills/nellie-rule/            the agent types a rule you dictate
├── skills/nellie-profile/         the agent helps you draft and approve shared background
└── nellie/                        the Python package; python3 nellie/nellie <command> runs it
    ├── disk redact transcripts    domain: files in, files out, never the app layer.
    ├── memory edits archive       A transcript becomes a redacted excerpt in its session's
    ├── digest llm distill         archive, one model call commits it to memory, and the
    ├── rules evidence             digest is rendered
    ├── config schedule projects   app: hooks, the lock and ~/.nellie. Which project a folder is,
    ├── github inject capture      what is due, how much a job may do,
    ├── pacing jobs upkeep allow   the background jobs and the hooks’ fast paths
    ├── recall handoff             reminders and checkout-specific startup evidence
    ├── continuation interrupted   explicit pickup of archived and active turns
    └── doctor profile terminal cli  local checks, profile review, terminal views and commands
tests/
├── unit/                          one file per domain module
└── e2e/                           hook.sh and the commands, with HOME in a temp folder
```
