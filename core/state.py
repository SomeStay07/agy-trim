"""Atomic per-conversation state & workspace subagent-depth tracker (v0.4).

Uses lightweight `os.path` operations to keep hook startup latency minimal.
"""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any

_SAFE_ID_RE = re.compile(r"[^a-zA-Z0-9._-]+")
_SUBAGENT_TTL_SECONDS = 900.0


def _tmp_root() -> str:
    return os.environ.get("TMPDIR") or os.environ.get("TEMP") or os.environ.get("TMP") or "/tmp"


def _safe_id(conversation_id: str) -> str:
    cleaned = _SAFE_ID_RE.sub("_", conversation_id or "default")
    return cleaned[:96] or "default"


def resolve_state_path(
    conversation_id: str,
    artifact_dir: str | None = None,
    plugin_data_dir: str | None = None,
) -> str:
    filename = f".agy_trim_state_{_safe_id(conversation_id)}.json"
    if artifact_dir:
        base = os.path.join(artifact_dir, "scratch")
    elif plugin_data_dir:
        base = os.path.join(plugin_data_dir, "state")
    else:
        base = os.path.join(_tmp_root(), "agy-trim-state")
    return os.path.join(base, filename)


def resolve_workspace_tracker_path(workspace: str, plugin_data_dir: str | None = None) -> str:
    import hashlib

    ws_hash = hashlib.sha256((workspace or "default").encode("utf-8", errors="ignore")).hexdigest()[:12]
    base = (
        os.path.join(plugin_data_dir, "ws")
        if plugin_data_dir
        else os.path.join(_tmp_root(), "agy-trim-ws")
    )
    return os.path.join(base, f"active_subagents_{ws_hash}.json")


def resolve_hud_metrics_path() -> str:
    return os.path.join(_tmp_root(), "agy-trim-hud-metrics.json")


def default_state() -> dict[str, Any]:
    return {
        "initialGitHead": "",
        "lastSeenGitHead": "",
        "initialDirtyFiles": [],
        "codeMutated": False,
        "mutatedSinceVerify": False,
        "mutatedFiles": [],
        "lastVerifyPassed": False,
        "lastVerifyFailed": False,
        "lastVerifyMasked": False,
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
        "lastCacheHitPct": None,
        "activeModel": "",
    }


def load_state(path: str | os.PathLike[str]) -> dict[str, Any]:
    state = default_state()
    fpath = os.fspath(path)
    if not os.path.isfile(fpath):
        return state
    try:
        with open(fpath, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            state.update(data)
    except (OSError, json.JSONDecodeError):
        pass
    return state


def save_state(path: str | os.PathLike[str], state: dict[str, Any]) -> None:
    fpath = os.fspath(path)
    try:
        os.makedirs(os.path.dirname(fpath), exist_ok=True)
        tmp_path = f"{fpath}.tmp.{os.getpid()}"
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False)
        os.replace(tmp_path, fpath)
    except OSError:
        pass


def publish_hud_metrics(
    conversation_id: str,
    workspace: str,
    transcript_path: str,
    state: dict[str, Any],
) -> None:
    """Write a compact read-only telemetry snapshot for the Sidecar HUD."""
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
            "lastCacheHitPct": state.get("lastCacheHitPct"),
            "activeModel": str(state.get("activeModel") or ""),
            "blockedCount": int(state.get("blockedCount", 0)),
            "lastBlockReason": str(state.get("lastBlockReason", ""))[:200],
            "lastVerifyPassed": bool(state.get("lastVerifyPassed", False)),
            "lastVerifyMasked": bool(state.get("lastVerifyMasked", False)),
            "lastVerifyCmd": str(state.get("lastVerifyCmd", ""))[:120],
            "codeMutated": bool(state.get("codeMutated", False)),
        }
        tmp_path = f"{hud_path}.tmp.{os.getpid()}"
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(snapshot, fh, ensure_ascii=False)
        os.replace(tmp_path, hud_path)
    except OSError:
        pass


def record_parent_subagent_spawn(
    workspace: str,
    conversation_id: str,
    plugin_data_dir: str | None = None,
    now_epoch: float | None = None,
) -> None:
    if not workspace or not conversation_id:
        return
    now = now_epoch if now_epoch is not None else time.time()
    tracker = resolve_workspace_tracker_path(workspace, plugin_data_dir)
    data: dict[str, float] = {}
    if os.path.isfile(tracker):
        try:
            with open(tracker, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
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
    if not os.path.isfile(tracker):
        return
    try:
        with open(tracker, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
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
    if not workspace or not conversation_id:
        return False
    now = now_epoch if now_epoch is not None else time.time()
    tracker = resolve_workspace_tracker_path(workspace, plugin_data_dir)
    if not os.path.isfile(tracker):
        return False
    try:
        with open(tracker, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        if not isinstance(raw, dict):
            return False
        for cid, ts in raw.items():
            if cid != conversation_id and isinstance(ts, (int, float)) and (now - float(ts)) < _SUBAGENT_TTL_SECONDS:
                return True
    except (OSError, json.JSONDecodeError, ValueError):
        pass
    return False
