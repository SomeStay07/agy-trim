"""Configuration loader for agy-trim v0.3.

Reads optional `.agy-trim.json` from workspace root and merges with lean defaults.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

DEFAULT_CONFIG: dict[str, Any] = {
    "enabled": True,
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
        "extraDenyPatterns": [],
        "extraAskPatterns": [],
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


def load_config(workspace: str | Path | None) -> dict[str, Any]:
    """Load merged config from `<workspace>/.agy-trim.json` if present."""
    if not workspace:
        return _deep_merge(DEFAULT_CONFIG, {})
    cfg_path = Path(workspace) / ".agy-trim.json"
    if not cfg_path.is_file():
        return _deep_merge(DEFAULT_CONFIG, {})
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return _deep_merge(DEFAULT_CONFIG, raw)
    except (OSError, json.JSONDecodeError):
        pass
    return _deep_merge(DEFAULT_CONFIG, {})
