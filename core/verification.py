"""Evidence-gated verification tracker & Stop hook evaluator (v0.3).

Zero git subprocess overhead during `PostToolUse`—checks git working tree
lazily only when the agent attempts to `Stop`, with `maxStopRetries=1` default.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.circuit_breaker import EDIT_TOOL_NAMES
from core.detect import get_recommended_verify_commands
from core.git_utils import get_dirty_files, is_git_repo
from core.guardrails import SHELL_TOOL_NAMES, extract_command, extract_path

VERIFY_CMD_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"\b(pytest|unittest|nose2|tox|nox|ruff\s+check|mypy|pyright|flake8)\b"),
    re.compile(r"\b(npm|pnpm|yarn|bun)\s+(run\s+)?(test|typecheck|check|lint|build)\b"),
    re.compile(r"\b(vitest|jest|mocha|playwright\s+test|cypress\s+run|tsc\b|eslint|biome\s+check)\b"),
    re.compile(r"\bcargo\s+(test|check|clippy|build)\b"),
    re.compile(r"\bgo\s+(test|vet|build)\b"),
    re.compile(r"\b(flutter|dart)\s+(test|analyze)\b"),
    re.compile(r"\bmake\s+(test|check|lint|verify)\b"),
    re.compile(r"\bagy\s+plugin\s+validate\b"),
]


@dataclass(frozen=True)
class StopDecision:
    should_continue: bool
    reason: str = ""


def _is_ignored_file(rel_path: str, cfg: dict[str, Any]) -> bool:
    v_cfg = cfg.get("verification", {})
    norm = rel_path.replace("\\", "/").lstrip("./")
    for prefix in v_cfg.get("ignorePaths", []):
        if prefix and norm.startswith(prefix):
            return True
    suffix = Path(norm).suffix.lower()
    ignore_exts = {e.lower() for e in v_cfg.get("ignoreExtensions", [])}
    return suffix in ignore_exts


def _is_verify_command(cmd: str, configured: list[str] | None = None) -> bool:
    cleaned = cmd.strip()
    if not cleaned:
        return False
    if configured:
        for c in configured:
            if c.strip() and c.strip() in cleaned:
                return True
    return any(pat.search(cleaned) for pat in VERIFY_CMD_PATTERNS)


def record_verification_event(
    tool_name: str,
    tool_args: dict[str, Any],
    error: str,
    cwd: str,
    state: dict[str, Any],
    cfg: dict[str, Any],
) -> None:
    """Track code edits & verification runs with zero git subprocess overhead."""
    name = (tool_name or "").lower()
    failed = bool(error and str(error).strip())

    if name in EDIT_TOOL_NAMES and not failed:
        path = extract_path(tool_args)
        rel_path = path
        if path and cwd:
            try:
                rel_path = str(Path(path).resolve().relative_to(Path(cwd).resolve()))
            except ValueError:
                rel_path = path
        if not rel_path or not _is_ignored_file(rel_path, cfg):
            state["codeMutated"] = True
            state["mutatedSinceVerify"] = True
            state["lastVerifyPassed"] = False
            mutated = state.setdefault("mutatedFiles", [])
            if rel_path and rel_path not in mutated:
                mutated.append(rel_path)
        return

    if name in SHELL_TOOL_NAMES:
        cmd = extract_command(tool_args)
        configured = cfg.get("verification", {}).get("verifyCommands", [])
        if _is_verify_command(cmd, configured):
            if not failed:
                state["lastVerifyPassed"] = True
                state["mutatedSinceVerify"] = False
                state["lastVerifyCmd"] = cmd[:160]
            else:
                state["lastVerifyPassed"] = False


def evaluate_stop_gate(
    cwd: str,
    termination_reason: str,
    fully_idle: bool,
    continuation_active: bool,
    state: dict[str, Any],
    cfg: dict[str, Any],
) -> StopDecision:
    v_cfg = cfg.get("verification", {})
    if not v_cfg.get("enabled", True):
        return StopDecision(False)

    if termination_reason and termination_reason != "NO_TOOL_CALL":
        return StopDecision(False)
    if not fully_idle:
        return StopDecision(False)
    if not state.get("codeMutated", False):
        return StopDecision(False)

    max_retries = int(v_cfg.get("maxStopRetries", 1))
    retries_used = int(state.get("stopContinueCount", 0))
    if retries_used >= max_retries:
        return StopDecision(False)
    if continuation_active and retries_used >= max_retries:
        return StopDecision(False)

    # Already verified with no edits since the passing verification run
    if state.get("lastVerifyPassed") and not state.get("mutatedSinceVerify", False):
        return StopDecision(False)

    # Lazily verify git working tree has non-doc dirty files (avoids gating clean/reverted trees)
    if cwd and is_git_repo(cwd):
        dirty = [f for f in get_dirty_files(cwd) if not _is_ignored_file(f, cfg)]
        if not dirty:
            return StopDecision(False)

    configured = v_cfg.get("verifyCommands", [])
    cmds = get_recommended_verify_commands(cwd, configured, mutated_files=state.get("mutatedFiles")) if cwd else []
    if not cmds:
        return StopDecision(False)

    state["stopContinueCount"] = retries_used + 1
    state["blockedCount"] = int(state.get("blockedCount", 0)) + 1
    cmd_hint = " or ".join(f"`{c}`" for c in cmds[:2])
    reason = (
        f"[agy-trim verification gate {retries_used + 1}/{max_retries}] "
        f"Code files were modified without a passing verification check. "
        f"Run a targeted test or {cmd_hint} and fix any failures before finishing."
    )
    state["lastBlockReason"] = reason[:200]
    return StopDecision(True, reason)
