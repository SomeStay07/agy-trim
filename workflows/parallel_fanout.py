"""agy-trim Parallel Isolated Fan-Out Workflow (for Antigravity `run_workflow`).

Runs independent, non-overlapping subtasks concurrently inside ephemeral
`workspace="share"` copies, extracts clean `git diff` patches before exit,
and aggregates a conflict-checked merge summary.

Expected `args`:
  {
    "tasks": [
      {"name": "Task A", "scope": "src/a.py", "instructions": "..."},
      {"name": "Task B", "scope": "src/b.py", "instructions": "..."}
    ],
    "verify_cmd": "pytest",
    "worker_model": "flash"   # Optional: "flash_lite" | "flash" | "pro" | "inherit"
  }
"""

tasks = args.get("tasks") or []
verify_cmd = args.get("verify_cmd", "").strip()
worker_model = args.get("worker_model", "flash")

if not isinstance(tasks, list) or not tasks:
    raise ValueError("args['tasks'] must be a non-empty list of task objects.")

phase(f"Parallel Build ({len(tasks)} isolated workers)")


def _make_worker(task):
    name = task.get("name", "Worker")
    scope = task.get("scope", "(stay strictly within assigned files)")
    instructions = task.get("instructions", "")
    prompt = f"""You are working in an isolated ephemeral copy of the repository.
Task: {name}
Allowed write scope: {scope}

Instructions:
{instructions}

Requirements:
1. Modify ONLY files inside your allowed write scope.
2. Run verification: {verify_cmd or "(run relevant unit tests)"}.
3. Before finishing, run `git diff` and return the complete unified diff patch
   in `patch` (since this isolated workspace is deleted when you exit)."""

    return agent(
        prompt,
        schema={
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "touched_files": {"type": "array", "items": {"type": "string"}},
                "verify_passed": {"type": "boolean"},
                "patch": {"type": "string"},
                "notes": {"type": "string"},
            },
            "required": ["name", "touched_files", "verify_passed", "patch", "notes"],
        },
        role=f"Worker: {name}",
        workspace="share",
        model=worker_model,
    )


results = await parallel(tasks, _make_worker)

# Conflict detection across workers
phase("Conflict & Integration Check")
seen_files: dict[str, list[str]] = {}
for res in results:
    log(f"[{res['name']}] files={res['touched_files']} verify_passed={res['verify_passed']}")
    for f in res["touched_files"]:
        seen_files.setdefault(f, []).append(res["name"])

overlaps = {f: workers for f, workers in seen_files.items() if len(workers) > 1}
if overlaps:
    log(f"WARNING: overlapping edits detected: {overlaps}")
else:
    log("No file overlaps between parallel workers.")

print(
    {
        "workers": [
            {
                "name": r["name"],
                "touched_files": r["touched_files"],
                "verify_passed": r["verify_passed"],
                "patch_bytes": len(r["patch"]),
                "notes": r["notes"],
            }
            for r in results
        ],
        "overlaps": overlaps,
        "patches": {r["name"]: r["patch"] for r in results},
    }
)
