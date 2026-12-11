#!/usr/bin/env python3
"""Gemini CLI lifecycle hook adapter for agy-trim v0.5 (lazy imports + locking + hookSpecificOutput)."""

from __future__ import annotations

import json
import os
import sys
from typing import Any

_PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PLUGIN_ROOT not in sys.path:
    sys.path.insert(0, _PLUGIN_ROOT)

from core.config import load_config
from core.state import load_state, resolve_state_path, save_state, state_lock

_MAX_STDIN_BYTES = 10_000_000


def _pick_workspace(payload: dict[str, Any]) -> str:
    for key in ("cwd", "project_dir", "workspace"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return os.environ.get("GEMINI_PROJECT_DIR", "")


def _extract_error(payload: dict[str, Any]) -> str:
    if payload.get("error"):
        return str(payload["error"])
    resp = payload.get("tool_response")
    if isinstance(resp, dict):
        if resp.get("error"):
            return str(resp["error"])
        if resp.get("isError"):
            return str(resp.get("content") or "tool error")
        exit_code = resp.get("exitCode")
        if isinstance(exit_code, int) and exit_code != 0:
            return f"exit status {exit_code}"
    return ""


def process_event(event: str, payload: dict[str, Any]) -> dict[str, Any]:
    workspace = _pick_workspace(payload)
    cfg = load_config(workspace)
    if not cfg.get("enabled", True):
        if event in ("before_tool", "after_agent"):
            return {"decision": "allow"}
        return {}

    session_id = str(payload.get("session_id") or payload.get("conversationId") or "gemini-default")
    transcript_path = str(payload.get("transcript_path") or payload.get("transcriptPath") or "")
    state_path = resolve_state_path(session_id)

    with state_lock(state_path):
        state = load_state(state_path)

        if event == "before_tool":
            from core.circuit_breaker import check_pre_tool
            from core.guardrails import evaluate_guardrails

            tool_name = str(payload.get("tool_name") or "")
            tool_args = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}

            parent_model = str(payload.get("model") or payload.get("modelName") or "")
            g_dec = evaluate_guardrails(
                tool_name,
                tool_args,
                cfg,
                parent_model=parent_model,
                cwd=workspace,
                tests_failing=bool(state.get("lastVerifyFailed", False)),
                runtime="gemini",
            )
            if g_dec.decision != "allow":
                state["blockedCount"] = int(state.get("blockedCount", 0)) + 1
                state["lastBlockReason"] = g_dec.reason[:200]
                save_state(state_path, state)
                mapped = "ask" if g_dec.decision == "force_ask" else g_dec.decision
                return {"decision": mapped, "reason": g_dec.reason}

            cb_dec = check_pre_tool(
                tool_name,
                tool_args,
                state,
                cfg,
                runtime="gemini",
                workspace=workspace,
                conversation_id=session_id,
            )
            if cb_dec.tripped:
                save_state(state_path, state)
                return {"decision": "deny", "reason": cb_dec.reason}

            return {"decision": "allow"}

        if event == "after_tool":
            from core.circuit_breaker import record_post_tool
            from core.verification import record_verification_event

            tool_name = str(payload.get("tool_name") or "")
            tool_args = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
            error = _extract_error(payload)

            record_post_tool(
                tool_name,
                tool_args,
                error,
                state,
                workspace=workspace,
                conversation_id=session_id,
            )
            record_verification_event(tool_name, tool_args, error, workspace, state, cfg)
            save_state(state_path, state)
            return {}

        if event == "before_agent":
            from core.handoff import handle_pre_invocation
            from core.state import clear_parent_subagent_spawn

            clear_parent_subagent_spawn(workspace, session_id)
            msgs = handle_pre_invocation(
                workspace,
                0,
                state,
                cfg,
                transcript_path=transcript_path,
                runtime="gemini",
            )
            save_state(state_path, state)
            if msgs:
                combined = "\n\n".join(msgs)
                summary = msgs[0].splitlines()[0][:140]
                return {
                    "systemMessage": summary,
                    "hookSpecificOutput": {
                        "hookEventName": "BeforeAgent",
                        "additionalContext": combined,
                    },
                }
            return {}

        if event == "session_start":
            from core.handoff import handle_session_start

            msgs = handle_session_start(workspace, state, cfg)
            save_state(state_path, state)
            if msgs:
                combined = "\n\n".join(msgs)
                summary = msgs[0].splitlines()[0][:140]
                return {
                    "systemMessage": summary,
                    "hookSpecificOutput": {
                        "hookEventName": "SessionStart",
                        "additionalContext": combined,
                    },
                }
            return {}

        if event == "after_agent":
            from core.state import clear_parent_subagent_spawn
            from core.verification import evaluate_stop_gate

            clear_parent_subagent_spawn(workspace, session_id)
            continuation_active = bool(payload.get("stop_hook_active", False))
            decision = evaluate_stop_gate(
                cwd=workspace,
                termination_reason="NO_TOOL_CALL",
                fully_idle=True,
                continuation_active=continuation_active,
                state=state,
                cfg=cfg,
            )
            if decision.should_continue:
                save_state(state_path, state)
                return {"decision": "deny", "reason": decision.reason}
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
        if event in ("before_tool", "after_agent"):
            result = {"decision": "allow"}
        else:
            result = {}

    sys.stdout.write(json.dumps(result, ensure_ascii=False))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
