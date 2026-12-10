"""agy-trim Clean-Context 3-Phase Workflow (for Antigravity `run_workflow`).

Quota-smart 3-phase execution using clean isolated agent contexts:
  1. Discover (flash_lite) -> locate exact files & test command cheaply
  2. Implement (inherit)   -> surgical code edits + run tests
  3. Audit Diff (flash)    -> independent read-only diff & PLAN.md invariant check

Note: On individual Antigravity accounts, the backend may downgrade explicit
`model="pro"` subagent requests to Flash; cognitive isolation here comes from
fresh clean contexts and an independent read-only diff auditor.

Expected `args`:
  {
    "goal": "Short description of the task to implement",
    "verify_cmd": ""   # Optional explicit test/check command
  }
"""

goal = args.get("goal", "").strip()
verify_cmd = args.get("verify_cmd", "").strip()

if not goal:
    raise ValueError("args['goal'] is required.")

# Phase 1: Cheap discovery on flash_lite (preserves Pro/Neon quota)
phase("Discover (flash_lite)")
discovery = await agent(
    f"""You are a fast, read-only codebase scout.
Task goal: {goal}

Identify ONLY:
1. The exact file paths that need to be read or modified (keep list tight).
2. A brief 3-bullet summary of how the relevant code currently works.
3. The exact test/lint/typecheck command for this repository.

Do NOT edit any files.""",
    schema={
        "type": "object",
        "properties": {
            "files": {"type": "array", "items": {"type": "string"}},
            "summary": {"type": "string"},
            "verify_cmd": {"type": "string"},
        },
        "required": ["files", "summary", "verify_cmd"],
    },
    role="Codebase Scout",
    model="flash_lite",
)

effective_verify = verify_cmd or discovery["verify_cmd"]
log(f"Scouted {len(discovery['files'])} file(s); verify_cmd={effective_verify!r}")

# Phase 2: Focused implementation in a clean context (inherits parent model tier)
phase("Implement (clean context)")
impl = await agent(
    f"""Implement the task below using minimal, surgical diffs.

Goal:
{goal}

Scouted context:
{discovery["summary"]}

Relevant files:
{", ".join(discovery["files"])}

Required verification command:
{effective_verify or "(detect and run project tests/checks)"}

Rules:
- Edit only what is required.
- Run the verification command and ensure it passes before calling finish.""",
    schema={
        "type": "object",
        "properties": {
            "changed_files": {"type": "array", "items": {"type": "string"}},
            "verify_command_run": {"type": "string"},
            "verify_passed": {"type": "boolean"},
            "notes": {"type": "string"},
        },
        "required": ["changed_files", "verify_command_run", "verify_passed", "notes"],
    },
    role="Implementer",
    model="inherit",
)
log(f"Implemented changes in {len(impl['changed_files'])} file(s); verify_passed={impl['verify_passed']}")

# Phase 3: Independent diff review on flash
phase("Audit Diff (flash)")
audit = await agent(
    f"""You are an independent code reviewer. Do NOT edit files.

Goal:
{goal}

Implementer report:
- Changed files: {", ".join(impl["changed_files"])}
- Verification run: {impl["verify_command_run"]} (passed={impl["verify_passed"]})
- Notes: {impl["notes"]}

Run `git diff` to inspect the actual edits. If `.agents/PLAN.md` exists, read it too. Check for:
1. Missing requirements or edge cases
2. Accidental debug logs, secrets, or unrelated churn
3. Spec-invariant & assertion quality: verify that new/updated tests actually enforce the real domain invariants rather than superficial checks (e.g., count-only or tautological assertions)

Return a concise verdict.""",
    schema={
        "type": "object",
        "properties": {
            "approved": {"type": "boolean"},
            "issues": {"type": "array", "items": {"type": "string"}},
            "summary": {"type": "string"},
        },
        "required": ["approved", "issues", "summary"],
    },
    role="Diff Auditor",
    model="flash",
)

log(f"Audit approved={audit['approved']} ({len(audit['issues'])} issue(s))")
print(
    {
        "changed_files": impl["changed_files"],
        "verify_command": impl["verify_command_run"],
        "verify_passed": impl["verify_passed"],
        "audit_approved": audit["approved"],
        "audit_issues": audit["issues"],
        "summary": audit["summary"],
    }
)
