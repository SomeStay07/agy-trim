#!/usr/bin/env python3
"""Antigravity (AGY) lifecycle hook adapter for agy-trim v0.5.

Uses per-event lazy imports, `python3 -S`, and advisory file locking to stay
fast and race-free on parallel hook calls. Reads camelCase protojson from stdin
and emits strict protojson on stdout.
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any

_PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PLUGIN_ROOT not in sys.path:
    sys.path.insert(0, _PLUGIN_ROOT)

from core.config import load_config
from core.state import load_state, publish_hud_metrics, resolve_state_path, save_state, state_lock

_MAX_STDIN_BYTES = 10_000_000


def _pick_workspace(payload: dict[str, Any]) -> str:
    cwd = payload.get("cwd")
    if isinstance(cwd, str) and cwd.strip():
        return cwd.strip()
    ws = payload.get("workspacePaths")
    if isinstance(ws, list) and ws and isinstance(ws[0], str):
        return ws[0]
    return ""


def _inject_steps(messages: list[str]) -> list[dict[str, Any]]:
    return [{"systemMessage": {"systemMessage": m}} for m in messages if m]


def _safe_int(val: Any, default: int = 0) -> int:
    if val is None or isinstance(val, bool):
        return default
    try:
        return int(val)
    except (ValueError, TypeError):
        return default


def process_event(event: str, payload: dict[str, Any]) -> dict[str, Any]:
    workspace = _pick_workspace(payload)
    cfg = load_config(workspace)
    if not cfg.get("enabled", True):
        if event in ("pre_tool_use", "stop"):
            return {"decision": "allow"}
        return {}

    conv_id = str(payload.get("conversationId") or "default")
    artifact_dir = payload.get("artifactDirectoryPath")
    if artifact_dir is not None and not isinstance(artifact_dir, str):
        artifact_dir = None
    transcript_path = str(payload.get("transcriptPath") or "")
    plugin_data = os.environ.get("PLUGIN_DATA")
    state_path = resolve_state_path(conv_id, artifact_dir=artifact_dir, plugin_data_dir=plugin_data)

    with state_lock(state_path):
        state = load_state(state_path)

        if event == "pre_tool_use":
            from core.circuit_breaker import check_pre_tool
            from core.guardrails import evaluate_guardrails

            raw_tc = payload.get("toolCall")
            tool_call = raw_tc if isinstance(raw_tc, dict) else {}
            tool_name = str(tool_call.get("name") or "")
            tool_args = tool_call.get("args") if isinstance(tool_call.get("args"), dict) else {}

            parent_model = str(payload.get("modelName") or "")
            g_dec = evaluate_guardrails(
                tool_name,
                tool_args,
                cfg,
                parent_model=parent_model,
                cwd=workspace,
                tests_failing=bool(state.get("lastVerifyFailed", False)),
                runtime="agy",
            )
            if g_dec.decision != "allow":
                state["blockedCount"] = _safe_int(state.get("blockedCount", 0)) + 1
                state["lastBlockReason"] = g_dec.reason[:200]
                save_state(state_path, state)
                publish_hud_metrics(conv_id, workspace, transcript_path, state, plugin_data_dir=plugin_data)
                return {"decision": g_dec.decision, "reason": g_dec.reason}

            cb_dec = check_pre_tool(
                tool_name,
                tool_args,
                state,
                cfg,
                runtime="agy",
                workspace=workspace,
                conversation_id=conv_id,
                plugin_data_dir=plugin_data,
            )
            if cb_dec.tripped:
                save_state(state_path, state)
                publish_hud_metrics(conv_id, workspace, transcript_path, state, plugin_data_dir=plugin_data)
                return {"decision": "deny", "reason": cb_dec.reason}

            return {"decision": "allow"}

        if event == "post_tool_use":
            from core.circuit_breaker import record_post_tool
            from core.verification import record_verification_event

            raw_tc = payload.get("toolCall")
            tool_call = raw_tc if isinstance(raw_tc, dict) else {}
            tool_name = str(tool_call.get("name") or "")
            tool_args = tool_call.get("args") if isinstance(tool_call.get("args"), dict) else {}
            error = str(payload.get("error") or "")

            record_post_tool(
                tool_name,
                tool_args,
                error,
                state,
                workspace=workspace,
                conversation_id=conv_id,
                plugin_data_dir=plugin_data,
            )
            record_verification_event(tool_name, tool_args, error, workspace, state, cfg)
            save_state(state_path, state)
            publish_hud_metrics(conv_id, workspace, transcript_path, state, plugin_data_dir=plugin_data)
            return {}

        if event == "pre_invocation":
            from core.handoff import handle_pre_invocation
            from core.state import clear_parent_subagent_spawn

            inv_num = _safe_int(payload.get("invocationNum"), 0)
            if inv_num == 0:
                clear_parent_subagent_spawn(workspace, conv_id, plugin_data_dir=plugin_data)
            prev_tokens = _safe_int(state.get("estTranscriptTokens", 0))
            msgs = handle_pre_invocation(
                workspace,
                inv_num,
                state,
                cfg,
                transcript_path=transcript_path,
                runtime="agy",
            )
            # Avoid redundant disk/HUD writes on intermediate steps when nothing changed
            tokens_changed = _safe_int(state.get("estTranscriptTokens", 0)) != prev_tokens
            if inv_num == 0 or msgs or tokens_changed:
                save_state(state_path, state)
                publish_hud_metrics(conv_id, workspace, transcript_path, state, plugin_data_dir=plugin_data)
            if msgs:
                return {"injectSteps": _inject_steps(msgs), "terminationBehavior": ""}
            return {}

        if event == "session_start":
            from core.handoff import handle_session_start

            msgs = handle_session_start(workspace, state, cfg)
            save_state(state_path, state)
            publish_hud_metrics(conv_id, workspace, transcript_path, state, plugin_data_dir=plugin_data)
            if msgs:
                return {"injectSteps": _inject_steps(msgs)}
            return {}

        if event == "stop":
            from core.state import clear_parent_subagent_spawn
            from core.verification import evaluate_stop_gate

            term_reason = str(payload.get("terminationReason") or "NO_TOOL_CALL")
            fully_idle = bool(payload.get("fullyIdle", True))
            continuation_active = bool(payload.get("continuationActive", False))

            # Always clear active parent lock on Stop (including ERROR / USER_CANCELED)
            clear_parent_subagent_spawn(workspace, conv_id, plugin_data_dir=plugin_data)

            decision = evaluate_stop_gate(
                cwd=workspace,
                termination_reason=term_reason,
                fully_idle=fully_idle,
                continuation_active=continuation_active,
                state=state,
                cfg=cfg,
            )
            if decision.should_continue:
                save_state(state_path, state)
                publish_hud_metrics(conv_id, workspace, transcript_path, state, plugin_data_dir=plugin_data)
                return {"decision": "continue", "reason": decision.reason}
            return {"decision": "allow"}

    return {}


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    event = args[0] if args else ""
    try:
        raw = sys.stdin.read(_MAX_STDIN_BYTES)
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            payload = {}
    except Exception:
        payload = {}

    try:
        result = process_event(event, payload)
    except Exception as exc:
        try:
            sys.stderr.write(f"[agy-trim fail-open] {event}: {type(exc).__name__}: {exc}\n")
        except Exception:
            pass
        if event in ("pre_tool_use", "stop"):
            result = {"decision": "allow"}
        else:
            result = {}

    sys.stdout.write(json.dumps(result, ensure_ascii=False))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
