"""Evidence-gated verification tracker & Stop hook evaluator (v0.4).

- Zero git subprocess overhead during `PostToolUse`.
- Rejects masked exit codes (`|| true`, `; true`, piped `| tail` without `pipefail`).
- Excludes pre-existing dirty files recorded at `SessionStart`.
- Suggests targeted test file commands when a specific test file was edited.
"""

from __future__ import annotations

import os
import re
from typing import Any

from core.guardrails import EDIT_TOOL_NAMES, SHELL_TOOL_NAMES, TEST_FILE_RE, extract_command, extract_path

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

# Shell constructs that mask a failing test exit code into exit 0
MASKED_EXIT_RE = re.compile(
    r"(\|\|\s*(true|:)\b|;\s*(true|exit\s+0)\b|\|\s*(head|tail|grep|rg|awk|sed|tee|cat|less|more|wc)\b)",
    re.IGNORECASE,
)
PIPEFAIL_RE = re.compile(r"\bset\s+(-[a-zA-Z]*o\s+pipefail|-[a-zA-Z]*e)\b")


class StopDecision:
    __slots__ = ("should_continue", "reason")

    def __init__(self, should_continue: bool, reason: str = "") -> None:
        self.should_continue = should_continue
        self.reason = reason


def _is_ignored_file(rel_path: str, cfg: dict[str, Any]) -> bool:
    v_cfg = cfg.get("verification", {})
    norm = rel_path.replace("\\", "/").lstrip("./")
    for prefix in v_cfg.get("ignorePaths", []):
        if prefix and norm.startswith(prefix):
            return True
    _, suffix = os.path.splitext(norm)
    ignore_exts = {e.lower() for e in v_cfg.get("ignoreExtensions", [])}
    return suffix.lower() in ignore_exts


def _is_verify_command(cmd: str, configured: list[str] | None = None) -> bool:
    cleaned = cmd.strip()
    if not cleaned:
        return False
    if configured:
        for c in configured:
            if c.strip() and c.strip() in cleaned:
                return True
    return any(pat.search(cleaned) for pat in VERIFY_CMD_PATTERNS)


def is_masked_verify_command(cmd: str) -> bool:
    """Return True if a verification command hides failures behind `|| true` or an un-pipefailed pipe."""
    if not cmd:
        return False
    if PIPEFAIL_RE.search(cmd) and "|| true" not in cmd and "|| :" not in cmd and "; true" not in cmd:
        return False
    return bool(MASKED_EXIT_RE.search(cmd))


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
                rel_path = os.path.relpath(os.path.realpath(path), os.path.realpath(cwd))
                if rel_path.startswith(".."):
                    rel_path = path
            except ValueError:
                rel_path = path
        if not rel_path or not _is_ignored_file(rel_path, cfg):
            state["codeMutated"] = True
            state["mutatedSinceVerify"] = True
            state["lastVerifyPassed"] = False
            state["lastVerifyMasked"] = False
            mutated = state.setdefault("mutatedFiles", [])
            if rel_path and rel_path not in mutated:
                mutated.append(rel_path)
        return

    if name in SHELL_TOOL_NAMES:
        cmd = extract_command(tool_args)
        configured = cfg.get("verification", {}).get("verifyCommands", [])
        if _is_verify_command(cmd, configured):
            reject_masked = cfg.get("integrityGuard", {}).get("rejectMaskedVerifyPipes", True)
            if failed:
                state["lastVerifyPassed"] = False
                state["lastVerifyFailed"] = True
                state["lastVerifyMasked"] = False
            elif reject_masked and is_masked_verify_command(cmd):
                state["lastVerifyPassed"] = False
                state["lastVerifyMasked"] = True
                state["lastVerifyCmd"] = cmd[:160]
            else:
                state["lastVerifyPassed"] = True
                state["lastVerifyFailed"] = False
                state["lastVerifyMasked"] = False
                state["mutatedSinceVerify"] = False
                state["lastVerifyCmd"] = cmd[:160]


def _targeted_test_hint(mutated_files: list[str], base_cmds: list[str]) -> str | None:
    test_files = [f for f in mutated_files if TEST_FILE_RE.search(f.replace("\\", "/"))]
    if len(test_files) != 1:
        return None
    tf = test_files[0]
    joined = " ".join(base_cmds)
    if tf.endswith(".py") and "pytest" in joined:
        return f"pytest {tf}"
    if tf.endswith((".ts", ".tsx", ".js", ".jsx")) and ("vitest" in joined or "npm test" in joined or "pnpm test" in joined):
        return f"npx vitest run {tf}" if "vitest" in joined else None
    return None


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

    if state.get("lastVerifyPassed") and not state.get("mutatedSinceVerify", False):
        return StopDecision(False)

    # Lazy imports (only executed on actual Stop gate check)
    from core.detect import get_recommended_verify_commands
    from core.git_utils import get_dirty_files, is_git_repo

    mutated_files = list(state.get("mutatedFiles") or [])

    if cwd and is_git_repo(cwd):
        pre_existing = set(state.get("initialDirtyFiles") or [])
        mutated_set = set(mutated_files)
        dirty = [
            f for f in get_dirty_files(cwd)
            if not _is_ignored_file(f, cfg) and (f not in pre_existing or f in mutated_set)
        ]
        if not dirty:
            return StopDecision(False)

    configured = v_cfg.get("verifyCommands", [])
    cmds = get_recommended_verify_commands(cwd, configured, mutated_files=mutated_files) if cwd else []
    if not cmds:
        return StopDecision(False)

    state["stopContinueCount"] = retries_used + 1
    state["blockedCount"] = int(state.get("blockedCount", 0)) + 1

    targeted = _targeted_test_hint(mutated_files, cmds)
    suggestions = ([targeted] if targeted else []) + cmds[:2]
    cmd_hint = " or ".join(f"`{c}`" for c in suggestions[:2])

    if state.get("lastVerifyMasked"):
        reason = (
            f"[agy-trim verification gate {retries_used + 1}/{max_retries}] "
            f"Previous verification command masked its exit code (pipe or `|| true`). "
            f"Re-run {cmd_hint} directly without masking the exit status."
        )
    else:
        reason = (
            f"[agy-trim verification gate {retries_used + 1}/{max_retries}] "
            f"Code files were modified without a passing verification check. "
            f"Run {cmd_hint} and fix any failures before finishing."
        )
    state["lastBlockReason"] = reason[:200]
    return StopDecision(True, reason)
