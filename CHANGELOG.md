# Changelog

All notable changes to `agy-trim` are documented in this file.

## [0.6.0] - 2026-12-11

### Streamlined to the Golden Core (Breaking Removals)
- **Removed `sidecars/trim-hud/` & per-hook HUD disk writes**: eliminated extra JSON telemetry writes on every hook call (`core/state.py`, `adapters/agy.py`) and removed the local HTTP sidecar server and `assets/hud-preview.jpg`.
- **Removed optional `workflows/` scripts & `trim-spec` / `trim-ship` skills**: cut bundled skill count from 4 to 2 (`trim-doctor`, `trim-handoff`) to lower always-on skill metadata overhead and focus strictly on quota, verification, and handoff essentials.
- **Trimmed `core/guardrails.py` (~1,100 -> ~600 lines)**: stripped complex WAF-style exotic shell evasion parsers (`eval`/`nice`/`exec -a`/`find -exec`/depth-3 `$(...)` recursion/`curl @file`) while keeping 100% of high-signal daily protections (`rm -rf /`, force/refspec `git push`, `git reset --hard`, `DROP TABLE` on SQL clients, `.env`/symlink/bare `env` protection, lockfile/large-read shield, test-integrity guard, and subagent guards) with zero false positives.
- **Kept all core reliability & speed wins**: advisory `fcntl.flock`, PID-liveness subagent locks, zero-subprocess `.git/HEAD` reads, expanding transcript tail reads + Gemini `chats/*.json` support, config trust boundary, pure Q&A Turn-2 Stop silence, monorepo subdir support, Gemini `hookSpecificOutput.additionalContext`, and offline `doctor.py`.

## [0.5.1] - 2026-12-11

### Security & Trust Boundary
- **Config trust boundary (`core/config.py`)**: loads user-global `~/.gemini/config/agy-trim.json` before repo-local `.agy-trim.json`; untrusted workspace configs can no longer silently disable `enabled`, `guardrails.enabled`, `blockDestructiveCommands`, or `blockSecretReads` without explicit global `"allowRepoDisableGuardrails": true`.
- **PID-liveness subagent locks (`core/state.py`)**: stores parent PID with a tighter 180s TTL so `SIGKILL`ed parent sessions expire immediately instead of locking the workspace.

### Developer Experience & Multi-Window Polish
- **Pure Q&A Turn-2 silence (`core/verification.py`, `core/handoff.py`)**: tracks per-turn `turnMutated`/`turnShellRan` and resets `cmdFailCounts` on new user turns so follow-up Q&A turns never re-trigger `Stop` nags and external/DB fixes work immediately on the next turn.
- **Monorepo subdir `cwd` support (`core/git_utils.py`)**: `get_dirty_files()` strips the repo-root prefix when `cwd` is a sub-package (`apps/web`) with zero extra git subprocesses.
- **Doc-edit isolation (`core/circuit_breaker.py`)**: editing `.md`/`.txt`/`.agents/` docs no longer falsely clears failing build/test `cmdFailCounts`.
- **Multi-window UID-scoped HUD (`core/state.py`, `sidecars/trim-hud/server.py`)**: writes per-workspace metrics under UID-scoped `agy-trim-hud-<uid>/`, supports `?workspace=` query / `ANTIGRAVITY_WORKSPACE`, adds disconnect banner, and runtime-neutral compact hints.
- **`HANDOFF.md` `head` staleness & full MCP discovery (`core/handoff.py`, `core/doctor.py`, `adapters/gemini.py`)**: warns when `HEAD` moved since handoff on the same branch; quotes `workspace="..."` in `trim-handoff/SKILL.md`; audits `~/.gemini/antigravity/mcp_config.json`, `~/.gemini/settings.json`, and intra-global rule duplicates; makes Gemini CLI `systemMessage` a concise 1-line banner while keeping full context in `hookSpecificOutput.additionalContext`.

## [0.5.0] - 2026-12-10

