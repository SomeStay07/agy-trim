"""Exact-token context monitor, cold-start snapshot, fingerprinted Handoff, git drift, and stall watchdog (v0.5)."""

from __future__ import annotations

import os
import re
import time
from typing import Any

from core.transcript import read_latest_usage

_FINGERPRINT_RE = re.compile(r"<!--\s*agy-trim:\s*([^>]+?)\s*-->")
_KV_QUOTED_RE = re.compile(r"""(\w+)=(?:"([^"]*)"|'([^']*)'|(.+?)(?=\s+\w+=|$))""")
_SNAPSHOT_IGNORE = {
    ".git",
    "node_modules",
    "dist",
    "build",
    ".next",
    "target",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".dart_tool",
    ".DS_Store",
}


def parse_handoff_fingerprint(content: str) -> dict[str, str]:
    """Parse `<!-- agy-trim: workspace="..." branch=... -->`, supporting spaces & quotes."""
    m = _FINGERPRINT_RE.search(content)
    if not m:
        return {}
    out: dict[str, str] = {}
    for k, dq, sq, bare in _KV_QUOTED_RE.findall(m.group(1).strip()):
        val = dq if dq else (sq if sq else bare.strip())
        out[k.lower()] = val
    return out


def _build_workspace_snapshot(cwd: str, head: str) -> str:
    """Build a compact (<= 550 chars, ~120 tokens) cold-start workspace map."""
    from core.detect import detect_stacks

    parts: list[str] = []
    if head:
        parts.append(f"HEAD: `{head}`")
    stacks = detect_stacks(cwd)
    if stacks:
        stack_str = ", ".join(
            f"{s.name} ({', '.join(s.verify_commands[:2]) or 'no runner'})" for s in stacks[:3]
        )
        parts.append(f"Stack: {stack_str}")
    try:
        entries = sorted(e for e in os.listdir(cwd) if e not in _SNAPSHOT_IGNORE and not e.startswith("."))
        if entries:
            shown = [f"{e}/" if os.path.isdir(os.path.join(cwd, e)) else e for e in entries[:14]]
            suffix = f" (+{len(entries) - 14} more)" if len(entries) > 14 else ""
            parts.append("Top-level: " + ", ".join(shown) + suffix)
    except OSError:
        pass
    if not parts:
        return ""
    return "[agy-trim workspace snapshot]\n" + " | ".join(parts[:2]) + ("\n" + parts[2] if len(parts) > 2 else "")


def handle_session_start(
    cwd: str,
    state: dict[str, Any],
    cfg: dict[str, Any],
    now_epoch: float | None = None,
) -> list[str]:
    """Record git baseline and return startup system messages (HANDOFF.md or workspace snapshot)."""
    now = now_epoch if now_epoch is not None else time.time()
    state["lastEventEpoch"] = now
    state["lastTurnEpoch"] = now

    current_head = ""
    current_branch = ""
    # Always capture git baseline & pre-existing dirty files even if handoff injection is disabled
    if cwd:
        from core.git_utils import get_dirty_files, get_head_info, is_git_repo

        if is_git_repo(cwd):
            current_head = get_head_info(cwd)
            if current_head:
                state["initialGitHead"] = current_head
                state["lastSeenGitHead"] = current_head
                current_branch = current_head.split("@", 1)[0]
            state["initialDirtyFiles"] = get_dirty_files(cwd)

    h_cfg = cfg.get("handoff", {})
    if not h_cfg.get("enabled", True):
        return []

    messages: list[str] = []
    handoff_loaded = False
    if cwd:
        handoff_rel = h_cfg.get("handoffFile", ".agents/HANDOFF.md")
        handoff_path = os.path.join(cwd, handoff_rel)
        if os.path.isfile(handoff_path):
            try:
                with open(handoff_path, "r", encoding="utf-8", errors="ignore") as fh:
                    content = fh.read().strip()
            except OSError:
                content = ""
            if content:
                handoff_loaded = True
                warnings: list[str] = []
                fp = parse_handoff_fingerprint(content)
                if fp:
                    fp_ws = fp.get("workspace", "")
                    fp_branch = fp.get("branch", "")
                    fp_head = fp.get("head", "")
                    resolved_cwd = os.path.realpath(cwd)
                    resolved_fp_ws = os.path.realpath(fp_ws) if fp_ws else ""
                    if fp_ws and resolved_fp_ws != resolved_cwd:
                        warnings.append(
                            f"Workspace mismatch: handoff recorded `{fp_ws}`, current workspace is `{resolved_cwd}`."
                        )
                    if fp_branch and current_branch and fp_branch != current_branch:
                        warnings.append(
                            f"Branch mismatch: handoff recorded `{fp_branch}`, current branch is `{current_branch}`."
                        )
                    elif fp_head and current_head:
                        cur_sha = current_head.split("@", 1)[1] if "@" in current_head else current_head
                        fp_sha = fp_head.split("@", 1)[1] if "@" in fp_head else fp_head
                        if fp_sha and cur_sha and not cur_sha.startswith(fp_sha) and not fp_sha.startswith(cur_sha):
                            warnings.append(
                                f"HEAD moved since handoff: recorded `{fp_head}`, current HEAD is `{current_head}`."
                            )

                max_chars = int(h_cfg.get("maxInjectChars", 2400))
                truncated = content[:max_chars]
                if len(content) > max_chars:
                    truncated += "\n...[truncated by agy-trim; read file if needed]"

                header = f"[agy-trim handoff loaded from `{handoff_rel}`]"
                if warnings:
                    header += "\n[WARNING] " + " ".join(warnings)
                messages.append(f"{header}\n{truncated}")

        if not handoff_loaded and h_cfg.get("sessionSnapshot", True):
            snap = _build_workspace_snapshot(cwd, current_head)
            if snap:
                messages.append(snap)

    return messages


