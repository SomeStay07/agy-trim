---
name: trim-handoff
description: >-
  Write or update a compact, fingerprinted .agents/HANDOFF.md (< 600 tokens)
  for starting a fresh Antigravity/Gemini chat OR exporting a portable handoff
  prompt for Claude Code / Codex when quotas run dry. Use after a milestone,
  after a commit, when switching tools, or when warned about compaction.
---

# trim-handoff: Automated & Cross-Tool Baton Handoff

Compress durable session state into `.agents/HANDOFF.md` with a workspace+branch fingerprint so fresh sessions never misroute context, and optionally emit a portable cross-tool prompt.

## Steps

1. Run `pwd`, `git rev-parse --abbrev-ref HEAD`, `git rev-parse --short HEAD`, and `git status -sb` (if inside a git repo).
2. Write or overwrite `.agents/HANDOFF.md` using **at most 45 lines (~500 tokens)** starting with the exact fingerprint comment on line 1:
   ```markdown
   <!-- agy-trim: workspace="/abs/path/to/repo" branch=<branch> head=<sha> -->
   # Session Handoff
   - **Goal:** <1 sentence>
   - **Branch / HEAD:** `<branch>@<sha>`
   - **Last Verified:** `<command>` -> PASS/FAIL (or "not run")

   ## Completed
   - <bullet with exact file paths>

   ## Next Step (Start Here)
   1. <single concrete next action>
   2. <follow-up action if any>

   ## Key Decisions & Gotchas
   - <only non-obvious constraints the next session must not violate>
   ```
3. Do **not** paste code dumps or verbose logs. Keep only durable facts.
4. **Cross-tool portable mode**: if the user asks to hand off to Claude Code, Codex, or another AI (e.g., because one tool's quota ran out), also print a compact self-contained copy-paste prompt block containing the goal, workspace path, branch/HEAD, modified files, last verification result, and exact next step.
5. Confirm `.agents/HANDOFF.md` is ready; opening a new Antigravity or Gemini CLI chat loads it automatically via `SessionStart` and verifies the workspace/branch fingerprint.
