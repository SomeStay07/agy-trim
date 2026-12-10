# Contributing to `agy-trim`

Thank you for contributing! `agy-trim` follows strict design principles so it stays fast, trustworthy, and lightweight:

## Core Principles
1. **Zero external dependencies**: All runtime code in `core/`, `adapters/`, and `sidecars/` must use the Python 3.9+ standard library only.
2. **Zero network requests**: No telemetry, no external HTTP calls, no account-switching hacks.
3. **Sub-20 ms hook budget**: Keep `PreInvocation`, `PreToolUse`, and `PostToolUse` fast; avoid subprocesses on the hot path.
4. **Minimal baseline context**: Keep `rules/AGENTS.md` under ~200 tokens. Put detailed procedures in on-demand `skills/`.
5. **Fail-open safety**: Hooks must always emit valid camelCase protojson (for Antigravity) and valid JSON (for Gemini CLI) and fail open on malformed stdin.

## Running Tests & Strict Validation
```bash
# Unit + adapter protocol contract tests
python3 -m unittest discover -s tests -v

# Antigravity strict plugin validation (must pass with 0 errors and 0 warnings)
agy plugin validate --strict .
```

## Pull Requests
- Keep PRs focused and include unit tests in `tests/test_core.py` or `tests/test_adapters.py`.
- Verify `agy plugin validate --strict .` exits `0` before opening your PR.
