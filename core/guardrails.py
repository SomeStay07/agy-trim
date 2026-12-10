"""Deterministic safety & quota guardrails for PreToolUse / BeforeTool hooks.

Blocks destructive shell commands, accidental secret exposure (including bare
`env` / `printenv`), gates irreversible remote actions behind approval, and
guards against unscoped whole-repo audits & recursive `EnableSubagentTools`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Hard-deny destructive shell patterns
DESTRUCTIVE_CMD_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(r"(^|[;&|\s])rm\s+-[a-zA-Z]*[rf][a-zA-Z]*\s+(/|\~|\$HOME|\.\.|\*)(/?(\s|$|;|&))"),
        "Blocked destructive `rm` targeting root, home, parent, or wildcard path.",
    ),
    (
        re.compile(r"\bgit\s+push\b[^\n]*(\s--force\b|\s-f\b|\s--force-with-lease\b)"),
        "Blocked `git push --force`. Use normal push or confirm explicitly with the user.",
    ),
    (
        re.compile(r"\bgit\s+reset\s+--hard\b"),
        "Blocked `git reset --hard` to prevent discarding uncommitted work.",
    ),
    (
        re.compile(r"\bgit\s+clean\s+-[a-zA-Z]*f[a-zA-Z]*d"),
        "Blocked `git clean -fd` to prevent deleting untracked files.",
    ),
    (
        re.compile(r"\b(DROP\s+DATABASE|DROP\s+TABLE|TRUNCATE\s+TABLE)\b", re.IGNORECASE),
        "Blocked destructive SQL statement (DROP/TRUNCATE).",
    ),
    (
        re.compile(r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:"),
        "Blocked fork bomb pattern.",
    ),
    (
        re.compile(r"\b(mkfs|dd\s+if=.*of=/dev/)\b"),
        "Blocked low-level disk overwrite command.",
    ),
]

# Standard `ask` (respects "Always Allow" cache for routine git pushes)
ASK_CACHEABLE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(r"\bgit\s+push\b"),
        "Pushing commits to a remote repository requires confirmation.",
    ),
]

# Always prompt (`force_ask`) for irreversible public publishes & prod deploys
FORCE_ASK_CMD_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(r"\b(npm|pnpm|yarn|bun)\s+publish\b"),
        "Publishing a package to a registry requires confirmation.",
    ),
    (
        re.compile(r"\b(twine\s+upload|poetry\s+publish|uv\s+publish|cargo\s+publish)\b"),
        "Publishing a package requires confirmation.",
    ),
    (
        re.compile(r"\b(terraform\s+apply|kubectl\s+apply|kubectl\s+delete|fly\s+deploy|vercel\s+--prod|railway\s+up)\b"),
        "Infrastructure / production deployment command requires confirmation.",
    ),
    (
        re.compile(r"\bgh\s+pr\s+merge\b"),
        "Merging a pull request requires confirmation.",
    ),
]

# Bare `env` / `printenv` dump (allows `env VAR=1 cmd`, blocks bare `env` / `printenv` / `env | ...`)
BARE_ENV_DUMP_RE = re.compile(
    r"(^|[;&|]\s*)(printenv(\s+[A-Z0-9_]+)?(\s*$|\s*[;&|])|env(\s*$|\s*[;&|]))"
)

# Sensitive file names / patterns that should not be blindly read into model context
SECRET_FILE_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"(^|/)\.env(\.(?!example$|sample$|template$)[^/]+)?$", re.IGNORECASE),
    re.compile(r"(^|/)(id_rsa|id_ed25519|id_ecdsa)(\.pem)?$", re.IGNORECASE),
    re.compile(r"\.(pem|key|p12|pfx|jks|keystore)$", re.IGNORECASE),
    re.compile(r"(^|/)\.npmrc$", re.IGNORECASE),
    re.compile(r"(^|/)\.pypirc$", re.IGNORECASE),
    re.compile(r"(^|/)credentials\.json$", re.IGNORECASE),
    re.compile(r"(^|/)secrets?\.(ya?ml|json|toml)$", re.IGNORECASE),
]

# Broad unscoped repo-wide audit phrases (explicitly excludes scoped phrases like "all files in auth/" or "this diff")
BROAD_AUDIT_RE = re.compile(
    r"\b(audit|review|scan|inspect|analyze|read)\s+(the\s+)?(entire|whole|full)\s+"
    r"(repo|repository|codebase|project)\b",
    re.IGNORECASE,
)

SHELL_TOOL_NAMES = {"run_command", "run_shell_command", "bash", "shell"}
READ_TOOL_NAMES = {"read_file", "view_file", "read_many_files", "cat"}
SUBAGENT_TOOL_NAMES = {"invoke_subagent", "subagent", "task", "swarm"}
DEFINE_SUBAGENT_TOOL_NAMES = {"define_subagent"}


@dataclass(frozen=True)
class GuardrailDecision:
    decision: str  # "allow" | "deny" | "ask" | "force_ask"
    reason: str = ""


def extract_command(tool_args: dict[str, Any]) -> str:
    for key in ("CommandLine", "command", "cmd", "script"):
        val = tool_args.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def extract_path(tool_args: dict[str, Any]) -> str:
    for key in ("Path", "path", "file_path", "TargetFile", "AbsolutePath"):
        val = tool_args.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _is_secret_path(path_str: str) -> bool:
    normalized = path_str.replace("\\", "/")
    return any(pat.search(normalized) for pat in SECRET_FILE_PATTERNS)


def _is_expensive_model_tier(subagent_model: str, parent_model: str) -> bool:
    m = (subagent_model or "").strip().lower()
    if m in ("flash_lite", "flash"):
        return False
    if m == "pro":
        return True
    pm = (parent_model or "").strip().lower()
    if pm in ("", "auto"):
        return True
    return any(tok in pm for tok in ("pro", "opus", "neon", "ultra", "high"))


def evaluate_guardrails(
    tool_name: str,
    tool_args: dict[str, Any],
    cfg: dict[str, Any],
    parent_model: str = "",
) -> GuardrailDecision:
    g_cfg = cfg.get("guardrails", {})
    s_cfg = cfg.get("subagentGuard", {})
    name = (tool_name or "").lower()

    # 0a. Recursive subagent tool definition guard (prevents /boost grandchild deadlocks)
    if name in DEFINE_SUBAGENT_TOOL_NAMES and s_cfg.get("enabled", True) and s_cfg.get("blockEnableSubagentTools", True):
        if bool(tool_args.get("EnableSubagentTools")):
            return GuardrailDecision(
                "force_ask",
                (
                    "[agy-trim subagent guard] Defining a subagent with `EnableSubagentTools=true` "
                    "can trigger recursive subagent deadlocks (child spawning grandchild). Confirm explicitly if needed."
                ),
            )

    # 0b. Subagent expensive broad-audit guard
    if name in SUBAGENT_TOOL_NAMES and s_cfg.get("enabled", True) and s_cfg.get("blockBroadProAudit", True):
        prompt = str(tool_args.get("Prompt") or tool_args.get("prompt") or tool_args.get("brief") or "")
        sub_model = str(tool_args.get("Model") or tool_args.get("model") or "")
        if prompt and BROAD_AUDIT_RE.search(prompt) and _is_expensive_model_tier(sub_model, parent_model):
            return GuardrailDecision(
                "force_ask",
                (
                    "[agy-trim subagent guard] Unscoped whole-repo audit requested on an expensive/auto model tier "
                    f"(Model={sub_model or 'inherit'}). Scope the prompt to specific directories/git diff, "
                    "or set Model='flash_lite'/'flash' for discovery first to protect quota."
                ),
            )

    if not g_cfg.get("enabled", True):
        return GuardrailDecision("allow")

    # 1. Secret file read guard
    if name in READ_TOOL_NAMES and g_cfg.get("blockSecretReads", True):
        path_str = extract_path(tool_args)
        if path_str and _is_secret_path(path_str):
            base = Path(path_str).name
            return GuardrailDecision(
                "force_ask",
                f"[agy-trim guardrail] Reading sensitive file `{base}` may expose secrets into context. Confirm explicitly if needed.",
            )

    # 2. Shell command guards
    if name in SHELL_TOOL_NAMES:
        cmd = extract_command(tool_args)
        if not cmd:
            return GuardrailDecision("allow")

        if g_cfg.get("blockDestructiveCommands", True):
            for pat, reason in DESTRUCTIVE_CMD_PATTERNS:
                if pat.search(cmd):
                    return GuardrailDecision("deny", f"[agy-trim guardrail] {reason}")

        for raw_pat in g_cfg.get("extraDenyPatterns", []):
            if isinstance(raw_pat, str) and raw_pat:
                try:
                    if re.search(raw_pat, cmd):
                        return GuardrailDecision(
                            "deny",
                            f"[agy-trim guardrail] Command matched custom deny pattern `{raw_pat}`.",
                        )
                except re.error:
                    pass

        if g_cfg.get("blockSecretReads", True):
            # Catch bare `env` / `printenv` dumping all tokens
            if BARE_ENV_DUMP_RE.search(cmd):
                return GuardrailDecision(
                    "force_ask",
                    "[agy-trim guardrail] Dumping environment variables (`env`/`printenv`) may expose secrets into context. Confirm explicitly if needed.",
                )
            # Catch `cat .env`, `head id_rsa`, etc. (avoid false-tripping `env VAR=1 pytest`)
            if re.search(r"\b(cat|head|tail|less|more|sed|awk)\b", cmd):
                for tok in re.split(r"[\s;|&<>\"']+", cmd):
                    if tok and _is_secret_path(tok):
                        return GuardrailDecision(
                            "force_ask",
                            f"[agy-trim guardrail] Shell command accesses sensitive file `{tok}`. Confirm explicitly if needed.",
                        )

        if g_cfg.get("askOnPushOrPublish", True):
            for pat, reason in FORCE_ASK_CMD_PATTERNS:
                if pat.search(cmd):
                    return GuardrailDecision("force_ask", f"[agy-trim guardrail] {reason}")
            for pat, reason in ASK_CACHEABLE_PATTERNS:
                if pat.search(cmd):
                    return GuardrailDecision("ask", f"[agy-trim guardrail] {reason}")

        for raw_pat in g_cfg.get("extraAskPatterns", []):
            if isinstance(raw_pat, str) and raw_pat:
                try:
                    if re.search(raw_pat, cmd):
                        return GuardrailDecision(
                            "force_ask",
                            f"[agy-trim guardrail] Command matched custom ask pattern `{raw_pat}`.",
                        )
                except re.error:
                    pass

    return GuardrailDecision("allow")