### Security & Guardrails Hardening
- **Deep shell & nested-wrapper inspection (`core/guardrails.py`)**: quote-aware preprocessing with POSIX `\` line continuations, heredoc skipping, nested shell recursion (`bash -c`, `sh -c`, `bash -c --`, `eval`, `find -exec`), `$(...)` / backtick substitution scanning, `xargs` (`-I {}` placeholder detection), `sudo -u`/`env -u`/`nice`/`exec -a` unwrapping, piped/heredoc SQL client detection, `rm` path-traversal & system-dir checks, and `git push` refspec (`+main`, `:main`, `--force-if-includes`, `-fu`, `--delete`) blocking.
- **Secret exfiltration & symlink protection (`core/guardrails.py`)**: resolves symlinks via `os.path.realpath()` before secret checks; guards `read_many_files`, `< .env cat`, `base64`/`source`/`cp`/`curl @.env`, and inline `python`/`node` secret/env reads without false-tripping `grep "credentials.json" src/`, `cp .env.example .env`, `git push --dry-run`, or `printenv PATH`.
- **Hardened test-integrity guard (`core/guardrails.py`)**: checks existing file assertion counts on `write_file`/`write_to_file` overwrites (including empty `content=""`), strips `#` / `//` comment lines so commented-out assertions cannot hide weakening, scopes `.skip()` strictly to test runners (no `db.users.skip(10)` false positives), and checks `skipif`/`xfail` when tests are failing.
- **Binary/media exemption & pagination (`core/guardrails.py`, `core/circuit_breaker.py`)**: exempts PDFs/images/audio/video from impossible `StartLine`/`EndLine` requirements, supports non-zero `ByteOffset` pagination, and includes `limit` in `_read_key()` so Gemini CLI progressive reads never trip the read-loop breaker.

### Verification, Concurrency & Lifecycle
- **Sound verification tracking (`core/verification.py`, `core/detect.py`)**: parses executed shell segments so `echo "pytest"` / `git commit -m "fix pytest"` can never spoof passing verification; separates test runners from linters so `ruff`/`eslint` cannot erase a failing `pytest` run; rejects `pytest\necho ok`, `pytest & true`, `set -e` without `pipefail`, and spoofed `# set -o pipefail` comments; fixes `.lstrip("./")` dotfile ignore bug (`.gemini/`), detects multi-package polyglot monorepo edits, and inherits root lockfile package managers (`pnpm`/`yarn`/`bun`/`uv`).
- **Race-free state & subagent lifecycle (`core/state.py`, `core/circuit_breaker.py`, `adapters/agy.py`)**: adds advisory `fcntl.flock` locking around state & workspace-tracker mutations (zero lost updates under 10-way parallel hook calls), normalizes workspace hashes via `os.path.realpath()` (fixes macOS `/var` vs `/private/var`), clears parent subagent locks unconditionally on `Stop` (including crash/cancel) and `PreInvocation(0)`, enforces `swarm` `n`/`tasks` and `subagents[]` fan-out caps, detects alternating failing shell loops, and prevents read/edit breaker deadlocks.

### Telemetry, Protocol, HUD & Doctor
- **Zero-subprocess `.git/HEAD` reads & expanding transcript tail (`core/git_utils.py`, `core/transcript.py`)**: pure-Python `.git/HEAD` + `packed-refs` lookup cuts `SessionStart` p50 by ~30% and `PreInvocation` p50 by ~38%; expanding tail windows (`64 KB -> 4 MB`) survive >120 KB trailing tool outputs; streaming `analyze_transcript()` with `(mtime_ns, size)` caching cuts repeated HUD polls to <0.1 ms; adds Gemini CLI `chats/*.json` token parsing without double-counting `cached`.
- **Protocol & Sidecar HUD hardening (`sidecars/trim-hud/server.py`, `adapters/gemini.py`, `hooks.json`)**: Sidecar HUD now honors `ANTIGRAVITY_SIDECAR_WEB_PORT`, builds SVG via DOM `createElementNS` + `textContent` (eliminating `innerHTML` XSS), adds CSP + `Host` allowlist + `404`, and displays `Verify: FAIL` + active `lastEventEpoch` freshness; Gemini CLI adapter emits `hookSpecificOutput.additionalContext` per official Hooks spec; fixes `trim-doctor` skill invocation path and `/compress` in `gemini-cli/GEMINI.md`.
- **Accurate offline Doctor (`core/doctor.py`)**: excludes non-AI `<workspace>/rules/` folders, reports malformed `mcp_config.json` as a `HIGH` finding, skips disabled MCP servers, normalizes `.antigravityignore` globs, and redacts custom rule filenames under `--redact`.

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
