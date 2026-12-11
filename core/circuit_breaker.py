"""Quota-protecting Circuit Breaker & Recursive Subagent Guard (v0.5).

Detects and interrupts runaway token-burning patterns without self-resetting holes:
1. Recursive subagent deadlocks (child conversation trying to spawn a grandchild).
2. Runaway subagent fan-out (>N spawns per turn, including `swarm` `n`/`tasks`)
   & exact duplicate (TypeName + Role + Prompt + Tasks) spawns.
3. Non-recoverable CLI auth errors (`exit status 41`, logged out) on 1st retry
   (scoped so mocked 401s inside unit tests never false-trip; cleared on new turn).
4. Same failing shell command executed N+ times consecutively OR 2*N alternating
   failing shell commands without code edits.
5. Same normalized file edited unsuccessfully N+ times in a row (with deadlock-free
   `read_file` recovery).
6. Exact same normalized file + line/limit range read N+ times consecutively without
   edits or shell runs.
"""

from __future__ import annotations

import os
import re
import time
from typing import Any

from core.guardrails import (
    EDIT_TOOL_NAMES,
    READ_TOOL_NAMES,
    SHELL_TOOL_NAMES,
    SUBAGENT_TOOL_NAMES,
    extract_command,
    extract_path,
)
from core.state import has_other_active_parent, record_parent_subagent_spawn

# Narrowed to explicit CLI/auth fatal errors so mocked HTTP 401s in test suites never false-trip
FATAL_ERROR_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(r"\bexit\s+(status|code)\s+41\b", re.IGNORECASE),
        "CLI exited with code 41 (logged out / authentication required).",
    ),
    (
        re.compile(r"\b(not\s+logged\s+in|re-?authenticate|invalid_grant|please\s+run\s+.*login)\b", re.IGNORECASE),
        "CLI authentication expired or missing credentials.",
    ),
]

TEST_RUNNER_CMD_RE = re.compile(
    r"\b(pytest|unittest|vitest|jest|mocha|cargo\s+test|go\s+test|flutter\s+test|npm\s+test|pnpm\s+test|bun\s+test)\b",
    re.IGNORECASE,
)

_WS_RE = re.compile(r"\s+")
_DOC_ONLY_EXTS = {".md", ".txt", ".rst", ".adoc", ".mdx"}


class BreakerDecision:
    __slots__ = ("tripped", "reason")

    def __init__(self, tripped: bool, reason: str = "") -> None:
        self.tripped = tripped
        self.reason = reason


def _norm_cmd(cmd: str) -> str:
    return _WS_RE.sub(" ", cmd.strip())[:240]


def _norm_path(path: str, workspace: str = "") -> str:
    if not path:
        return ""
    candidate = path if os.path.isabs(path) else (os.path.join(workspace, path) if workspace else path)
    try:
        return os.path.realpath(candidate)
    except OSError:
        return os.path.normpath(candidate)


def _safe_int(val: Any, default: int) -> int:
    if val is None or isinstance(val, bool):
        return default
    try:
        return int(val)
    except (ValueError, TypeError):
        return default


def _read_key(tool_args: dict[str, Any], workspace: str = "") -> str:
    path = _norm_path(extract_path(tool_args), workspace)
    if not path:
        return ""
    start = tool_args.get("StartLine", tool_args.get("start_line", ""))
    end = tool_args.get("EndLine", tool_args.get("end_line", ""))
    offset = tool_args.get("ByteOffset", tool_args.get("offset", ""))
    limit = tool_args.get("limit", "")
    if offset in (0, "0"):
        offset = ""
    return f"{path}:{start}:{end}:{offset}:{limit}"


def _subagent_spawn_count(tool_name: str, tool_args: dict[str, Any]) -> int:
    name = tool_name.lower()
    if name == "swarm":
        tasks = tool_args.get("tasks")
        if isinstance(tasks, list) and tasks:
            return len(tasks)
        return max(1, _safe_int(tool_args.get("n"), 1))
    subs = tool_args.get("subagents")
    if isinstance(subs, list) and subs:
        return len(subs)
    return 1


