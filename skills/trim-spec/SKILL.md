---
name: trim-spec
description: >-
  Enforce a fast, plan-first workflow before writing code: clarify ambiguities,
  map exact files to touch, define the verification command, and write a tight
  .agents/PLAN.md without modifying source files. Use before multi-file features,
  refactors, or when the user asks to plan/spec a task.
---

# trim-spec — Fast Plan-First Spec

Prevent wasted quota and off-rails edits by aligning on a crisp written plan before touching code.

## Rules

- Do **not** edit any source code files while running `trim-spec`.
- Keep the spec under 80 lines.

## Steps

1. Inspect only the minimal files needed to understand the request (avoid reading unrelated directories).
2. If critical requirements are ambiguous (data shape, UX flow, breaking API choice), ask **2–4 short, concrete questions** first and wait for answers. Skip questions if the task is already unambiguous.
3. Write `.agents/PLAN.md` with:
   - **Goal & Non-Goals** (explicitly list what is out of scope)
   - **Files to Create / Modify** (exact paths)
   - **Phased Steps** (small, verifiable increments; mark independent phases that could run in fresh chats)
   - **Verification Plan** (exact test/typecheck/lint command(s) that define "done")
4. Present a concise summary and ask the user to confirm before implementing.
