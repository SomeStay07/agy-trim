"""Atomic per-conversation state & workspace subagent-depth tracker.

Stores lightweight JSON state in `<artifactDirectoryPath>/scratch/` (preferred)
or `<tmp>/agy-trim-state/` as a safe fallback, plus a shared HUD metrics snapshot.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any

_SAFE_ID_RE = re.compile(r"[^a-zA-Z0-9._-]+")
_SUBAGENT_TTL_SECONDS = 900.0  # 15 minutes


def _safe_id(conversation_id: str) -> str:
    cleaned = _SAFE_ID_RE.sub("_", conversation_id or "default")
    return cleaned[:96] or "default"


def resolve_state_path(
    conversation_id: str,
    artifact_dir: str | None = None,
    plugin_data_dir: str | None = None,
) -> Path:
    filename = f".agy_trim_state_{_safe_id(conversation_id)}.json"
    if artifact_dir:
        base = Path(artifact_dir) / "scratch"
    elif plugin_data_dir:
        base = Path(plugin_data_dir) / "state"
    else:
        base = Path(tempfile.gettempdir()) / "agy-trim-state"
    return base / filename


def resolve_workspace_tracker_path(workspace: str, plugin_data_dir: str | None = None) -> Path:
    ws_hash = hashlib.sha256((workspace or "default").encode("utf-8", errors="ignore")).hexdigest()[:12]
    base = Path(plugin_data_dir) / "ws" if plugin_data_dir else Path(tempfile.gettempdir()) / "agy-trim-ws"
    return base / f"active_subagents_{ws_hash}.json"


def resolve_hud_metrics_path() -> Path:
    return Path(tempfile.gettempdir()) / "agy-trim-hud-metrics.json"


def default_state() -> dict[str, Any]:
    return {
        "initialGitHead": "",
        "lastSeenGitHead": "",
        "codeMutated": False,
        "mutatedSinceVerify": False,
        "mutatedFiles": [],
        "lastVerifyPassed": False,
        "lastVerifyCmd": "",
        "stopContinueCount": 0,
        "warnedBuckets": [],
        "cmdFailCounts": {},
        "fatalCmdErrors": {},
        "editFailCounts": {},
        "readCounts": {},
        "lastReadKey": "",
        "turnSubagentSpawns": 0,
        "seenSubagentKeys": [],
        "turnNumber": 0,
        "blockedCount": 0,
        "lastBlockReason": "",
        "lastEventEpoch": 0.0,
        "lastTurnEpoch": 0.0,
        "estTranscriptTokens": 0,
    }


def load_state(path: Path) -> dict[str, Any]:
    state = default_state()
    if not path.is_file():
        return state
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            state.update(data)
    except (OSError, json.JSONDecodeError):
        pass
    return state


def save_state(path: Path, state: dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_suffix(f".tmp.{os.getpid()}")
        tmp_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp_path, path)
    except OSError:
        pass


def publish_hud_metrics(
    conversation_id: str,
    workspace: str,
    transcript_path: str,
    state: dict[str, Any],
) -> None:
    """Write a compact read-only telemetry snapshot for the optional Sidecar HUD."""
    try:
        hud_path = resolve_hud_metrics_path()
        snapshot = {
            "updatedEpoch": time.time(),
            "conversationId": conversation_id,
            "workspace": workspace,
            "transcriptPath": transcript_path,
            "turnNumber": int(state.get("turnNumber", 0)),
            "lastTurnEpoch": float(state.get("lastTurnEpoch", 0.0)),
            "estTranscriptTokens": int(state.get("estTranscriptTokens", 0)),
            "blockedCount": int(state.get("blockedCount", 0)),
            "lastBlockReason": str(state.get("lastBlockReason", ""))[:200],
            "lastVerifyPassed": bool(state.get("lastVerifyPassed", False)),
            "lastVerifyCmd": str(state.get("lastVerifyCmd", ""))[:120],
            "codeMutated": bool(state.get("codeMutated", False)),
        }
        tmp_path = hud_path.with_suffix(f".tmp.{os.getpid()}")
        tmp_path.write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp_path, hud_path)
    except OSError:
        pass


def record_parent_subagent_spawn(
    workspace: str,
    conversation_id: str,
    plugin_data_dir: str | None = None,
    now_epoch: float | None = None,
) -> None:
    """Record that `conversation_id` launched a subagent in `workspace`."""
    if not workspace or not conversation_id:
        return
    now = now_epoch if now_epoch is not None else time.time()
    tracker = resolve_workspace_tracker_path(workspace, plugin_data_dir)
    data: dict[str, float] = {}
    if tracker.is_file():
        try:
            raw = json.loads(tracker.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                data = {
                    k: float(v)
                    for k, v in raw.items()
                    if isinstance(v, (int, float)) and (now - float(v)) < _SUBAGENT_TTL_SECONDS
                }
        except (OSError, json.JSONDecodeError, ValueError):
            pass
    data[conversation_id] = now
    save_state(tracker, data)


def clear_parent_subagent_spawn(
    workspace: str,
    conversation_id: str,
    plugin_data_dir: str | None = None,
) -> None:
    if not workspace or not conversation_id:
        return
    tracker = resolve_workspace_tracker_path(workspace, plugin_data_dir)
    if not tracker.is_file():
        return
    try:
        raw = json.loads(tracker.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and conversation_id in raw:
            raw.pop(conversation_id, None)
            save_state(tracker, raw)
    except (OSError, json.JSONDecodeError):
        pass


def has_other_active_parent(
    workspace: str,
    conversation_id: str,
    plugin_data_dir: str | None = None,
    now_epoch: float | None = None,
) -> bool:
    """Return True if a *different* conversation in `workspace` recently spawned a subagent."""
    if not workspace or not conversation_id:
        return False
    now = now_epoch if now_epoch is not None else time.time()
    tracker = resolve_workspace_tracker_path(workspace, plugin_data_dir)
    if not tracker.is_file():
        return False
    try:
        raw = json.loads(tracker.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return False
        for cid, ts in raw.items():
            if cid != conversation_id and isinstance(ts, (int, float)) and (now - float(ts)) < _SUBAGENT_TTL_SECONDS:
                return True
    except (OSError, json.JSONDecodeError, ValueError):
        pass
    return False
