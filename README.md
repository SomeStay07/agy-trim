<div align="center">

<img src="assets/hero-banner.jpg" alt="agy-trim — Deterministic Hooks & Sidecar HUD for Antigravity & Gemini CLI" width="100%" />

<br />

# agy-trim

**Trim the bloat. Keep the orbit.**
*Deterministic lifecycle hooks & read-only Sidecar HUD for **Google Antigravity (`agy`)** and **Gemini CLI**.*

[![Release](https://img.shields.io/github/v/release/SomeStay07/agy-trim?style=flat-square&color=38bdf8)](https://github.com/SomeStay07/agy-trim/releases)
[![CI](https://img.shields.io/github/actions/workflow/status/SomeStay07/agy-trim/ci.yml?style=flat-square&label=tests)](https://github.com/SomeStay07/agy-trim/actions)
[![License: MIT](https://img.shields.io/badge/license-MIT-22c55e?style=flat-square)](./LICENSE)
[![Python Stdlib](https://img.shields.io/badge/deps-0%20(Python%203%20stdlib)-0ea5e9?style=flat-square)](#-architecture)
[![100% Offline](https://img.shields.io/badge/network-0%20requests%20(100%25%20local)-64748b?style=flat-square)](#-trust--tos-guarantees)
[![Stars](https://img.shields.io/github/stars/SomeStay07/agy-trim?style=flat-square)](https://github.com/SomeStay07/agy-trim/stargazers)

**English** · [Русский](./docs/README.ru.md)

[Quick Start](#-quick-start) · [Sidecar HUD](#-live-sidecar-hud) · [What It Stops](#-what-agy-trim-catches) · [Quota Doctor](#-offline-quota-doctor) · [Architecture](#-architecture) · [FAQ](#-faq)

</div>

---

## Why `agy-trim`?

If you use **Google Antigravity (`agy`)** or **Gemini CLI** daily, you've probably hit the same walls:

1. **Markdown rules collapse under context pressure** — you write *"run tests before finishing"* and *"don't spawn nested subagents"* in `AGENTS.md`, and mid-session the agent ignores them anyway.
2. **Heavy `oh-my-*` harnesses make quota burn worse** — dumping 10+ personas and 40+ skills into every turn accelerates the exact 5h/weekly cap and ~240k auto-compaction cliff they promise to solve.
3. **Silent loops & `/boost` deadlocks drain hours of quota** — repeating failed shell commands, re-reading unchanged files, retrying `exit status 41` (logged out), or child subagents spawning grandchildren.

**`agy-trim`** is the lightweight, **zero-bloat alternative**:
- **~170 tokens** of always-on rules (`0.9%` of Antigravity's 20k aggregate rules budget)
- **0 external dependencies** — pure Python 3 stdlib (no `npm`, no `pip`, no daemons)
- **0 network requests** — 100% local & read-only telemetry
- **100% official Plugin, Sidecar & Extension APIs** — zero ToS risk, no account switchers or binary patches

---

## ⚡ Quick Start

### Google Antigravity (`agy`) — 1 Command
```bash
agy plugin install https://github.com/SomeStay07/agy-trim
```

### Gemini CLI (`gemini`)
```bash
git clone https://github.com/SomeStay07/agy-trim
gemini extensions link ./agy-trim/gemini-cli
```

> Keeping Gemini CLI's extension bundle under [`gemini-cli/`](./gemini-cli/) lets the repository root pass `agy plugin validate --strict .` with **0 errors and 0 warnings** while sharing 100% of [`core/`](./core/).

### Verify Locally (No Install Required)
```bash
# Audit any repository for hidden quota leaks (100% offline, anonymized output)
python3 core/doctor.py /path/to/your/repo --sessions --redact
```

---

## 🛰️ Live Sidecar HUD

`agy-trim` ships a zero-dependency Python stdlib **Auxiliary Pane Sidecar** ([`sidecars/trim-hud/`](./sidecars/trim-hud/)) bound strictly to `127.0.0.1`:

<p align="center">
  <img src="assets/hud-preview.jpg" alt="agy-trim Auxiliary Pane Sidecar HUD preview" width="88%" />
</p>

- **Context Traffic Light:** Reads actual `transcriptPath` byte size via O(1) `stat()` — **Green** (<180k) · **Yellow** (180k–235k: *ride hot cache; `/compact` after commit*) · **Red** (≥235k: *near ~240k–300k auto-compaction cliff*).
- **10-Turn Cache Cycle & Freshness Timer:** Tracks your turn position within Antigravity's ~10-turn cache window plus elapsed cache TTL (`HOT <5m` / `WARM <1h` / `COLD >1h`).
- **Active Protection Counter:** Live count of loops, recursive subagents, and guardrails actually caught in the current session, plus current verification status (`PASS` / `PENDING`).

---

## 🛡️ What `agy-trim` Catches

| Failure Mode | Enforcement Layer | Deterministic Behavior |
| :--- | :--- | :--- |
| **Recursive `/boost` subagent deadlocks** | `PreToolUse` / `PostToolUse` (`invoke_subagent`, `define_subagent`, `swarm`) | Blocks child conversations from spawning grandchildren in the same workspace; prompts on `define_subagent(EnableSubagentTools=true)`. |
| **Runaway fan-out & duplicate subagents** | `PreToolUse` | Caps spawns at **3/turn** (resets each user turn), blocks exact duplicate `(role + prompt)` spawns while allowing parallel scouts on distinct modules, and prompts before unscoped whole-repo audits on expensive/auto model tiers. |
| **Auth `exit 41` & blind retry loops** | `PreToolUse` / `PostToolUse` | **Fast-fails on 1st retry** of non-recoverable CLI auth errors (`exit status 41` / logged out) without false-tripping mocked `401`s inside unit tests; trips after 3× identical failing commands, 3× edit errors, or 4× redundant file reads. |
| **Breaking hot Prompt Cache too early** | `PreInvocation` | Never nags by blind step count. Reads actual `transcriptPath` size at turn start (`invocationNum == 0`) and advises riding hot caches while in the same files, `/compact` after clean commits, or `trim-handoff` before ~240k auto-compaction. |
| **False "Done!" with broken code** | `Stop` / `AfterAgent` | Blocks completion after non-doc code edits until a detected test/typecheck/lint runner passes. Strictly capped at **1 retry** by default; zero `git` subprocess overhead during `PostToolUse`. |
| **Destructive commands & secret leaks** | `PreToolUse` / `BeforeTool` | Hard-denies `rm -rf /`, `git push --force`, `git reset --hard`, `DROP TABLE`; prompts (`ask`) on `git push`; forces explicit confirmation (`force_ask`) on package publishes, prod deploys, bare `env`/`printenv` dumps, and `.env`/private-key reads. |

---

## 🏗️ Architecture

<p align="center">
  <img src="assets/architecture-visual.jpg" alt="agy-trim dual-runtime hook & sidecar architecture" width="95%" />
</p>

```text
agy-trim/
├── plugin.json               # Antigravity native plugin manifest (passes --strict)
├── hooks.json                # Antigravity lifecycle hooks
├── sidecars/trim-hud/        # Zero-dep Python stdlib Auxiliary Pane HUD (127.0.0.1)
├── rules/AGENTS.md           # 5 lines (~170 tokens) always-on rules
├── core/                     # Shared zero-dependency Python 3 stdlib engine (0 network)
│   ├── circuit_breaker.py    # Fast-fail exit 41, retry loops, recursive subagent guard
│   ├── guardrails.py         # Destructive cmds, secret reads, bare env, broad audit guard
│   ├── verification.py       # Lazy Evidence-Gated Stop hook (maxStopRetries=1)
│   ├── handoff.py            # Transcript token monitor, git drift, stall watchdog
│   ├── detect.py             # Auto-detector for TS/JS, Python, Rust, Go, Flutter/Dart, Make
│   └── doctor.py             # Offline baseline & local session transcript auditor
├── adapters/                 # Thin protocol adapters (agy.py & gemini.py)
├── skills/                   # 4 progressive-disclosure skills
├── workflows/                # 2 optional Antigravity run_workflow scripts
├── gemini-cli/               # Dual-runtime Gemini CLI extension bundle
└── tests/                    # 22 unit + protocol contract tests
```

---

## 🩺 Offline Quota Doctor

Run `trim-doctor` in chat or directly from your terminal (`--redact` anonymizes paths, MCP names, and session IDs for safe sharing):

```bash
python3 core/doctor.py . --sessions --redact
```

Actual output on this repository:
```text
# agy-trim Doctor Report (v0.3)
- Workspace: `<workspace:6ba92dda>`
- Mode: 100% offline (zero network requests)
- Detected stacks: None auto-detected

## Baseline Context Breakdown (Per-Turn Estimate)
- Always-on rules (workspace + global): ~171 tokens (0.9% of 20k budget, 1 file(s))
- Skill metadata: ~121 tokens (1 skill(s))
- MCP tool schemas (est.): ~0 tokens (0 server(s))
- Active HANDOFF.md: ~0 tokens
- **Estimated total baseline:** ~292 tokens
```

What `doctor.py` checks:
- Missing or incomplete `.antigravityignore` (catches exposed `node_modules/`, `dist/`, `.venv/`, `target/`, `.dart_tool/`)
- Combined **workspace + global (`~/.gemini/config/`)** rules token share against Antigravity's 20,000-token rules budget
- **Duplicate rule filenames** across global and workspace folders
- Skill metadata overhead & MCP server config count / estimated runtime schema weight
- Local session transcripts in the **warm (150k–240k)** and **bloated (≥240k auto-compaction)** zones

---

## 🧰 Included Skills, Commands & Workflows

| Antigravity Skill | Gemini CLI Command | Purpose |
| :--- | :--- | :--- |
| [`trim-doctor`](./skills/trim-doctor/SKILL.md) | `/trim-doctor` | Offline audit of rules, duplicate globals, MCP weight, `.antigravityignore`, and >240k transcripts |
| [`trim-handoff`](./skills/trim-handoff/SKILL.md) | `/trim-handoff` | Write fingerprinted `.agents/HANDOFF.md` (`workspace + branch + head`) or portable cross-tool prompt (Claude Code / Codex) |
| [`trim-spec`](./skills/trim-spec/SKILL.md) | `/trim-spec` | Optional read-only plan-first `.agents/PLAN.md` before multi-file changes |
| [`trim-ship`](./skills/trim-ship/SKILL.md) | `/trim-ship` | Pre-commit `git diff`, verification evidence, and `PLAN.md` spec-invariant assertion check |

### Zero-Config Stack Auto-Detection
Works out of the box for:
- **TypeScript / JavaScript** (`package.json` + `pnpm` / `bun` / `yarn` / `npm`)
- **Python** (`pyproject.toml` / `pytest.ini` / `uv.lock` → `pytest`, `ruff check .`, `mypy .`)
- **Rust** (`Cargo.toml` → `cargo test`, `cargo check`)
- **Go** (`go.mod` → `go test ./...`, `go vet ./...`)
- **Flutter / Dart** (`pubspec.yaml` → `flutter test`, `dart analyze`)
- **Fallback:** `Makefile` (`make test` / `make check`) or custom `.agy-trim.json`

Docs-only edits (`.md`, `.txt`, `.agents/`, `docs/`) never trigger the verification gate.

### Optional `run_workflow` Recipes (`workflows/`)
- **[`workflows/plan_build_verify.py`](./workflows/plan_build_verify.py)** — 3-phase clean-context pipeline (`Discover` on `flash_lite` → `Implement` in a fresh context → independent read-only `Audit Diff` on `flash` checking `PLAN.md` invariants).
- **[`workflows/parallel_fanout.py`](./workflows/parallel_fanout.py)** — concurrent isolated `workspace="share"` workers returning unified diffs + automatic file-overlap detection.

---

## ⚙️ Optional Project Configuration

Zero config is required. Drop `.agy-trim.json` in your repo root (see [`.agy-trim.example.json`](./.agy-trim.example.json)) to override any setting:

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

---

## 🔒 Trust & ToS Guarantees

- **100% official APIs only:** Uses standard Antigravity `plugin.json` / `hooks.json` / `sidecars/*/sidecar.json` and Gemini CLI `gemini-extension.json`. No account switchers, no binary patches, no undocumented endpoints.
- **Zero network requests:** Nothing ever leaves your machine. The Sidecar HUD binds strictly to `127.0.0.1`.
- **Fail-open safety:** If any hook encounters malformed input or an unexpected error, it fails open so it never bricks your editor or terminal.
- **Strictly validated:**
  ```text
  $ agy plugin validate --strict .
  Validating agy-trim (plugin.json)
    skills 4 · agents 0 · rules 1 · hooks 1 · mcpServers 0 · sidecars 1
  ✔ Validation passed
  ```

---

## ❓ FAQ

<details>
<summary><b>Will `agy-trim` break my hot Prompt Cache by forcing new chats?</b></summary>
No. Earlier versions warned by step count, which we removed in v0.3. `agy-trim` measures actual `transcriptPath` size via `stat()` only at turn start (`invocationNum == 0`) and advises riding hot caches while editing related files, using `/compact` after clean commits, and running `trim-handoff` only when switching tasks or approaching the ~240k auto-compaction cliff.
</details>

<details>
<summary><b>Does `plan_build_verify.py` guarantee a Pro model for subagents?</b></summary>
On individual Antigravity accounts, the backend may downgrade explicit `model="pro"` subagent requests to Flash. `plan_build_verify.py` is transparent about this: it inherits your active model tier for implementation and gets its quality boost from clean isolated contexts + an independent read-only diff auditor.
</details>

<details>
<summary><b>Will the `Stop` gate trap my agent in an endless loop on a broken legacy repo?</b></summary>
No. `maxStopRetries` defaults to `1` (strictly capped), docs-only edits are ignored, and repos with no detected test runner are skipped automatically.
</details>

---

## 🤝 Contributing & Testing

See [CONTRIBUTING.md](./CONTRIBUTING.md) and [CHANGELOG.md](./CHANGELOG.md).

```bash
python3 -m unittest discover -s tests -v
agy plugin validate --strict .
```

## License

[MIT](./LICENSE) © 2026 Timur Cheberda (`SomeStay07`) & contributors.
