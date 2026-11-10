---
name: nellie-rule
description: Write a standing rule into Nellie's memory so every later session follows it. Use only when the user invokes it.
argument-hint: "<the rule, in your own words>"
disable-model-invocation: true
---

# Write a rule into Nellie

The user wants a standing rule kept in Nellie's memory. Nellie adopts a line typed into a rules file: it gets an id
and a pin, no model call can change or drop it, and every session started after this one is shown it. You type that
line for them.

The rule is what the user wrote after the skill's name. If they wrote nothing, ask what the rule is.

1. **Pick the file.**
   - Every project: `~/.nellie/rules.md`.
   - This project only: `rules.md` in this project's memory folder, the one this session's opening context names as
     "Nellie's memory of this repo: <folder>/". With no such line, this folder has no project memory yet: say so and
     offer every project instead.
   - If the user didn't say which, ask once: this project, or every project?
2. **Read the file.** If a line under `## Rules` already says this, change that line rather than adding a second one.
   Keep its `[id]` tag.
3. **Word the rule.** One sentence, 20 words at most, an instruction to the agent, in the user's own words where they
   fit. Don't add anything they didn't say.
4. **Offer a command check only if the rule is about a shell command** (pushing, deleting, deploying). A rule may end
   in one pattern in backticks: `ask: git push` makes Claude Code ask before a matching command, `deny: rm -rf` makes
   it refuse. It matches those words in that order. It works in Claude Code only, not in Codex. Add one only if the
   user agrees.
5. **Type the line** as a `- ` bullet directly under `## Rules`, with no id and no date:

   ```
   - Never push without asking me first. `ask: git push`
   ```

   If the file doesn't exist, create it as:

   ```
   # Rules: how your agent must work

   ## Rules
   - <the rule>

   ## Candidates
   ```

   Change nothing else in the file. Never write under `## Candidates`.
6. **Tell the user** the exact line, which file it went in, and that it applies from the next session they start.
   Follow it yourself for the rest of this one.

If the write is refused, don't work around it: give the user the line and the file so they can type it.
