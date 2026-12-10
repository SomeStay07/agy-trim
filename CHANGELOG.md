# Changelog

All notable changes to `agy-trim` are documented in this file.

## [0.3.1] - 2026-12-10

### Fixed
- **Quote-aware shell segment parsing in `core/guardrails.py`**: eliminated false positives when destructive phrases (`DROP TABLE`, `git push --force`, `git reset --hard`) appear inside `git commit -m`, `git log --grep`, `grep`/`rg`, or `python3 -c` strings, while keeping full protection for real chained commands (`npm test && git push -f`, `psql -c 'DROP TABLE ...'`, `rm -rf /`).
- **Monorepo subdirectory detection in `core/detect.py` & `core/verification.py`**: when the repo root has no top-level manifest, `Stop` now walks up from mutated files to find the nearest `package.json`, `pyproject.toml`, `Cargo.toml`, `go.mod`, or `pubspec.yaml` and suggests a scoped subdir check.
- **Installed plugin rules & skills visibility in `core/doctor.py`**: now scans enabled plugins under `~/.gemini/config/plugins/*/rules/` and `skills/` (respecting disabled entries in `config.json`) so baseline token reports reflect actual loaded plugin rules.

## [0.3.0] - 2026-12-10

### Added
- **Zero-dependency Sidecar HUD (`sidecars/trim-hud/`)**: local `127.0.0.1` read-only Auxiliary Pane displaying transcript size traffic light (<180k / 180k–235k / ≥235k), 10-turn cache cycle counter, cache freshness timer (`HOT`/`WARM`/`COLD`), blocked-loop counter, and verification badge.
- **Recursive subagent deadlock guard**: tracks active parent subagents per workspace to block child→grandchild recursion (e.g. in `/boost`) and gates `define_subagent(EnableSubagentTools=true)` behind `force_ask`.
- **Global + workspace rules duplicate detection** in `core/doctor.py` plus percentage tracking against Antigravity's 20,000-token aggregate rules budget.
- **Bare `env` / `printenv` dump protection** in `core/guardrails.py` (while allowing `env VAR=1 pytest`).
- GitHub Actions CI workflow (`.github/workflows/ci.yml`), issue templates, `CONTRIBUTING.md`, and Russian documentation (`docs/README.ru.md`).

### Changed
- **Cache-aware context guard**: replaced blind 40/70 step warnings with O(1) `stat()` transcript token estimation (`180k` warn / `235k` critical) at turn start (`invocationNum == 0`) so hot Prompt Caches are preserved.
- Raised `doctor.py --sessions` transcript bloat threshold from `100k` to **`240k`** (matching real auto-compaction onset) with a `150k–240k` warm tier.
- Lowered default `verification.maxStopRetries` from `2` to **`1`** and removed git subprocess calls from `PostToolUse` (checked lazily only on `Stop`).
- Trimmed `rules/AGENTS.md` to 5 concise lines (~170 tokens).
- Changed `git push` guardrail from `force_ask` to cacheable `ask` and narrowed `BROAD_AUDIT_RE` to avoid false positives on scoped directory reviews.

### Fixed
- Fixed self-reset holes in `core/circuit_breaker.py` (`turnSubagentSpawns`, duplicate subagent keys, and `cmdFailCounts` now stay tripped until real progress or a new turn).
- Added prompt hashing to subagent deduplication so parallel scouts on distinct scopes work cleanly.
- Scoped `FATAL_ERROR_PATTERNS` so unit tests asserting `401 unauthorized` never trigger the auth fast-fail breaker.
- Reset `readCounts` after successful `run_command` executions so updated log/build outputs can be re-read cleanly.
- Fixed context warning bucket debouncing when jumping directly above the critical threshold.

## [0.2.0] - 2026-12-10
- Added `invoke_subagent` guard, fast-fail `exit 41` breaker, wall-clock stall watchdog, fingerprinted cross-tool `.agents/HANDOFF.md`, offline `doctor.py --sessions --redact`, and `PLAN.md` spec-invariant check in `trim-ship` and `plan_build_verify.py`.

## [0.1.0] - 2026-12-10
- Initial dual-runtime release for Google Antigravity (`plugin.json` + root `hooks.json`) and Gemini CLI (`gemini-cli/gemini-extension.json`), with 0-dependency Python stdlib core, 5-stack auto-detector, 4 lean skills, and 2 `run_workflow` scripts.
