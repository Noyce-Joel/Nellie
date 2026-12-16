"""Nellie: per-repo memory for Claude Code and Codex. Stdlib only, Python 3.9 (/usr/bin/python3).

Two layers, one rule: the domain never imports the app.
  domain  disk, redact, transcripts, memory, edits, archive, evidence, digest, llm, rules, distill
          files in, files out: transcripts -> archive -> one model call -> memory and rules -> the digest
  app     config, schedule, projects, github, inject, capture, pacing, jobs, upkeep, allow, recall, handoff, continuation, interrupted, doctor, profile, terminal, cli
          hooks, the lock, ~/.nellie: which project, what is due, the background job, the commands

Modules import modules (`from nellie import disk`, then `disk.read(...)`), never names, so a patched attribute
reaches every caller.
"""