def _subagent_dedup_key(tool_args: dict[str, Any]) -> str:
    tname = str(tool_args.get("TypeName") or tool_args.get("type_name") or "").strip().lower()
    role = str(tool_args.get("Role") or tool_args.get("role") or tool_args.get("name") or "").strip().lower()
    prompt = str(tool_args.get("Prompt") or tool_args.get("prompt") or tool_args.get("brief") or "").strip()
    tasks = tool_args.get("tasks")
    task_sig = "|".join(str(t).strip().lower() for t in tasks) if isinstance(tasks, list) else ""
    if not role and not prompt and not task_sig:
        return ""
    import hashlib

    raw_sig = _WS_RE.sub(" ", prompt.lower()) + ("||" + task_sig if task_sig else "")
    p_hash = hashlib.sha256(raw_sig.encode("utf-8", errors="ignore")).hexdigest()[:8]
    return f"{tname}:{role}:{p_hash}"


def _subagent_dedup_keys(tool_args: dict[str, Any]) -> list[str]:
    keys: list[str] = []
    subs = tool_args.get("subagents")
    entries = [s for s in subs if isinstance(s, dict)] if isinstance(subs, list) and subs else [tool_args]
    for entry in entries:
        k = _subagent_dedup_key(entry)
        if k and k not in keys:
            keys.append(k)
    return keys
def _is_swarm_spawn(tool_name: str, tool_args: dict[str, Any]) -> bool:
    if tool_name.lower() != "swarm":
        return True
    return str(tool_args.get("action") or "").strip().lower() == "add"


def _match_fatal_error(cmd: str, error: str) -> str:
    if not error:
        return ""
    # Never treat test-runner stdout/stderr strings as fatal CLI auth failures (except explicit exit 41)
    is_test_cmd = bool(TEST_RUNNER_CMD_RE.search(cmd))
    for idx, (pat, msg) in enumerate(FATAL_ERROR_PATTERNS):
        if is_test_cmd and idx > 0:
            continue
        if pat.search(error):
            return msg
    return ""


def _record_block(state: dict[str, Any], reason: str) -> BreakerDecision:
    state["blockedCount"] = int(state.get("blockedCount", 0)) + 1
    state["lastBlockReason"] = reason[:200]
    return BreakerDecision(True, reason)


