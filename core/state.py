"""Atomic per-conversation state & workspace subagent-depth tracker (v0.6).

Uses advisory file locking (`fcntl.flock`) + atomic `os.replace` so parallel
hook invocations never lose updates or corrupt JSON state.
"""

from __future__ import annotations

from contextlib import contextmanager
import json
import os
import re
import time
from typing import Any, Iterator

try:
    import fcntl
except ImportError:  # Windows fallback
    fcntl = None  # type: ignore[assignment]

_SAFE_ID_RE = re.compile(r"[^a-zA-Z0-9._-]+")
_SUBAGENT_TTL_SECONDS = 180.0


def _pid_alive(pid: int) -> bool:
    if pid <= 1:
        return True
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return True


def _entry_active(val: Any, now: float) -> tuple[bool, float, int]:
    """Support both legacy float timestamps and `{ts, ppid}` records with PID liveness."""
    if isinstance(val, (int, float)):
        ts = float(val)
        return (now - ts) < _SUBAGENT_TTL_SECONDS, ts, 0
    if isinstance(val, dict):
        ts_raw = val.get("ts")
        if not isinstance(ts_raw, (int, float)):
            return False, 0.0, 0
        ts = float(ts_raw)
        ppid = int(val.get("ppid") or 0) if isinstance(val.get("ppid"), int) else 0
        if (now - ts) >= _SUBAGENT_TTL_SECONDS:
            return False, ts, ppid
        if ppid > 1 and not _pid_alive(ppid):
            return False, ts, ppid
        return True, ts, ppid
    return False, 0.0, 0


def _tmp_root() -> str:
    return os.environ.get("TMPDIR") or os.environ.get("TEMP") or os.environ.get("TMP") or "/tmp"


def _safe_id(conversation_id: str) -> str:
    cleaned = _SAFE_ID_RE.sub("_", conversation_id or "default")
    return cleaned[:96] or "default"


def _norm_workspace(workspace: str) -> str:
    if not workspace:
        return "default"
    try:
        return os.path.realpath(workspace)
    except OSError:
        return workspace


@contextmanager
def state_lock(path: str | os.PathLike[str]) -> Iterator[None]:
    """Acquire an exclusive advisory lock around read-modify-write state updates."""
    if fcntl is None:
        yield
        return
    fpath = os.fspath(path)
    lock_fd = None
    try:
        parent = os.path.dirname(fpath)
        if parent:
            os.makedirs(parent, exist_ok=True)
        lock_fd = open(f"{fpath}.lock", "a+", encoding="utf-8")
        fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX)
    except OSError:
        if lock_fd is not None:
            try:
                lock_fd.close()
            except OSError:
                pass
            lock_fd = None
    try:
        yield
    finally:
        if lock_fd is not None:
            try:
                fcntl.flock(lock_fd.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                lock_fd.close()
            except OSError:
                pass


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

    ws_norm = _norm_workspace(workspace)
    ws_hash = hashlib.sha256(ws_norm.encode("utf-8", errors="ignore")).hexdigest()[:12]
    base = (
        os.path.join(plugin_data_dir, "ws")
        if plugin_data_dir
        else os.path.join(_tmp_root(), "agy-trim-ws")
    )
    return os.path.join(base, f"active_subagents_{ws_hash}.json")


def default_state() -> dict[str, Any]:
    return {
        "initialGitHead": "",
        "lastSeenGitHead": "",
        "initialDirtyFiles": [],
        "codeMutated": False,
        "mutatedSinceVerify": False,
        "mutatedFiles": [],
        "turnMutated": False,
        "turnShellRan": False,
        "shellCommandRan": False,
        "lastVerifyPassed": False,
        "lastVerifyFailed": False,
        "lastTestFailed": False,
        "lastVerifyMasked": False,
        "lastVerifyCmd": "",
        "stopContinueCount": 0,
        "warnedBuckets": [],
        "cmdFailCounts": {},
        "consecutiveShellFails": 0,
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
        parent = os.path.dirname(fpath)
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp_path = f"{fpath}.tmp.{os.getpid()}"
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False)
        os.replace(tmp_path, fpath)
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
    with state_lock(tracker):
        data: dict[str, Any] = {}
        if os.path.isfile(tracker):
            try:
                with open(tracker, "r", encoding="utf-8") as fh:
                    raw = json.load(fh)
                if isinstance(raw, dict):
                    for k, v in raw.items():
                        alive, ts, ppid = _entry_active(v, now)
                        if alive:
                            data[k] = {"ts": ts, "ppid": ppid} if ppid else ts
            except (OSError, json.JSONDecodeError, ValueError):
                pass
        data[conversation_id] = {"ts": now, "ppid": os.getppid()}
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
    with state_lock(tracker):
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
        for cid, val in raw.items():
            if cid != conversation_id:
                alive, _, _ = _entry_active(val, now)
                if alive:
                    return True
    except (OSError, json.JSONDecodeError, ValueError):
        pass
    return False
