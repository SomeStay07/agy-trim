<p align="center">
  <img src="assets/hero-banner.jpg" alt="agy-trim: Deterministic Hooks and Sidecar HUD for Antigravity and Gemini CLI" width="100%" />
</p>

# agy-trim

Lifecycle hooks and a local read-only Sidecar HUD for **Google Antigravity (`agy`)** and **Gemini CLI**.

[![Release](https://img.shields.io/github/v/release/SomeStay07/agy-trim?style=flat-square&color=38bdf8)](https://github.com/SomeStay07/agy-trim/releases)
[![CI](https://img.shields.io/github/actions/workflow/status/SomeStay07/agy-trim/ci.yml?style=flat-square&label=tests)](https://github.com/SomeStay07/agy-trim/actions)
[![License: MIT](https://img.shields.io/badge/license-MIT-475569?style=flat-square)](./LICENSE)
[![Python 3.9+ stdlib](https://img.shields.io/badge/runtime-Python%203.9%2B%20stdlib%20(0%20deps)-0f172a?style=flat-square)](#architecture)

English | [Русский](./docs/README.ru.md)

## Why

Markdown rules in `AGENTS.md` or `CLAUDE.md` work on turn 1, then get ignored once a session fills up. Multi-persona harnesses try to compensate with thousands of tokens of system instructions, which burns through 5-hour/weekly quotas faster.

`agy-trim` moves loop protection, verification checks, and guardrails out of prompts and into deterministic Python 3 stdlib hooks:

- **~170 tokens** of always-on rules (`0.9%` of Antigravity's 20k aggregate rules budget)
- **0 external dependencies** (Python 3.9+ standard library only; no `npm`, no `pip`)
- **0 network requests** (100% local, read-only HUD on `127.0.0.1`)
- **Official Plugin, Sidecar, and Extension APIs only** (no account switchers or client patches)

## Install

### Google Antigravity (`agy`)

```bash
agy plugin install https://github.com/SomeStay07/agy-trim
```

### Gemini CLI (`gemini`)

```bash
git clone https://github.com/SomeStay07/agy-trim
gemini extensions link ./agy-trim/gemini-cli
```

Gemini CLI's extension bundle lives in [`gemini-cli/`](./gemini-cli/) so the repository root stays a clean Antigravity plugin (passes `agy plugin validate --strict .` with 0 warnings) while sharing 100% of [`core/`](./core/).

### Standalone Audit (No Install)

```bash
python3 core/doctor.py /path/to/repo --sessions --redact
```

## Live Terminal Demo

<p align="center">
  <img src="assets/demo.svg" alt="agy-trim terminal demo: strict validation, offline quota doctor, and recursive subagent guard" width="100%" />
</p>

## Sidecar HUD

`sidecars/trim-hud/` runs a local `127.0.0.1` Auxiliary Pane panel (Python stdlib `http.server`, read-only):

<p align="center">
  <img src="assets/hud-preview.jpg" alt="agy-trim Sidecar HUD preview" width="82%" />
</p>

- **Context size and exact cache telemetry (`transcript.jsonl`):** reads model-reported `input_tokens`, `cache_read_tokens`, `output_tokens`, and `model` directly from local transcripts (green <180k, yellow 180k-235k, red >=235k auto-compaction zone).
- **Prompt-cache hit rate and trend chart:** live last-step and warm-session cache hit %, compaction and cache-reset counters, 10-turn cache cycle, cache age (`HOT <5m`, `WARM <1h`, `COLD >1h`), and an inline SVG stacked bar chart of cached vs fresh tokens over the last 12 steps.
- **Hook activity:** live count of blocked loops/guardrails and current verification state (`PASS`, `MASKED PIPE`, `PENDING`, or `clean`).

## Hooks

| Guard | Hook Event | Behavior |
| :--- | :--- | :--- |
| **Recursive subagent guard** | `PreToolUse`, `PostToolUse` (`invoke_subagent`, `define_subagent`, `swarm`) | Blocks nested child->grandchild spawns in the same workspace (`/boost` deadlocks) and asks confirmation on `define_subagent(EnableSubagentTools=true)`. |
| **Subagent cap and dedup** | `PreToolUse` | Caps spawns at 3 per turn, blocks exact duplicate `(role + prompt)` calls (allowing parallel scouts on different scopes), and asks before unscoped whole-repo audits on expensive/auto tiers. |
| **Fast-fail and loop breaker** | `PreToolUse`, `PostToolUse` | Stops on the 1st retry of `exit status 41` / logged-out CLI errors (ignoring mocked `401`s inside unit tests), 3x identical failing commands without edits, 3x edit failures on a file, or 4x identical file reads without edits or shell runs. |
| **Cache-aware context guard** | `PreInvocation` | O(1) 64 KB tail-read of `transcript.jsonl` extracts exact `input_tokens + cache_read_tokens` and cache hit % at turn start (`invocationNum == 0`). Never breaks a hot prompt cache early; warns near 180k and 235k tokens. |
| **Test-integrity and masked-pipe guard** | `PreToolUse`, `PostToolUse` | Prompts (`force_ask`) if an edit introduces new `.skip()` / `@pytest.mark.skip` / `#[ignore]` / `t.Skip()` or deletes assertions while tests are failing; rejects masked exit codes (`pytest \|\| true`, `pytest \| tail`) from marking verification as passed. |
| **Unbounded large-read shield** | `PreToolUse` (`read_file`, `view_file`) | Blocks full unbounded reads (missing `StartLine`/`EndLine`) on lockfiles (`package-lock.json`, `pnpm-lock.yaml`, `Cargo.lock`), minified bundles, and files >200 KB so one accidental call never floods the window. |
| **Evidence-gated stop** | `Stop`, `AfterAgent` | Blocks "Done" after non-doc code edits until a detected test, typecheck, or lint command exits `0` (supports monorepo subdirs, ignores pre-existing dirty files, suggests targeted test files, capped at 1 retry). |
| **Safety guardrails** | `PreToolUse`, `BeforeTool` | Quote-aware shell segment parser denies `rm -rf /`, `git push --force`, `git reset --hard`, and `DROP TABLE` in SQL clients (zero false positives on `git commit -m` or `grep`); asks (`ask`) on `git push`; forces confirmation (`force_ask`) on publishes, prod deploys, bare `env`/`printenv`, and `.env`/private-key reads. |

### Example Hook Output (Local Test)

```bash
$ echo '{"conversationId":"demo","cwd":".","toolCall":{"id":"1","name":"define_subagent","args":{"Name":"nested","EnableSubagentTools":true}}}' \
  | python3 adapters/agy.py pre_tool_use
{"decision": "force_ask", "reason": "[agy-trim subagent guard] Defining a subagent with `EnableSubagentTools=true` can trigger recursive subagent deadlocks (child spawning grandchild). Confirm explicitly if needed."}
```

## Quota Doctor

Run via the `trim-doctor` skill or directly from the shell (`--redact` hashes paths, MCP names, and session IDs):

```bash
python3 core/doctor.py . --sessions --redact
```

Output on this repository:

```text
# agy-trim Doctor Report (v0.4)
- Workspace: `<workspace:fbce38bb>`
- Mode: 100% offline (zero network requests)
- Detected stacks: None auto-detected

## Baseline Context Breakdown (Per-Turn Estimate)
- Always-on rules (workspace + global): ~171 tokens (0.9% of 20k budget, 1 file(s))
- Skill metadata: ~467 tokens (5 skill(s))
- MCP tool schemas (est.): ~1,200 tokens (1 server(s))
- Active HANDOFF.md: ~0 tokens
- **Estimated total baseline:** ~1,838 tokens

## Local Session Transcripts
- Scanned: 99 | Warm (150k-240k): 4 | Bloated (>240k auto-compact zone): 9
  - `<session:f281addf>` (antigravity-cli): 520,822 tokens, cache 97.3%, 1 compact(s) [BLOATED]
```

Measured hook latency (`python3 -S`, per-event lazy imports, 25 runs each on macOS):
- `pre_tool_use (read)`: **26.3 ms** p50
- `pre_invocation (exact transcript tail)`: **26.5 ms** p50
- `pre_tool_use (shell)` / `post_tool_use` / `stop`: **29-30 ms** p50

Checks included:
- Missing `.antigravityignore` or exposed build/vendor dirs (`node_modules/`, `dist/`, `.venv/`, `target/`, `.dart_tool/`)
- Combined workspace + global (`~/.gemini/config/`) rules token share against Antigravity's 20k budget, plus duplicate rule filenames
- Skill frontmatter overhead and MCP server count / estimated schema weight
- Local transcripts in the warm (150k-240k) and bloated (>=240k auto-compaction) ranges

## Architecture

```mermaid
flowchart LR
    subgraph Loop["Agent Lifecycle"]
        SS["SessionStart"] --> PI["PreInvocation"]
        PI --> PT["PreToolUse"]
        PT --> PoT["PostToolUse"]
        PoT --> ST["Stop"]
    end

    subgraph Core["core/ (Python 3 stdlib, 0 deps, 0 network)"]
        H["handoff.py"]
        G["guardrails.py"]
        CB["circuit_breaker.py"]
        V["verification.py"]
    end

    SS --> H
    PI --> H
    PT --> G
    PT --> CB
    PoT --> CB
    PoT --> V
    ST --> V

    Core --> AGY["adapters/agy.py (Antigravity)"]
    Core --> GEM["adapters/gemini.py (Gemini CLI)"]
    Core -. "metrics JSON" .-> HUD["sidecars/trim-hud (127.0.0.1)"]
```

```text
agy-trim/
├── plugin.json               # Antigravity plugin manifest
├── hooks.json                # Antigravity lifecycle hooks
├── sidecars/trim-hud/        # Local read-only Auxiliary Pane HUD
├── rules/AGENTS.md           # 5-line always-on rules (~170 tokens)
├── core/                     # Shared Python 3 stdlib engine
├── adapters/                 # Protocol adapters (agy.py, gemini.py)
├── skills/                   # 4 on-demand skills
├── workflows/                # 2 optional Antigravity run_workflow scripts
├── gemini-cli/               # Gemini CLI extension manifest, hooks, and TOML commands
└── tests/                    # Unit and hook protocol contract tests
```

## Skills, Commands, and Workflows

| Antigravity Skill | Gemini CLI Command | Purpose |
| :--- | :--- | :--- |
| [`trim-doctor`](./skills/trim-doctor/SKILL.md) | `/trim-doctor` | Offline audit of workspace+global rules, duplicates, MCP weight, `.antigravityignore`, and >240k transcripts |
| [`trim-handoff`](./skills/trim-handoff/SKILL.md) | `/trim-handoff` | Write fingerprinted `.agents/HANDOFF.md` (`workspace + branch + head`) or a portable cross-tool handoff prompt |
| [`trim-spec`](./skills/trim-spec/SKILL.md) | `/trim-spec` | Read-only plan-first `.agents/PLAN.md` before large multi-file edits |
| [`trim-ship`](./skills/trim-ship/SKILL.md) | `/trim-ship` | Pre-commit `git diff`, verification check, and `PLAN.md` spec-invariant assertion review |

**Stack auto-detection** (zero config, overridable via `.agy-trim.json`):
- TypeScript / JavaScript (`package.json` + `pnpm`, `bun`, `yarn`, or `npm`)
- Python (`pyproject.toml`, `pytest.ini`, `uv.lock`)
- Rust (`Cargo.toml`)
- Go (`go.mod`)
- Flutter / Dart (`pubspec.yaml`)
- Fallback: `Makefile` (`test`, `check`, `lint`)

Docs-only edits (`.md`, `.txt`, `.agents/`, `docs/`) skip the verification gate.

**Optional `run_workflow` scripts:**
- [`workflows/plan_build_verify.py`](./workflows/plan_build_verify.py): 3-phase clean-context pipeline (`Discover` on `flash_lite`, `Implement` in a fresh context, read-only `Audit Diff` on `flash`).
- [`workflows/parallel_fanout.py`](./workflows/parallel_fanout.py): concurrent isolated `workspace="share"` workers returning unified diffs with file-overlap detection.

## Configuration

Optional. Copy [`.agy-trim.example.json`](./.agy-trim.example.json) to `.agy-trim.json` in your repository root:

```json
{
  "subagentGuard": {
    "maxSpawnsPerTurn": 3,
    "blockRecursiveSubagents": true,
    "blockEnableSubagentTools": true
  },
  "handoff": {
    "contextWarnTokens": 180000,
    "contextCriticalTokens": 235000
  },
  "verification": {
    "maxStopRetries": 1,
    "verifyCommands": ["pnpm run typecheck", "pnpm test"]
  }
}
```

## FAQ

**Does this break hot Prompt Caches by pushing me into new chats?**
No. Step-count warnings were removed in v0.3. `PreInvocation` checks actual `transcriptPath` size at turn start (`invocationNum == 0`) and advises riding hot caches while editing related files, using `/compact` after clean commits, and running `trim-handoff` only when switching tasks or nearing ~235k tokens.

**Does `plan_build_verify.py` guarantee a Pro model inside subagents?**
No. On individual Antigravity accounts, the backend may downgrade explicit `model="pro"` subagent calls to Flash. The workflow inherits your active model for implementation and gets its value from fresh isolated contexts plus an independent read-only diff auditor.

**Can the `Stop` hook trap an agent in an infinite loop on a broken legacy repo?**
No. `maxStopRetries` defaults to `1`, docs-only edits are ignored, and repos with no detected verification command pass straight through.

**Is this safe with Google Antigravity ToS?**
Yes. It uses only the documented `plugin.json`, `hooks.json`, `sidecar.json`, and `gemini-extension.json` interfaces. Zero network calls, zero account switching, zero binary patching.

## Validation and Tests

```bash
python3 -m unittest discover -s tests -v
agy plugin validate --strict .
```

```text
Validating agy-trim (plugin.json)
  skills 4 · agents 0 · rules 1 · hooks 1 · mcpServers 0 · sidecars 1
✔ Validation passed
```

See [CONTRIBUTING.md](./CONTRIBUTING.md) and [CHANGELOG.md](./CHANGELOG.md). Licensed under [MIT](./LICENSE).
