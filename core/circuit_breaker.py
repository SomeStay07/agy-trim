"""Quota-protecting Circuit Breaker & Recursive Subagent Guard (v0.3).

Detects and interrupts runaway token-burning patterns without self-resetting holes:
1. Recursive subagent deadlocks (child conversation trying to spawn a grandchild).
2. Runaway subagent fan-out (>N spawns per turn) & exact duplicate (Role + Prompt) spawns.
3. Non-recoverable CLI auth errors (`exit status 41`, logged out) on 1st retry
   — scoped so mocked 401s inside unit tests NEVER false-trip!
4. Same failing shell command executed N+ times consecutively without edits.
5. Same file edited unsuccessfully N+ times in a row.
6. Exact same file + line range read N+ times consecutively without edits or shell runs.
"""

from __future__ import annotations

import re
import time
from typing import Any

from core.guardrails import (
    READ_TOOL_NAMES,
    SHELL_TOOL_NAMES,
    SUBAGENT_TOOL_NAMES,
    extract_command,
    extract_path,
)
from core.state import has_other_active_parent, record_parent_subagent_spawn

EDIT_TOOL_NAMES = {
    "edit_file",
    "write_file",
    "replace",
    "replace_file_content",
    "multi_replace_file_content",
}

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


class BreakerDecision:
    __slots__ = ("tripped", "reason")

    def __init__(self, tripped: bool, reason: str = "") -> None:
        self.tripped = tripped
        self.reason = reason


def _norm_cmd(cmd: str) -> str:
    return _WS_RE.sub(" ", cmd.strip())[:240]


def _read_key(tool_args: dict[str, Any]) -> str:
    path = extract_path(tool_args)
    if not path:
        return ""
    start = tool_args.get("StartLine", tool_args.get("start_line", ""))
    end = tool_args.get("EndLine", tool_args.get("end_line", ""))
    offset = tool_args.get("ByteOffset", tool_args.get("offset", ""))
    return f"{path}:{start}:{end}:{offset}"


def _subagent_dedup_key(tool_args: dict[str, Any]) -> str:
    tname = str(tool_args.get("TypeName") or tool_args.get("type_name") or "").strip().lower()
    role = str(tool_args.get("Role") or tool_args.get("role") or tool_args.get("name") or "").strip().lower()
    prompt = str(tool_args.get("Prompt") or tool_args.get("prompt") or tool_args.get("brief") or "").strip()
    if not role and not prompt:
        return ""
    import hashlib

    p_hash = hashlib.sha256(_WS_RE.sub(" ", prompt.lower()).encode("utf-8", errors="ignore")).hexdigest()[:8]
    return f"{tname}:{role}:{p_hash}"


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

        # 0b. Per-turn spawn cap (stays active for the remainder of the turn; resets on next user turn)
        max_spawns = int(s_cfg.get("maxSpawnsPerTurn", 3))
        spawns = int(state.get("turnSubagentSpawns", 0))
        if max_spawns > 0 and spawns >= max_spawns:
            advice = (
                "Batch remaining tasks into a single `run_workflow` script (using `flash_lite`/`flash`) "
                "or consolidate work in the current session."
                if runtime == "agy"
                else "Consolidate remaining work in the current session instead of fanning out more subagents."
            )
            return _record_block(
                state,
                f"[agy-trim subagent guard] Turn cap reached ({spawns}/{max_spawns} subagents spawned this turn). {advice}",
            )

        # 0c. Exact duplicate (TypeName + Role + Prompt hash) guard (allows parallel scouts on different scopes!)
        if s_cfg.get("blockDuplicateRole", True):
            dkey = _subagent_dedup_key(tool_args)
            seen: list[str] = state.setdefault("seenSubagentKeys", [])
            if dkey and dkey in seen:
                return _record_block(
                    state,
                    (
                        f"[agy-trim subagent guard] Identical subagent task (`{dkey}`) was already spawned in this session. "
                        "Reuse the existing subagent via `send_message` or change the task scope."
                    ),
                )

    if not cb_cfg.get("enabled", True):
        return BreakerDecision(False)

    # 1. Repeating or fatal failing command check (stays tripped until a file edit makes progress)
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
                        f"{fatal_reason} Do not retry blindly—ask the user to re-authenticate or resolve the blocker."
                    ),
                )

            max_err = int(cb_cfg.get("maxConsecutiveCommandErrors", 3))
            fail_counts: dict[str, int] = state.setdefault("cmdFailCounts", {})
            count = int(fail_counts.get(cmd, 0))
            if count >= max_err:
                return _record_block(
                    state,
                    (
                        f"[agy-trim circuit breaker] `{cmd[:90]}` failed {count} times in a row without code edits. "
                        "Edit the relevant code to fix the root cause or ask the user before re-running."
                    ),
                )

    # 2. Repeating edit failure check (resets once file is re-read or edited successfully)
    if name in EDIT_TOOL_NAMES:
        path = extract_path(tool_args)
        if path:
            max_edit_err = int(cb_cfg.get("maxConsecutiveEditErrors", 3))
            edit_fails: dict[str, int] = state.setdefault("editFailCounts", {})
            count = int(edit_fails.get(path, 0))
            if count >= max_edit_err:
                return _record_block(
                    state,
                    (
                        f"[agy-trim circuit breaker] Editing `{path}` failed {count} times consecutively. "
                        "Re-read the exact target lines with `read_file` before attempting another edit."
                    ),
                )

    # 3. Redundant identical read loop check (resets on any edit OR successful shell command)
    if name in READ_TOOL_NAMES:
        key = _read_key(tool_args)
        if key:
            max_reads = int(cb_cfg.get("maxRedundantReads", 4))
            read_counts: dict[str, int] = state.setdefault("readCounts", {})
            count = int(read_counts.get(key, 0))
            if count >= max_reads:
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
        state["turnSubagentSpawns"] = int(state.get("turnSubagentSpawns", 0)) + 1
        dkey = _subagent_dedup_key(tool_args)
        if dkey:
            seen: list[str] = state.setdefault("seenSubagentKeys", [])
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
                fail_counts[cmd] = int(fail_counts.get(cmd, 0)) + 1
                fatal_msg = _match_fatal_error(cmd, str(error))
                if fatal_msg:
                    fatal_map[cmd] = fatal_msg
            else:
                fail_counts.pop(cmd, None)
                fatal_map.pop(cmd, None)
                # Shell command succeeded (may have updated generated files/logs) -> allow fresh reads
                state["readCounts"] = {}

    elif name in EDIT_TOOL_NAMES:
        path = extract_path(tool_args)
        edit_fails: dict[str, int] = state.setdefault("editFailCounts", {})
        if failed:
            if path:
                edit_fails[path] = int(edit_fails.get(path, 0)) + 1
        else:
            if path:
                edit_fails.pop(path, None)
            state["cmdFailCounts"] = {}
            state["fatalCmdErrors"] = {}
            state["readCounts"] = {}

    elif name in READ_TOOL_NAMES:
        path = extract_path(tool_args)
        key = _read_key(tool_args)
        if not failed:
            # Reading a file unblocks its edit-failure counter so the agent can retry cleanly
            if path:
                state.setdefault("editFailCounts", {}).pop(path, None)
            if key:
                read_counts: dict[str, int] = state.setdefault("readCounts", {})
                read_counts[key] = int(read_counts.get(key, 0)) + 1
                state["lastReadKey"] = key
