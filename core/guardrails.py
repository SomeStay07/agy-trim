"""Deterministic safety & quota guardrails for PreToolUse / BeforeTool hooks (v0.3.1).

Uses quote-aware shell segment parsing so text inside commit messages, grep/rg
patterns, or python print statements never false-triggers destructive command
rules, while real chained attacks (`npm test && git push -f`) are still caught.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Fork bomb check (always checked raw)
FORK_BOMB_RE = re.compile(r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:")

# SQL destructive statements (checked ONLY when executable is a SQL client)
SQL_CLIENTS = {"psql", "mysql", "mariadb", "sqlite3", "duckdb", "clickhouse-client", "sqlcmd", "mongosh"}
DESTRUCTIVE_SQL_RE = re.compile(r"\b(DROP\s+DATABASE|DROP\s+TABLE|TRUNCATE\s+TABLE)\b", re.IGNORECASE)

# File-reading shell utilities checked for sensitive file paths
FILE_READ_PROGS = {"cat", "head", "tail", "less", "more", "sed", "awk", "bat"}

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

# Broad unscoped repo-wide audit phrases (excludes scoped "all files in auth/" or "this diff")
BROAD_AUDIT_RE = re.compile(
    r"\b(audit|review|scan|inspect|analyze|read)\s+(the\s+)?(entire|whole|full)\s+"
    r"(repo|repository|codebase|project)\b",
    re.IGNORECASE,
)

SHELL_TOOL_NAMES = {"run_command", "run_shell_command", "bash", "shell"}
READ_TOOL_NAMES = {"read_file", "view_file", "read_many_files", "cat"}
SUBAGENT_TOOL_NAMES = {"invoke_subagent", "subagent", "task", "swarm"}
DEFINE_SUBAGENT_TOOL_NAMES = {"define_subagent"}

_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*$")
_WRAPPER_PROGS = {"sudo", "command", "nohup", "time", "exec"}
_DANGEROUS_RM_TARGETS = {"/", "/*", "~", "~/", "$HOME", "${HOME}", "..", "../", "*"}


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


def _split_shell_segments(cmd: str) -> list[list[str]]:
    """Split a shell command line into quote-aware command token lists."""
    try:
        lex = shlex.shlex(cmd, posix=True, punctuation_chars=";|&")
        lex.whitespace_split = True
        tokens = list(lex)
    except ValueError:
        # Unbalanced quotes fallback: naive whitespace split per semicolon/newline
        return [part.split() for part in re.split(r"[;\n]+", cmd) if part.strip()]

    segments: list[list[str]] = []
    cur: list[str] = []
    for tok in tokens:
        if tok in ("&&", "||", ";", "|", "&", "\n"):
            if cur:
                segments.append(cur)
                cur = []
        else:
            cur.append(tok)
    if cur:
        segments.append(cur)
    return segments


def _unwrap_command(tokens: list[str]) -> tuple[str, list[str]]:
    """Strip leading env assignments and wrapper binaries to return (prog, args)."""
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        if _ENV_ASSIGN_RE.match(tok):
            idx += 1
            continue
        base = Path(tok).name.lower()
        if base in _WRAPPER_PROGS:
            idx += 1
            # Skip short flags passed to sudo/time like `-E` or `-u root`
            while idx < len(tokens) and tokens[idx].startswith("-"):
                idx += 1
            continue
        if base == "env":
            # `env VAR=1 cmd ...` unwraps to `cmd`; bare `env` stays `env`
            look = idx + 1
            while look < len(tokens) and (tokens[look].startswith("-") or _ENV_ASSIGN_RE.match(tokens[look])):
                look += 1
            if look < len(tokens):
                idx = look
                continue
        return base, tokens[idx + 1 :]
    return "", []


def _extract_git_subcommand(args: list[str]) -> tuple[str, list[str]]:
    """Skip leading git global flags (`-C <dir>`, `-c k=v`, `--git-dir=...`) to get subcommand."""
    idx = 0
    flags_with_val = {"-C", "-c", "--git-dir", "--work-tree", "--namespace"}
    while idx < len(args):
        a = args[idx]
        if a in flags_with_val:
            idx += 2
            continue
        if a.startswith("-"):
            idx += 1
            continue
        return a.lower(), args[idx + 1 :]
    return "", []


def _evaluate_shell_segment(
    tokens: list[str],
    *,
    block_destructive: bool,
    block_secrets: bool,
    ask_push_publish: bool,
) -> GuardrailDecision:
    prog, args = _unwrap_command(tokens)
    if not prog:
        return GuardrailDecision("allow")

    # 1. Destructive commands
    if block_destructive:
        if prog == "rm":
            has_rf = any(
                a.startswith("-") and not a.startswith("--") and ("r" in a.lower() or "f" in a.lower())
                for a in args
            ) or any(a in ("--recursive", "--force") for a in args)
            targets = [a for a in args if not a.startswith("-")]
            if has_rf and any(t in _DANGEROUS_RM_TARGETS or t.startswith("/etc") or t.startswith("/usr") for t in targets):
                return GuardrailDecision(
                    "deny",
                    "[agy-trim guardrail] Blocked destructive `rm` targeting root, home, parent, or wildcard path.",
                )

        if prog == "git":
            sub, sub_args = _extract_git_subcommand(args)
            if sub == "push":
                if any(a in ("--force", "-f", "--force-with-lease") or a.startswith("--force-with-lease=") for a in sub_args):
                    return GuardrailDecision(
                        "deny",
                        "[agy-trim guardrail] Blocked `git push --force`. Use normal push or confirm explicitly with the user.",
                    )
            elif sub == "reset":
                if "--hard" in sub_args:
                    return GuardrailDecision(
                        "deny",
                        "[agy-trim guardrail] Blocked `git reset --hard` to prevent discarding uncommitted work.",
                    )
            elif sub == "clean":
                flag_chars = "".join(a[1:] for a in sub_args if a.startswith("-") and not a.startswith("--"))
                if ("f" in flag_chars or "--force" in sub_args) and "d" in flag_chars:
                    return GuardrailDecision(
                        "deny",
                        "[agy-trim guardrail] Blocked `git clean -fd` to prevent deleting untracked files.",
                    )

        if prog in SQL_CLIENTS:
            joined = " ".join(args)
            if DESTRUCTIVE_SQL_RE.search(joined):
                return GuardrailDecision(
                    "deny",
                    "[agy-trim guardrail] Blocked destructive SQL statement (DROP/TRUNCATE).",
                )

        if prog.startswith("mkfs") or (prog == "dd" and any(a.startswith("of=/dev/") for a in args)):
            return GuardrailDecision(
                "deny",
                "[agy-trim guardrail] Blocked low-level disk overwrite command.",
            )

    # 2. Secret exposure via bare env/printenv or cat/head of secret files
    if block_secrets:
        if prog in ("env", "printenv"):
            return GuardrailDecision(
                "force_ask",
                "[agy-trim guardrail] Dumping environment variables (`env`/`printenv`) may expose secrets into context. Confirm explicitly if needed.",
            )
        if prog in FILE_READ_PROGS:
            for a in args:
                if not a.startswith("-") and _is_secret_path(a):
                    return GuardrailDecision(
                        "force_ask",
                        f"[agy-trim guardrail] Shell command accesses sensitive file `{a}`. Confirm explicitly if needed.",
                    )

    # 3. Irreversible external publish / deploy / push gates
    if ask_push_publish:
        if prog == "git":
            sub, _ = _extract_git_subcommand(args)
            if sub == "push":
                return GuardrailDecision(
                    "ask",
                    "[agy-trim guardrail] Pushing commits to a remote repository requires confirmation.",
                )
        if prog in ("npm", "pnpm", "yarn", "bun") and args and args[0] == "publish":
            return GuardrailDecision(
                "force_ask",
                "[agy-trim guardrail] Publishing a package to a registry requires confirmation.",
            )
        if (prog == "twine" and args and args[0] == "upload") or (
            prog in ("poetry", "uv", "cargo") and args and args[0] == "publish"
        ):
            return GuardrailDecision(
                "force_ask",
                "[agy-trim guardrail] Publishing a package requires confirmation.",
            )
        if (
            (prog == "terraform" and args and args[0] == "apply")
            or (prog == "kubectl" and args and args[0] in ("apply", "delete"))
            or (prog == "fly" and args and args[0] == "deploy")
            or (prog == "vercel" and "--prod" in args)
            or (prog == "railway" and args and args[0] == "up")
        ):
            return GuardrailDecision(
                "force_ask",
                "[agy-trim guardrail] Infrastructure / production deployment command requires confirmation.",
            )
        if prog == "gh" and len(args) >= 2 and args[0] == "pr" and args[1] == "merge":
            return GuardrailDecision(
                "force_ask",
                "[agy-trim guardrail] Merging a pull request requires confirmation.",
            )

    return GuardrailDecision("allow")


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

    # 2. Shell command guards (segment-aware to avoid false positives in quoted strings)
    if name in SHELL_TOOL_NAMES:
        cmd = extract_command(tool_args)
        if not cmd:
            return GuardrailDecision("allow")

        block_destructive = bool(g_cfg.get("blockDestructiveCommands", True))
        block_secrets = bool(g_cfg.get("blockSecretReads", True))
        ask_push_publish = bool(g_cfg.get("askOnPushOrPublish", True))

        if block_destructive and FORK_BOMB_RE.search(cmd):
            return GuardrailDecision("deny", "[agy-trim guardrail] Blocked fork bomb pattern.")

        # Custom user deny patterns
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

        # Evaluate each shell segment; highest severity wins (deny > force_ask > ask > allow)
        severity_rank = {"allow": 0, "ask": 1, "force_ask": 2, "deny": 3}
        best = GuardrailDecision("allow")
        for seg in _split_shell_segments(cmd):
            dec = _evaluate_shell_segment(
                seg,
                block_destructive=block_destructive,
                block_secrets=block_secrets,
                ask_push_publish=ask_push_publish,
            )
            if severity_rank[dec.decision] > severity_rank[best.decision]:
                best = dec
                if best.decision == "deny":
                    return best

        if best.decision != "allow":
            return best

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
