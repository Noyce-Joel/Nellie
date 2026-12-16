# Nellie privacy policy

Nellie is a plugin that runs on your computer. Its author runs no server and collects nothing: no account, no
telemetry, no analytics, no crash reports.

## What Nellie stores

Redacted session archives and markdown memory, in `~/.nellie` on your machine, private to your user account (folders `0700`, files `0600`).
Archives are deleted oldest first once they pass 200 MB (`archive_mb`), or after a number of days you set
(`archive_days`). Lines you delete from memory are kept in `forgotten.md`, and lines Nellie drops in `trash.md`,
until you delete them or set `archive_days`. Uninstalling leaves `~/.nellie`; delete it to remove everything.

The optional profile lives in `~/.nellie/profile.md`. A guided save keeps one previous version in
`~/.nellie/.profile.undo` until the next guided save, a successful undo or manual removal. This local
backup can include handwritten text and has no automatic expiry. Deleting a line leaves earlier chats,
archives and any deletion record in `forgotten.md` intact.

For handoffs, session state includes the working tree and branch observed at registration, HEAD when available, paths, file timestamps and sizes, hashes, and references to the supporting notes and archive. A session entry can stay for seven days after its host transcript disappears. Set `"handoff": "off"` in `~/.nellie/options.json` to disable automatic handoffs and explicit pickup.

When adding a task, Nellie checks up to 256 KiB of recent project trash locally to avoid reopening work from an older summary or reusing a recently retired ID. It never includes the trash file in model input. `nellie doctor` checks local files and reports counts and guidance without printing your conversations or changing the store.

## What leaves your machine

- **Model calls.** Redacted conversation text and the memory being updated go to the model through the `claude` CLI
  (or `codex` for Codex sessions) on the login or provider it already uses. That provider's own terms and privacy
  policy apply. Set `model` to `none` to stop background model calls. GitHub checks still run.
- **Startup context.** The client you open receives the digest, which may include a handoff from either client, relevant paths, test commands and recognized test counts or exit codes. Its provider can see that context even with background model calls disabled.
- **Profile review.** Claude Code and Codex can receive saved profile lines in every enabled project.
  If you ask for help in chat, the current provider sees the draft, even if you decline to save it.
  When you choose this project's history, up to 4,000 characters of recent user excerpts and source
  references from this project's archives can enter that conversation, including messages from the other
  client. The profile command makes no model calls. You can edit the file locally without drafting in chat.
- **Explicit pickup.** Asking “Pick up where Codex left off” or a similar direct question can send up to 620 characters of redacted context to the receiving client and its provider, even in archive-only mode. This can include your last request, an agent reply, file names and test information from the other client. Only on a pickup request, Nellie may also read complete, as-yet-unarchived records from registered open sessions in the client's own session folders, up to 4 MiB in total. It checks the session and checkout, applies the usual redaction, and leaves the transcript and capture position unchanged.
- **GitHub.** If the `gh` CLI is installed, Nellie asks it about the pull requests your open-work notes name. That
  sends the repository name and pull request number to GitHub under your gh login.

Nothing is sent to the author of Nellie or to any other party.

## Redaction and limits

Keys, tokens, passwords and email addresses are redacted by their shape before anything is stored or sent. Shape
matching can miss a secret that doesn't look like one, and it doesn't remove names. Text inside
`<private>…</private>` is dropped from captured turns, reminders and model input. Handwritten files remain on disk.

Sessions started in `exclude_paths` are skipped. Excluding a project root also pauses its existing shared memory
across known clones and worktrees, including cached reminders, pending summaries, weekly reviews and GitHub
checks. Exclusions from either client's settings apply. This leaves existing files in place. It cannot recall
a request already sent to a provider, remove earlier facts from shared files or prevent access through other tools.
Removing the exclusion can resume pending work.

## Contact

Open an issue at https://github.com/Noyce-Joel/Nellie/issues.
