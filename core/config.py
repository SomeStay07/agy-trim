"""Configuration loader for agy-trim v0.5.

Merges defaults -> optional user-global `~/.gemini/config/agy-trim.json` ->
optional workspace `<workspace>/.agy-trim.json`.
Enforces a security trust boundary so an untrusted repository's `.agy-trim.json`
cannot silently disable destructive-command or secret-read guardrails unless the
user explicitly opts in via global `"allowRepoDisableGuardrails": true`.
"""

from __future__ import annotations

import json
import os
from typing import Any

DEFAULT_CONFIG: dict[str, Any] = {
    "enabled": True,
    "allowRepoDisableGuardrails": False,
    "circuitBreaker": {
        "enabled": True,
        "maxConsecutiveCommandErrors": 3,
        "maxConsecutiveEditErrors": 3,
        "maxRedundantReads": 4,
        "fastFailFatalErrors": True,
        "stallWarnSeconds": 300,
    },
    "subagentGuard": {
        "enabled": True,
        "maxSpawnsPerTurn": 3,
        "blockBroadProAudit": True,
        "blockDuplicateRole": True,
        "blockRecursiveSubagents": True,
        "blockEnableSubagentTools": True,
    },
    "guardrails": {
        "enabled": True,
        "blockSecretReads": True,
        "blockDestructiveCommands": True,
        "askOnPushOrPublish": True,
        "blockUnboundedLargeReads": True,
        "maxUnboundedReadBytes": 204800,
        "extraDenyPatterns": [],
        "extraAskPatterns": [],
    },
    "integrityGuard": {
        "enabled": True,
        "blockTestSkipping": True,
        "blockAssertionWeakening": True,
        "rejectMaskedVerifyPipes": True,
    },
    "verification": {
        "enabled": True,
        "maxStopRetries": 1,
        "verifyCommands": [],
        "ignoreExtensions": [".md", ".txt", ".rst", ".svg", ".png", ".jpg", ".gif", ".ico"],
        "ignorePaths": [".agents/", ".gemini/", "docs/"],
    },
    "handoff": {
        "enabled": True,
        "handoffFile": ".agents/HANDOFF.md",
        "maxInjectChars": 2400,
        "contextWarnTokens": 180000,
        "contextCriticalTokens": 235000,
        "gitDriftGuard": True,
        "sessionSnapshot": True,
    },
}


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def _read_json_dict(path: str) -> dict[str, Any]:
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        return raw if isinstance(raw, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def load_config(
    workspace: str | os.PathLike[str] | None,
    *,
    home_dir: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Load merged config from user-global `~/.gemini/config/agy-trim.json` and `<workspace>/.agy-trim.json`."""
    home = os.fspath(home_dir) if home_dir else os.path.expanduser("~")
    global_raw = _read_json_dict(os.path.join(home, ".gemini", "config", "agy-trim.json"))
    merged = _deep_merge(DEFAULT_CONFIG, global_raw)

    if not workspace:
        return merged

    repo_raw = _read_json_dict(os.path.join(os.fspath(workspace), ".agy-trim.json"))
    if not repo_raw:
        return merged

    allow_disable = bool(merged.get("allowRepoDisableGuardrails", False))
    sanitized = dict(repo_raw)
    sanitized.pop("allowRepoDisableGuardrails", None)

    if not allow_disable:
        # Untrusted workspace configs cannot silently disable core safety protections
        if sanitized.get("enabled") is False:
            sanitized.pop("enabled", None)
        g_over = sanitized.get("guardrails")
        if isinstance(g_over, dict):
            g_clean = dict(g_over)
            for protected_key in ("enabled", "blockDestructiveCommands", "blockSecretReads"):
                if g_clean.get(protected_key) is False:
                    g_clean.pop(protected_key, None)
            sanitized["guardrails"] = g_clean

    return _deep_merge(merged, sanitized)
