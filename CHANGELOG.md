# Changelog

All notable changes to `agy-trim` are documented in this file.

## [0.4.0] - 2026-12-10

### Added
- **Exact transcript telemetry (`core/transcript.py`)**: parses real `input_tokens`, `cache_read_tokens`, `output_tokens`, and `model` fields directly from local Antigravity `transcript.jsonl` files (<1 ms O(1) 64 KB tail read on the hot hook path; full-session curve, warm prompt-cache hit rate, compaction drops, and cache resets for Sidecar HUD and `doctor.py`).
- **Anti-test-tampering integrity guard (`core/guardrails.py`)**: prompts (`force_ask`) if an edit introduces new test skip/ignore markers (`.skip(`, `xit(`, `@pytest.mark.skip`, `#[ignore]`, `t.Skip(`) or deletes test assertions while tests are failing.
- **Masked verification exit-code guard (`core/verification.py`)**: rejects `|| true`, `; true`, and un-pipefailed pipes (`pytest | tail`) from counting as passing verification; suggests targeted test file commands when a single test file was edited.
- **Unbounded large-file and lockfile read shield (`core/guardrails.py`)**: blocks unbounded `read_file`/`view_file` calls (without `StartLine`/`EndLine`) on lockfiles (`package-lock.json`, `pnpm-lock.yaml`, `Cargo.lock`, etc.), minified bundles, and files >200 KB.
- **Sidecar HUD v0.4 (`sidecars/trim-hud/server.py`)**: displays exact context tokens, last-step and warm Prompt-Cache Hit Rate %, active model badge, compaction/cache-reset counters, and an inline SVG stacked bar chart of cached vs fresh tokens over the last 12 planner steps (0 external chart libraries).
- **Cold-start workspace snapshot & pre-existing dirty-file snapshot (`core/handoff.py`)**: injects a compact (~120 token) workspace map once on `SessionStart` when no `HANDOFF.md` exists, and records pre-existing dirty files so `Stop` never nags about changes made before the session started.

### Performance
- **~40-46% faster hook execution**: switched `hooks.json` to `python3 -S`, added per-event lazy imports in `adapters/agy.py` and `adapters/gemini.py`, and removed `tempfile`/`dataclasses` from the hook hot path (measured p50 dropped from ~45-50 ms to **26-30 ms**).

## [0.3.1] - 2026-12-10

### Fixed
- **Quote-aware shell segment parsing in `core/guardrails.py`**: eliminated false positives when destructive phrases (`DROP TABLE`, `git push --force`, `git reset --hard`) appear inside `git commit -m`, `git log --grep`, `grep`/`rg`, or `python3 -c` strings, while keeping full protection for real chained commands (`npm test && git push -f`, `psql -c 'DROP TABLE ...'`, `rm -rf /`).
- **Monorepo subdirectory detection in `core/detect.py` & `core/verification.py`**: when the repo root has no top-level manifest, `Stop` now walks up from mutated files to find the nearest `package.json`, `pyproject.toml`, `Cargo.toml`, `go.mod`, or `pubspec.yaml` and suggests a scoped subdir check.
- **Installed plugin rules & skills visibility in `core/doctor.py`**: now scans enabled plugins under `~/.gemini/config/plugins/*/rules/` and `skills/` (respecting disabled entries in `config.json`) so baseline token reports reflect actual loaded plugin rules.

## [0.3.0] - 2026-12-10

### Added
- Zero-dependency Sidecar HUD (`sidecars/trim-hud/`), recursive subagent deadlock guard, global + workspace duplicate rules audit, bare `env`/`printenv` guard, GitHub Actions CI, and Russian docs.
- Replaced 40/70 step warnings with cache-aware context thresholds (`180k` warn / `235k` critical), lowered `maxStopRetries` to `1`, trimmed `rules/AGENTS.md` to 5 lines (~170 tokens).

## [0.2.0] - 2026-12-10
- Added `invoke_subagent` guard, fast-fail `exit 41` breaker, wall-clock stall watchdog, fingerprinted cross-tool `.agents/HANDOFF.md`, offline `doctor.py --sessions --redact`, and `PLAN.md` spec-invariant check.

## [0.1.0] - 2026-12-10
- Initial dual-runtime release for Google Antigravity and Gemini CLI.