def check_pre_tool(
    tool_name: str,
    tool_args: dict[str, Any],
    state: dict[str, Any],
    cfg: dict[str, Any],
    *,
    runtime: str = "agy",
    workspace: str = "",
    conversation_id: str = "",
    plugin_data_dir: str | None = None,
    now_epoch: float | None = None,
) -> BreakerDecision:
    cb_cfg = cfg.get("circuitBreaker", {})
    s_cfg = cfg.get("subagentGuard", {})
    name = (tool_name or "").lower()

    # 0. Subagent recursion, spawn cap & duplicate-task guard (no self-reset holes!)
    if name in SUBAGENT_TOOL_NAMES and _is_swarm_spawn(name, tool_args) and s_cfg.get("enabled", True):
        # 0a. Recursive subagent deadlock guard (/boost parent -> child -> grandchild)
        if s_cfg.get("blockRecursiveSubagents", True) and workspace and conversation_id:
            if has_other_active_parent(workspace, conversation_id, plugin_data_dir=plugin_data_dir, now_epoch=now_epoch):
                return _record_block(
                    state,
                    (
                        "[agy-trim recursion guard] Another parent conversation in this workspace already has an "
                        "active subagent. Complete your assigned task directly instead of spawning nested grandchildren "
                        "(prevents /boost subagent deadlocks)."
                    ),
                )

        # 0b. Per-turn spawn cap (counts `swarm` `n`/`tasks` fan-out; resets on next user turn)
        max_spawns = _safe_int(s_cfg.get("maxSpawnsPerTurn", 3), 3)
        spawns = _safe_int(state.get("turnSubagentSpawns", 0), 0)
        requested = _subagent_spawn_count(name, tool_args)
        if max_spawns > 0 and (spawns >= max_spawns or spawns + requested > max_spawns):
            advice = (
                "Batch remaining tasks into a single `run_workflow` script (using `flash_lite`/`flash`) "
                "or consolidate work in the current session."
                if runtime == "agy"
                else "Consolidate remaining work in the current session instead of fanning out more subagents."
            )
            return _record_block(
                state,
                (
                    f"[agy-trim subagent guard] Turn cap exceeded ({spawns}+{requested} > {max_spawns} "
                    f"subagents this turn). {advice}"
                ),
            )

        # 0c. Exact duplicate (TypeName + Role + Prompt + Tasks hash) guard (including `subagents[]`)
        if s_cfg.get("blockDuplicateRole", True):
            seen: list[str] = state.setdefault("seenSubagentKeys", [])
            for dkey in _subagent_dedup_keys(tool_args):
                if dkey in seen:
                    return _record_block(
                        state,
                        (
                            f"[agy-trim subagent guard] Identical subagent task (`{dkey}`) was already spawned in this session. "
                            "Reuse the existing subagent via `send_message` or change the task scope."
                        ),
                    )

    if not cb_cfg.get("enabled", True):
        return BreakerDecision(False)

    # 1. Repeating, alternating, or fatal failing command check
    if name in SHELL_TOOL_NAMES:
        cmd = _norm_cmd(extract_command(tool_args))
        if cmd:
            fatal_map: dict[str, str] = state.setdefault("fatalCmdErrors", {})
            if cb_cfg.get("fastFailFatalErrors", True) and cmd in fatal_map:
                fatal_reason = fatal_map[cmd]
                return _record_block(
                    state,
                    (
                        f"[agy-trim fast-fail breaker] `{cmd[:90]}` failed with a non-recoverable error: "
                        f"{fatal_reason} Do not retry blindly; ask the user to re-authenticate or resolve the blocker."
                    ),
                )

            max_err = _safe_int(cb_cfg.get("maxConsecutiveCommandErrors", 3), 3)
            fail_counts: dict[str, int] = state.setdefault("cmdFailCounts", {})
            count = _safe_int(fail_counts.get(cmd, 0), 0)
            if max_err > 0 and count >= max_err:
                return _record_block(
                    state,
                    (
                        f"[agy-trim circuit breaker] `{cmd[:90]}` failed {count} times in a row without code edits. "
                        "Edit the relevant code to fix the root cause, or pause for the user's next turn to re-run."
                    ),
                )
            total_fails = _safe_int(state.get("consecutiveShellFails", 0), 0)
            if max_err > 0 and total_fails >= max_err * 2:
                return _record_block(
                    state,
                    (
                        f"[agy-trim circuit breaker] {total_fails} consecutive failing shell commands without code edits. "
                        "Stop retrying variations, diagnose the root cause, or edit code before re-running."
                    ),
                )

    # 2. Repeating edit failure check (normalized path; resets once file is re-read or edited successfully)
    if name in EDIT_TOOL_NAMES:
        path = _norm_path(extract_path(tool_args), workspace)
        if path:
            max_edit_err = _safe_int(cb_cfg.get("maxConsecutiveEditErrors", 3), 3)
            edit_fails: dict[str, int] = state.setdefault("editFailCounts", {})
            count = _safe_int(edit_fails.get(path, 0), 0)
            if max_edit_err > 0 and count >= max_edit_err:
                return _record_block(
                    state,
                    (
                        f"[agy-trim circuit breaker] Editing `{os.path.basename(path)}` failed {count} times consecutively. "
                        "Re-read the exact target lines with `read_file` before attempting another edit."
                    ),
                )

    # 3. Redundant identical read loop check (always allow recovery read when edit breaker is tripped!)
    if name in READ_TOOL_NAMES:
        norm_p = _norm_path(extract_path(tool_args), workspace)
        max_edit_err = _safe_int(cb_cfg.get("maxConsecutiveEditErrors", 3), 3)
        edit_fails_map: dict[str, int] = state.get("editFailCounts") or {}
        if norm_p and max_edit_err > 0 and _safe_int(edit_fails_map.get(norm_p, 0), 0) >= max_edit_err:
            return BreakerDecision(False)

        key = _read_key(tool_args, workspace)
        if key:
            max_reads = _safe_int(cb_cfg.get("maxRedundantReads", 4), 4)
            read_counts: dict[str, int] = state.setdefault("readCounts", {})
            count = _safe_int(read_counts.get(key, 0), 0)
            if max_reads > 0 and count >= max_reads:
                return _record_block(
                    state,
                    (
                        f"[agy-trim circuit breaker] Already read `{key}` {count} times with no edits or shell updates. "
                        "Reuse the content already in context instead of burning tokens re-reading."
                    ),
                )

    return BreakerDecision(False)


