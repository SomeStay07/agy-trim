<p align="center">
  <img src="assets/hero-banner.jpg" alt="agy-trim: Lean Deterministic Lifecycle Hooks for Antigravity and Gemini CLI" width="100%" />
</p>

# agy-trim

Lean, zero-dependency lifecycle hooks and offline quota doctor for **Google Antigravity (`agy`)** and **Gemini CLI**.

[![Release](https://img.shields.io/github/v/release/SomeStay07/agy-trim?style=flat-square&color=38bdf8)](https://github.com/SomeStay07/agy-trim/releases)
[![CI](https://img.shields.io/github/actions/workflow/status/SomeStay07/agy-trim/ci.yml?style=flat-square&label=tests)](https://github.com/SomeStay07/agy-trim/actions)
[![License: MIT](https://img.shields.io/badge/license-MIT-475569?style=flat-square)](./LICENSE)
[![Python 3.9+ stdlib](https://img.shields.io/badge/runtime-Python%203.9%2B%20stdlib%20(0%20deps)-0f172a?style=flat-square)](#architecture)

English | [Русский](./docs/README.ru.md)

## Why

Markdown rules in `AGENTS.md` or `CLAUDE.md` work on turn 1, then fade once a session fills up. Heavy multi-persona harnesses try to compensate with thousands of tokens of system instructions, burning through 5-hour and weekly quotas faster.

`agy-trim` keeps only the high-ROI core in deterministic Python 3 stdlib hooks:

- **~171 tokens** of always-on rules (`0.9%` of Antigravity's 20k aggregate rules budget)
- **2 focused skills** (`trim-doctor`, `trim-handoff`)
- **0 external dependencies** (Python 3.9+ standard library only; no `npm`, no `pip`)
- **0 network requests** (100% offline, local state with advisory `fcntl.flock`)
- **Official Plugin and Extension APIs only** (no account switchers or client patches)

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

## Hooks (The Golden Core)

| Guard | Hook Event | Behavior |
| :--- | :--- | :--- |
| **Cache-aware context guard** | `PreInvocation`, `BeforeAgent` | Expanding tail-read of `transcript.jsonl` (and Gemini `chats/*.json`) extracts exact context tokens and cache hit % at turn start. Never breaks a hot prompt cache early; warns near 180k and 235k tokens. |
| **Evidence-gated stop** | `Stop`, `AfterAgent` | Blocks "Done" after non-doc code edits until a detected test, typecheck, or lint command exits `0`. Supports monorepo subdirs, ignores pre-existing dirty files and pure Q&A follow-up turns, prevents linters from clearing failed tests, and caps retries at 1. |
| **Test-integrity and masked-pipe guard** | `PreToolUse`, `PostToolUse` | Prompts (`force_ask`) if an edit introduces test skips/`.only()` or deletes/comments-out assertions while tests are failing; rejects masked exit codes (`pytest \|\| true`, `pytest \| tail`, `pytest; echo ok`) from passing verification. |
| **Loop and subagent breaker** | `PreToolUse`, `PostToolUse` | Fast-fails `exit status 41` / logged-out CLI errors (ignoring mocked 401s in tests), stops 3x repeating or 6x alternating shell failures, 3x edit failures (with deadlock-free `read_file` recovery), 4x identical reads, nested child->grandchild subagent recursion, and >3 subagent spawns per turn (`swarm` `n`/`tasks` included). |
| **Lockfile and large-read shield** | `PreToolUse` (`read_file`, `view_file`, `read_many_files`) | Blocks unbounded reads of lockfiles (`package-lock.json`, `pnpm-lock.yaml`, `Cargo.lock`), minified bundles, and >200 KB text files (exempting PDFs/images and bounded reads). |
| **Safety guardrails** | `PreToolUse`, `BeforeTool` | Quote-aware shell segment parser denies `rm -rf /`, force/refspec `git push`, `git reset --hard`, `git clean -fd`, and destructive SQL on DB clients (zero false positives on `git commit -m`, `grep`, heredocs, or `--dry-run`); asks on `git push`; confirms publishes, prod deploys, bare `env`/`printenv`, and `.env`/private-key reads (including symlinks). |

## Quota Doctor

Run via the `trim-doctor` skill or directly from the shell (`--redact` hashes paths, custom rule filenames, MCP names, and session IDs):

```bash
python3 core/doctor.py . --sessions --redact
```

Checks included:
- Missing `.antigravityignore` or exposed build/vendor dirs (`node_modules/`, `dist/`, `.venv/`, `target/`, `.dart_tool/`)
- Combined workspace + global (`~/.gemini/config/` + enabled plugins) rules share against Antigravity's 20k budget, plus duplicate rule filenames
- Skill frontmatter overhead and MCP configs across `.agents/mcp_config.json`, `~/.gemini/config/mcp_config.json`, `~/.gemini/antigravity/mcp_config.json`, and `~/.gemini/settings.json` (flags malformed JSON)
- Local transcripts in the warm (150k-240k) and bloated (>=240k auto-compaction) ranges with exact token counts, cache hit %, and compaction counts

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
```

```text
agy-trim/
├── plugin.json               # Antigravity plugin manifest
├── hooks.json                # Antigravity lifecycle hooks (`python3 -S`)
├── rules/AGENTS.md           # 5-line always-on rules (~171 tokens)
├── core/                     # Shared Python 3 stdlib engine
├── adapters/                 # Protocol adapters (agy.py, gemini.py)
├── skills/                   # 2 focused skills (trim-doctor, trim-handoff)
├── gemini-cli/               # Gemini CLI extension manifest, hooks, and TOML commands
└── tests/                    # Unit and hook protocol contract tests
```

## Skills and Commands

| Antigravity Skill | Gemini CLI Command | Purpose |
| :--- | :--- | :--- |
| [`trim-doctor`](./skills/trim-doctor/SKILL.md) | `/trim-doctor` | Offline audit of workspace+global rules, duplicates, MCP weight, `.antigravityignore`, and >240k transcripts |
| [`trim-handoff`](./skills/trim-handoff/SKILL.md) | `/trim-handoff` | Write fingerprinted `.agents/HANDOFF.md` (`workspace + branch + head`) or a portable cross-tool handoff prompt |

**Stack auto-detection** (zero config, overridable via `.agy-trim.json`):
- TypeScript / JavaScript (`package.json` + `pnpm`, `bun`, `yarn`, or `npm`, including monorepo root lockfile inheritance)
- Python (`pyproject.toml`, `pytest.ini`, `uv.lock`, or stdlib `tests/test_*.py`)
- Rust (`Cargo.toml`), Go (`go.mod`), Flutter / Dart (`pubspec.yaml`), `Makefile`

Docs-only edits (`.md`, `.txt`, `.yaml`, `.agents/`, `docs/`, `.github/`) skip the verification gate.

## Configuration

Optional. Global config lives at `~/.gemini/config/agy-trim.json`; repo-level overrides live at `.agy-trim.json` (untrusted workspace configs cannot disable core destructive/secret guardrails unless global config sets `"allowRepoDisableGuardrails": true`):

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

## Validation and Tests

```bash
python3 -m unittest discover -s tests -v
agy plugin validate --strict .
```

```text
Validating agy-trim (plugin.json)
  skills 2 · agents 0 · rules 1 · hooks 1 · mcpServers 0 · sidecars 0
✔ Validation passed
```

See [CONTRIBUTING.md](./CONTRIBUTING.md) and [CHANGELOG.md](./CHANGELOG.md). Licensed under [MIT](./LICENSE).
