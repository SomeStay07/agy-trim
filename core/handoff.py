"""Cache-aware context monitor, fingerprinted Baton Handoff, git drift, and stall watchdog (v0.3).

Measures actual `transcriptPath` size instead of blind step counts so hot
Prompt Caches (90% discount) are never broken prematurely.
"""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

from core.git_utils import get_head_info, is_git_repo

_FINGERPRINT_RE = re.compile(r"<!--\s*agy-trim:\s*([^>]+?)\s*-->")
_KV_RE = re.compile(r"(\w+)=([^\s]+)")


def parse_handoff_fingerprint(content: str) -> dict[str, str]:
    m = _FINGERPRINT_RE.search(content)
    if not m:
        return {}
    return {k.lower(): v for k, v in _KV_RE.findall(m.group(1))}


def estimate_transcript_tokens(transcript_path: str | None) -> int:
    """Fast O(1) stat()-based token estimate from `transcriptPath` (~4 bytes/token)."""
    if not transcript_path:
        return 0
    try:
        p = Path(transcript_path)
        if p.is_file():
            return p.stat().st_size // 4
    except OSError:
        pass
    return 0


def handle_session_start(
    cwd: str,
    state: dict[str, Any],
    cfg: dict[str, Any],
    now_epoch: float | None = None,
) -> list[str]:
    """Return startup system messages (compact HANDOFF.md + fingerprint check + git head pinning)."""
    now = now_epoch if now_epoch is not None else time.time()
    state["lastEventEpoch"] = now
    state["lastTurnEpoch"] = now
    h_cfg = cfg.get("handoff", {})
    if not h_cfg.get("enabled", True):
        return []

    messages: list[str] = []
    current_head = ""
    current_branch = ""

    if cwd and is_git_repo(cwd):
        current_head = get_head_info(cwd)
        if current_head:
            state["initialGitHead"] = current_head
            state["lastSeenGitHead"] = current_head
            current_branch = current_head.split("@", 1)[0]

    if cwd:
        handoff_rel = h_cfg.get("handoffFile", ".agents/HANDOFF.md")
        handoff_path = Path(cwd) / handoff_rel
        if handoff_path.is_file():
            try:
                content = handoff_path.read_text(encoding="utf-8", errors="ignore").strip()
            except OSError:
                content = ""
            if content:
                warnings: list[str] = []
                fp = parse_handoff_fingerprint(content)
                if fp:
                    fp_ws = fp.get("workspace", "")
                    fp_branch = fp.get("branch", "")
                    try:
                        resolved_cwd = str(Path(cwd).resolve())
                    except OSError:
                        resolved_cwd = cwd
                    if fp_ws and fp_ws != resolved_cwd:
                        warnings.append(
                            f"Workspace mismatch: handoff recorded `{fp_ws}`, current workspace is `{resolved_cwd}`."
                        )
                    if fp_branch and current_branch and fp_branch != current_branch:
                        warnings.append(
                            f"Branch mismatch: handoff recorded `{fp_branch}`, current branch is `{current_branch}`."
                        )

                max_chars = int(h_cfg.get("maxInjectChars", 2400))
                truncated = content[:max_chars]
                if len(content) > max_chars:
                    truncated += "\n...[truncated by agy-trim; read file if needed]"

                header = f"[agy-trim handoff loaded from `{handoff_rel}`]"
                if warnings:
                    header += "\n[WARNING] " + " ".join(warnings)
                messages.append(f"{header}\n{truncated}")

    return messages


def handle_pre_invocation(
    cwd: str,
    invocation_num: int,
    state: dict[str, Any],
    cfg: dict[str, Any],
    *,
    transcript_path: str | None = None,
    now_epoch: float | None = None,
) -> list[str]:
    """Return debounced system messages for git drift, cache-aware context limits, and stall watchdog."""
    now = now_epoch if now_epoch is not None else time.time()
    prev_epoch = float(state.get("lastEventEpoch") or 0.0)
    h_cfg = cfg.get("handoff", {})
    cb_cfg = cfg.get("circuitBreaker", {})
    messages: list[str] = []

    # Reset per-turn counters at the start of every new user turn
    if invocation_num == 0:
        state["stopContinueCount"] = 0
        state["turnSubagentSpawns"] = 0
        state["turnNumber"] = int(state.get("turnNumber", 0)) + 1
        state["lastTurnEpoch"] = now

    # Wall-clock stall watchdog (mid-turn only, so user idle time between prompts never triggers it)
    stall_secs = int(cb_cfg.get("stallWarnSeconds", 300))
    if invocation_num > 0 and stall_secs > 0 and prev_epoch > 0:
        elapsed = now - prev_epoch
        if elapsed >= stall_secs:
            mins = int(elapsed // 60)
            messages.append(
                f"[agy-trim stall watchdog] {mins}m wall-clock gap since previous step within this turn. "
                "Check if a command/model stalled before continuing."
            )

    state["lastEventEpoch"] = now

    # Measure real transcript token size via O(1) stat() (only once per user turn to stay cache-friendly!)
    est_tokens = estimate_transcript_tokens(transcript_path)
    if est_tokens > 0:
        state["estTranscriptTokens"] = est_tokens

    if not h_cfg.get("enabled", True):
        return messages

    # 1. Git HEAD drift detection (checked once per turn start)
    if invocation_num == 0 and h_cfg.get("gitDriftGuard", True) and cwd and is_git_repo(cwd):
        current_head = get_head_info(cwd)
        last_head = state.get("lastSeenGitHead", "")
        if current_head:
            if last_head and current_head != last_head:
                messages.append(
                    f"[agy-trim git drift] Repository HEAD changed from `{last_head}` to `{current_head}`. "
                    "Re-verify assumptions against current files before editing."
                )
            state["lastSeenGitHead"] = current_head

    # 2. Cache-aware transcript token guard (only at turn start `invocationNum == 0` to avoid breaking hot cache mid-turn)
    if invocation_num == 0 and est_tokens > 0:
        warned: list[str] = state.setdefault("warnedBuckets", [])
        warn_toks = int(h_cfg.get("contextWarnTokens", 180000))
        crit_toks = int(h_cfg.get("contextCriticalTokens", 235000))

        if est_tokens >= crit_toks and "ctx_critical" not in warned:
            warned.append("ctx_critical")
            if "ctx_warn" not in warned:
                warned.append("ctx_warn")
            messages.append(
                f"[agy-trim context guard] Transcript is ~{est_tokens:,} est. tokens (near ~240k–300k auto-compaction zone). "
                "If switching tasks or after cache cools, run `trim-handoff` for a clean chat; "
                "if staying in the same files, `/compact` right after your next clean `git commit`."
            )
        elif est_tokens >= warn_toks and "ctx_warn" not in warned:
            warned.append("ctx_warn")
            messages.append(
                f"[agy-trim context guard] Transcript is ~{est_tokens:,} est. tokens. "
                "Ride the hot prompt cache while working in the same files; consider `/compact` after a clean commit or messy debug loop."
            )

    return messages
