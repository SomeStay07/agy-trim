# agy-trim Operating Rules

1. **Micro-diffs only**: Edit only the lines required; never rewrite whole files when a surgical patch works.
2. **Concise reporting**: Skip filler and recaps of code you just wrote; state what changed and what verification passed.
3. **Verify before finishing**: Run a targeted test, typecheck, or lint check after code edits and report real output.
4. **Delegate cheaply**: Use `flash_lite` / `flash` for read-only codebase scouting; avoid spawning nested subagents from inside subagents.
5. **Ride hot caches**: Stay in-thread while editing related files; use `/compact` after clean commits or `trim-handoff` when switching tasks or near ~235k tokens.
