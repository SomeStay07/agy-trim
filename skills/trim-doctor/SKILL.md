---
name: trim-doctor
description: >-
  Run a 100% offline workspace & local session audit for Antigravity and Gemini
  CLI: baseline token breakdown across workspace+global Rules (% of 20k budget,
  duplicate rule detection), Skill metadata, MCP schema weight, missing
  .antigravityignore, and >240k-token local transcripts (with --redact).
---

# trim-doctor: Offline Quota & Context Bloat Audit

Inspect workspace + global rules and optional local session transcripts with **zero network requests**.

## Steps

1. Run the bundled stdlib audit script from the installed plugin directory (or local repo checkout):
   ```bash
   python3 ~/.gemini/config/plugins/agy-trim/core/doctor.py "$PWD" --sessions
   ```
   - Add `--redact` if the user wants to share the output publicly (hashes workspace paths, custom rule filenames, MCP names, and session IDs).
2. Present the **Baseline Context Breakdown** (workspace + global rules & % of the 20k aggregate rules budget, duplicate rule filenames, skill metadata, estimated MCP schema weight, Handoff) and any local transcripts in the warm (150k-240k) or bloated (>240k auto-compaction) zone.
3. If `.antigravityignore` is missing or omits detected build/vendor directories (`node_modules/`, `dist/`, `.venv/`, `target/`, `.dart_tool/`), offer to create or update `.antigravityignore`.
4. If duplicate global+workspace rule files or bloated rules are detected, point to the exact paths to consolidate.