def handle_pre_invocation(
    cwd: str,
    invocation_num: int,
    state: dict[str, Any],
    cfg: dict[str, Any],
    *,
    transcript_path: str | None = None,
    now_epoch: float | None = None,
    runtime: str = "agy",
) -> list[str]:
    """Return debounced system messages for git drift, exact-token context guard, and stall watchdog."""
    now = now_epoch if now_epoch is not None else time.time()
    prev_epoch = float(state.get("lastEventEpoch") or 0.0)
    h_cfg = cfg.get("handoff", {})
    cb_cfg = cfg.get("circuitBreaker", {})
    messages: list[str] = []

    if invocation_num == 0:
        state["stopContinueCount"] = 0
        state["turnSubagentSpawns"] = 0
        state["turnMutated"] = False
        state["turnShellRan"] = False
        # Allow CLI/build commands to retry cleanly on a new user turn after external/auth fixes
        state["fatalCmdErrors"] = {}
        state["cmdFailCounts"] = {}
        state["consecutiveShellFails"] = 0
        state["turnNumber"] = int(state.get("turnNumber", 0)) + 1
        state["lastTurnEpoch"] = now

    # Wall-clock stall watchdog (mid-turn only)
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

    # Expanding tail-read for exact model-reported tokens & cache hit %
    usage = read_latest_usage(transcript_path)
    ctx_tokens = int(usage["contextTokens"])
    if ctx_tokens > 0:
        state["estTranscriptTokens"] = ctx_tokens
        if usage["lastCacheHitPct"] is not None:
            state["lastCacheHitPct"] = usage["lastCacheHitPct"]
        if usage["model"]:
            state["activeModel"] = usage["model"]

    if not h_cfg.get("enabled", True):
        return messages

    # 1. Zero-subprocess Git HEAD drift detection (turn start only)
    if invocation_num == 0 and h_cfg.get("gitDriftGuard", True) and cwd:
        from core.git_utils import get_head_info

        current_head = get_head_info(cwd)
        last_head = state.get("lastSeenGitHead", "")
        if current_head:
            if last_head and current_head != last_head:
                messages.append(
                    f"[agy-trim git drift] Repository HEAD changed from `{last_head}` to `{current_head}`. "
                    "Re-verify assumptions against current files before editing."
                )
            state["lastSeenGitHead"] = current_head

    # 2. Exact-token cache-aware context guard (turn start only; resets after compaction drop)
    if invocation_num == 0 and ctx_tokens > 0:
        warned: list[str] = state.setdefault("warnedBuckets", [])
        warn_toks = int(h_cfg.get("contextWarnTokens", 180000))
        crit_toks = int(h_cfg.get("contextCriticalTokens", 235000))

        # Re-arm warnings if compaction dropped context well below warn threshold
        if ctx_tokens < int(warn_toks * 0.75) and warned:
            state["warnedBuckets"] = []
            warned = state["warnedBuckets"]

        hit_note = f", cache hit {usage['lastCacheHitPct']}%" if usage["lastCacheHitPct"] is not None else ""
        label = "tokens" if usage["exact"] else "est. tokens"
        compact_cmd = "/compress" if runtime == "gemini" else "/compact"

        if ctx_tokens >= crit_toks and "ctx_critical" not in warned:
            warned.append("ctx_critical")
            if "ctx_warn" not in warned:
                warned.append("ctx_warn")
            messages.append(
                f"[agy-trim context guard] Context at {ctx_tokens:,} {label}{hit_note} (near ~240k-300k auto-compaction zone). "
                "If switching tasks or after cache cools, run `trim-handoff` for a clean chat; "
                f"if staying in the same files, `{compact_cmd}` right after your next clean `git commit`."
            )
        elif ctx_tokens >= warn_toks and "ctx_warn" not in warned:
            warned.append("ctx_warn")
            messages.append(
                f"[agy-trim context guard] Context at {ctx_tokens:,} {label}{hit_note}. "
                f"Ride the hot prompt cache while working in the same files; consider `{compact_cmd}` after a clean commit or debug loop."
            )

    return messages
