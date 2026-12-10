---
name: trim-ship
description: >-
  Run a concise pre-commit diff, verification, and spec-invariant audit: inspect
  git status and diffstat, verify tests/linters passed on the current diff,
  cross-check test assertions against .agents/PLAN.md invariants to catch
  superficial tests, flag debug logs or secrets, and propose a commit message.
---

# trim-ship — Pre-Commit Diff & Spec-Invariant Audit

Give the user a crisp, auditable review of everything changed before committing.

## Steps

1. Run `git status -sb` and `git diff --stat`.
2. Inspect `git diff` (focusing on modified code and test files) for:
   - Leftover debug statements (`console.log`, `print(`, `dbg!`, `TODO: remove`)
   - Hardcoded secrets, tokens, or `.env` files staged/untracked
   - Unintended formatting churn or out-of-scope file edits
3. **Spec-Invariant Check**: if `.agents/PLAN.md` exists, read its acceptance criteria / verification plan and cross-check against the test assertions in `git diff`. Flag superficial or tautological tests (e.g., asserting only list length or exit code `0` without testing the real domain invariant).
4. Confirm the project's verification command (tests / typecheck / lint) passed on the **current** diff. If not yet run after the last edit, run it now.
5. Output a compact report:
   - **Files Changed** (grouped logically)
   - **Verification Evidence** (exact command + pass/fail status)
   - **Spec & Assertion Quality** (`Strong` or specific gaps/tautologies found)
   - **Audit Findings** (any risks, or `Clean`)
   - **Suggested Commit Message** (Conventional Commits format)
6. Never run `git push` or `git commit` unless the user explicitly asks.