def record_post_tool(
    tool_name: str,
    tool_args: dict[str, Any],
    error: str,
    state: dict[str, Any],
    *,
    workspace: str = "",
    conversation_id: str = "",
    plugin_data_dir: str | None = None,
    now_epoch: float | None = None,
) -> None:
    now = now_epoch if now_epoch is not None else time.time()
    state["lastEventEpoch"] = now
    name = (tool_name or "").lower()
    failed = bool(error and str(error).strip())

    if name in SUBAGENT_TOOL_NAMES and _is_swarm_spawn(name, tool_args) and not failed:
        spawned = _subagent_spawn_count(name, tool_args)
        state["turnSubagentSpawns"] = _safe_int(state.get("turnSubagentSpawns", 0), 0) + spawned
        seen: list[str] = state.setdefault("seenSubagentKeys", [])
        for dkey in _subagent_dedup_keys(tool_args):
            if dkey not in seen:
                seen.append(dkey)
        record_parent_subagent_spawn(workspace, conversation_id, plugin_data_dir=plugin_data_dir, now_epoch=now)
        return

    if name in SHELL_TOOL_NAMES:
        cmd = _norm_cmd(extract_command(tool_args))
        if cmd:
            fail_counts: dict[str, int] = state.setdefault("cmdFailCounts", {})
            fatal_map: dict[str, str] = state.setdefault("fatalCmdErrors", {})
            if failed:
                fail_counts[cmd] = _safe_int(fail_counts.get(cmd, 0), 0) + 1
                state["consecutiveShellFails"] = _safe_int(state.get("consecutiveShellFails", 0), 0) + 1
                fatal_msg = _match_fatal_error(cmd, str(error))
                if fatal_msg:
                    fatal_map[cmd] = fatal_msg
            else:
                fail_counts.pop(cmd, None)
                fatal_map.pop(cmd, None)
                state["consecutiveShellFails"] = 0
                # Shell command succeeded (may have updated generated files/logs) -> allow fresh reads
                state["readCounts"] = {}

    elif name in EDIT_TOOL_NAMES:
        raw_path = extract_path(tool_args)
        path = _norm_path(raw_path, workspace)
        edit_fails: dict[str, int] = state.setdefault("editFailCounts", {})
        if failed:
            if path:
                edit_fails[path] = _safe_int(edit_fails.get(path, 0), 0) + 1
        else:
            if path:
                edit_fails.pop(path, None)
            _, ext = os.path.splitext((raw_path or path).lower())
            norm_rel = (raw_path or "").replace("\\", "/")
            is_doc_only = ext in _DOC_ONLY_EXTS or ".agents/" in f"/{norm_rel}"
            if not is_doc_only:
                state["cmdFailCounts"] = {}
                state["consecutiveShellFails"] = 0
            state["readCounts"] = {}

    elif name in READ_TOOL_NAMES:
        path = _norm_path(extract_path(tool_args), workspace)
        key = _read_key(tool_args, workspace)
        if not failed:
            # Reading a file unblocks its edit-failure counter so the agent can retry cleanly
            if path:
                state.setdefault("editFailCounts", {}).pop(path, None)
            if key:
                read_counts: dict[str, int] = state.setdefault("readCounts", {})
                read_counts[key] = _safe_int(read_counts.get(key, 0), 0) + 1
                state["lastReadKey"] = key
