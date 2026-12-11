"""Evidence-gated verification tracker & Stop hook evaluator (v0.5).

- Zero git subprocess overhead during `PostToolUse`.
- Parses executed shell segments so `echo "pytest"` / `git commit -m "pytest"`
  never spoof verification.
- Separates test runners from linters so a passing linter (`ruff`/`eslint`)
  cannot erase a failing test suite (`pytest`/`vitest`).
- Rejects masked exit codes (`|| true`, `|| echo`, `; echo`, `! pytest`, or
  piped `| tail`/`| tee` without actual `pipefail`).
- Excludes pre-existing dirty files, dotfiles/docs, and recommends checks
  across all mutated sub-packages in polyglot monorepos.
"""

from __future__ import annotations

import os
import re
from typing import Any

from core.guardrails import (
    EDIT_TOOL_NAMES,
    SHELL_TOOL_NAMES,
    TEST_FILE_RE,
    _preprocess_shell,
    _split_shell_segments,
    _unwrap_command,
    extract_command,
    extract_path,
)

# Require explicit `pipefail` (NOT bare `set -e`, which does NOT catch pipe failures)
PIPEFAIL_RE = re.compile(r"\bset\s+(?:-[a-zA-Z]*o\s+pipefail|--pipefail)\b")
MASKED_CONSTRUCT_RE = re.compile(
    r"(?:^\s*!\s+|\|\|\s*\S+|;\s*(?:true|:|exit\s+0|echo\b|printf\b))",
    re.IGNORECASE,
)

_IGNORED_FILENAMES = {".antigravityignore", ".gitignore", ".dockerignore", "license", "license.md", "license.txt"}
_EXTRA_IGNORE_EXTS = {".yaml", ".yml", ".mdx", ".adoc"}
_VERSION_HELP_FLAGS = {"--version", "-V", "--help", "-h"}

_DIRECT_TEST_PROGS = {"pytest", "nose2", "tox", "nox", "vitest", "jest", "mocha", "ava", "tap"}
_DIRECT_LINT_PROGS = {"mypy", "pyright", "flake8", "tsc", "eslint", "oxlint"}
_NODE_PMS = {"npm", "pnpm", "yarn", "bun"}
_RUNNER_WRAPPERS = {"uv", "poetry", "npx", "pnpx", "bunx"}


class StopDecision:
    __slots__ = ("should_continue", "reason")

    def __init__(self, should_continue: bool, reason: str = "") -> None:
        self.should_continue = should_continue
        self.reason = reason


def _is_ignored_file(rel_path: str, cfg: dict[str, Any]) -> bool:
    v_cfg = cfg.get("verification", {})
    norm = rel_path.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    lower = norm.lower()
    base = os.path.basename(lower)
    if base in _IGNORED_FILENAMES:
        return True
    if lower.startswith(".github/") or "/docs/" in f"/{lower}":
        return True
    for prefix in v_cfg.get("ignorePaths", []):
        if prefix and norm.startswith(prefix):
            return True
    _, suffix = os.path.splitext(lower)
    ignore_exts = {e.lower() for e in v_cfg.get("ignoreExtensions", [])} | _EXTRA_IGNORE_EXTS
    return suffix in ignore_exts


def _classify_segment(tokens: list[str], configured: list[str] | None = None) -> str | None:
    """Return `'test'`, `'lint'`, or `None` for a single parsed shell command segment."""
    prog, args = _unwrap_command(tokens)
    if not prog:
        return None
    if args and all(a in _VERSION_HELP_FLAGS for a in args):
        return None

    # Unwrap `uv run ...`, `poetry run ...`, `npx ...`, `pnpx ...`, `bunx ...`
    if prog in ("uv", "poetry") and args and args[0] == "run" and len(args) >= 2:
        prog, args = os.path.basename(args[1]).lower(), args[2:]
    elif prog in ("npx", "pnpx", "bunx") and args:
        idx = 0
        while idx < len(args) and args[idx].startswith("-"):
            idx += 1
        if idx < len(args):
            prog, args = os.path.basename(args[idx]).lower(), args[idx + 1 :]

    if args and any(a in ("--version", "--help") for a in args[:2]):
        return None

    seg_text = " ".join([prog, *args]).strip()
    if configured:
        for c in configured:
            cs = c.strip()
            if cs and (seg_text == cs or seg_text.startswith(cs + " ")):
                return "test"

    if prog in _DIRECT_TEST_PROGS:
        return "test"
    if prog in _DIRECT_LINT_PROGS:
        return "lint"
    if prog in ("python", "python3"):
        for idx, a in enumerate(args):
            if a == "-m" and idx + 1 < len(args):
                mod = args[idx + 1].lower()
                if mod in ("pytest", "unittest", "nose2"):
                    return "test"
                if mod in ("mypy", "pyright", "ruff", "flake8"):
                    return "lint"
    if prog == "ruff" and args and args[0] in ("check", "format"):
        return "lint"
    if prog == "biome" and args and args[0] in ("check", "lint"):
        return "lint"
    if prog == "playwright" and args and args[0] == "test":
        return "test"
    if prog == "cypress" and args and args[0] == "run":
        return "test"
    if prog in _NODE_PMS and args:
        sub = args[1] if (args[0] == "run" and len(args) >= 2) else args[0]
        if sub in ("test", "test:unit", "test:e2e", "e2e"):
            return "test"
        if sub in ("typecheck", "check", "lint", "build"):
            return "lint"
    if prog == "cargo" and args:
        if args[0] == "test":
            return "test"
        if args[0] in ("check", "clippy", "build"):
            return "lint"
    if prog == "go" and args:
        if args[0] == "test":
            return "test"
        if args[0] in ("vet", "build"):
            return "lint"
    if prog in ("flutter", "dart") and args:
        if args[0] == "test":
            return "test"
        if args[0] == "analyze":
            return "lint"
    if prog == "make" and args:
        if args[0] in ("test", "verify"):
            return "test"
        if args[0] in ("check", "lint"):
            return "lint"
    if prog == "agy" and len(args) >= 2 and args[0] == "plugin" and args[1] == "validate":
        return "lint"
    return None


def _classify_verify_command(cmd: str, configured: list[str] | None = None) -> str | None:
    """Return `'test'` if any real segment runs tests, `'lint'` if only linters/checks, else `None`."""
    cleaned = cmd.strip()
    if not cleaned:
        return None
    kind: str | None = None
    for seg in _split_shell_segments(cleaned):
        seg_kind = _classify_segment(seg, configured)
        if seg_kind == "test":
            return "test"
        if seg_kind == "lint":
            kind = "lint"
    return kind


def _is_verify_command(cmd: str, configured: list[str] | None = None) -> bool:
    return _classify_verify_command(cmd, configured) is not None


def _tokenize_with_ops(cmd: str) -> list[str]:
    import shlex

    pre = _preprocess_shell(cmd)
    try:
        lex = shlex.shlex(pre, posix=True, punctuation_chars=";|&")
        lex.commenters = ""
        lex.whitespace_split = True
        return list(lex)
    except ValueError:
        return pre.split()


def _segment_sets_pipefail(seg: list[str]) -> bool:
    """Return True only when an actual parsed `set` command enables `pipefail`."""
    prog, args = _unwrap_command(seg)
    if prog != "set":
        return False
    for idx, a in enumerate(args):
        if a == "--pipefail":
            return True
        if a.startswith("-") and not a.startswith("--") and "o" in a[1:]:
            if idx + 1 < len(args) and args[idx + 1] == "pipefail":
                return True
    return False


def is_masked_verify_command(cmd: str) -> bool:
    """Return True if a verification command hides failures behind `||`, `;`, `&`, `!`, or an un-pipefailed pipe."""
    cleaned = cmd.strip()
    if not cleaned:
        return False

    tokens = _tokenize_with_ops(cleaned)
    parts: list[tuple[list[str], str]] = []
    cur: list[str] = []
    for tok in tokens:
        if tok in ("&&", "||", ";", "|", "&"):
            if cur:
                parts.append((cur, tok))
                cur = []
        else:
            cleaned_tok = tok.strip("()")
            if cleaned_tok:
                cur.append(cleaned_tok)
    if cur:
        parts.append((cur, ""))

    pipefail_active = False
    for idx, (seg, op) in enumerate(parts):
        if _segment_sets_pipefail(seg):
            pipefail_active = True
            continue
        if seg and seg[0] == "!":
            return True
        if _classify_segment(seg) is not None:
            if op in ("||", "&"):
                return True
            if op == "|" and not pipefail_active:
                return True
            if op == ";" and idx + 1 < len(parts):
                return True
    return False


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
                full = path if os.path.isabs(path) else os.path.join(cwd, path)
                rel_path = os.path.relpath(os.path.realpath(full), os.path.realpath(cwd))
                if rel_path.startswith(".."):
                    rel_path = path
            except ValueError:
                rel_path = path
        if not rel_path or not _is_ignored_file(rel_path, cfg):
            state["codeMutated"] = True
            state["turnMutated"] = True
            state["mutatedSinceVerify"] = True
            state["lastVerifyPassed"] = False
            state["lastVerifyMasked"] = False
            mutated = state.setdefault("mutatedFiles", [])
            if rel_path and rel_path not in mutated:
                mutated.append(rel_path)
        return

    if name in SHELL_TOOL_NAMES:
        cmd = extract_command(tool_args)
        if cmd:
            state["shellCommandRan"] = True
            state["turnShellRan"] = True
        configured = cfg.get("verification", {}).get("verifyCommands", [])
        kind = _classify_verify_command(cmd, configured)
        if kind is not None:
            reject_masked = cfg.get("integrityGuard", {}).get("rejectMaskedVerifyPipes", True)
            if failed:
                state["lastVerifyPassed"] = False
                state["lastVerifyFailed"] = True
                if kind == "test":
                    state["lastTestFailed"] = True
                state["lastVerifyMasked"] = False
            elif reject_masked and is_masked_verify_command(cmd):
                state["lastVerifyPassed"] = False
                state["lastVerifyMasked"] = True
                state["lastVerifyCmd"] = cmd[:160]
            else:
                if kind == "lint" and state.get("lastTestFailed", False):
                    # A passing linter/typechecker must NOT erase a failing test suite!
                    state["lastVerifyPassed"] = False
                    state["lastVerifyFailed"] = True
                    state["lastVerifyMasked"] = False
                    state["lastVerifyCmd"] = cmd[:160]
                else:
                    state["lastVerifyPassed"] = True
                    state["lastVerifyFailed"] = False
                    if kind == "test":
                        state["lastTestFailed"] = False
                    state["lastVerifyMasked"] = False
                    state["mutatedSinceVerify"] = False
                    state["lastVerifyCmd"] = cmd[:160]


def _targeted_test_hint(mutated_files: list[str], base_cmds: list[str]) -> str | None:
    import shlex

    test_files = [f for f in mutated_files if TEST_FILE_RE.search(f.replace("\\", "/"))]
    if len(test_files) != 1:
        return None
    tf = test_files[0]
    joined = " ".join(base_cmds)
    if tf.endswith(".py") and "pytest" in joined:
        return f"pytest {shlex.quote(tf)}"
    if tf.endswith((".ts", ".tsx", ".js", ".jsx")) and "vitest" in joined:
        return f"npx vitest run {shlex.quote(tf)}"
    return None


def _select_suggestions(cmds: list[str], targeted: str | None) -> list[str]:
    """Select up to 3 verification suggestions, preserving 1 command per distinct monorepo package."""
    suggestions: list[str] = []
    if targeted:
        suggestions.append(targeted)

    # Group scoped `(cd <dir> && ...)` commands by package dir so multi-package edits suggest BOTH!
    seen_pkgs: set[str] = set()
    pkg_first: list[str] = []
    rest: list[str] = []
    for c in cmds:
        if c.startswith("(cd ") and " && " in c:
            pkg = c[4 : c.index(" && ")]
            if pkg not in seen_pkgs:
                seen_pkgs.add(pkg)
                pkg_first.append(c)
            else:
                rest.append(c)
        else:
            pkg_first.append(c)

    for c in pkg_first + rest:
        if c not in suggestions:
            suggestions.append(c)
        if len(suggestions) >= (3 if len(seen_pkgs) >= 2 else 2):
            break
    return suggestions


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

    max_retries = int(v_cfg.get("maxStopRetries", 1))
    retries_used = int(state.get("stopContinueCount", 0))
    if retries_used >= max_retries:
        return StopDecision(False)
    if continuation_active and max_retries <= 1 and retries_used >= 1:
        return StopDecision(False)

    if state.get("codeMutated", False) and state.get("lastVerifyPassed") and not state.get("mutatedSinceVerify", False):
        return StopDecision(False)

    # Skip Stop gate completely on pure Q&A turns with no edits or shell runs in the current turn
    turn_active = bool(state.get("turnMutated", False) or state.get("turnShellRan", False))
    if not turn_active:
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
        # Include shell-mutated dirty files (e.g. `sed -i` / codegen) for monorepo detection
        for df in dirty:
            if df not in mutated_files:
                mutated_files.append(df)
    elif not state.get("codeMutated", False):
        return StopDecision(False)

    configured = v_cfg.get("verifyCommands", [])
    cmds = get_recommended_verify_commands(cwd, configured, mutated_files=mutated_files) if cwd else []
    if not cmds:
        return StopDecision(False)

    state["stopContinueCount"] = retries_used + 1
    state["blockedCount"] = int(state.get("blockedCount", 0)) + 1

    targeted = _targeted_test_hint(mutated_files, cmds)
    suggestions = _select_suggestions(cmds, targeted)
    cmd_hint = " or ".join(f"`{c}`" for c in suggestions)

    if state.get("lastVerifyMasked"):
        reason = (
            f"[agy-trim verification gate {retries_used + 1}/{max_retries}] "
            f"Previous verification command masked its exit code (pipe, `;`, or `||`). "
            f"Re-run {cmd_hint} directly without masking the exit status."
        )
    elif state.get("lastTestFailed"):
        reason = (
            f"[agy-trim verification gate {retries_used + 1}/{max_retries}] "
            f"Tests previously failed and have not passed since (linters alone do not clear failed tests). "
            f"Re-run {cmd_hint} and fix failures before finishing."
        )
    else:
        reason = (
            f"[agy-trim verification gate {retries_used + 1}/{max_retries}] "
            f"Code files were modified without a passing verification check. "
            f"Run {cmd_hint} and fix any failures before finishing."
        )
    state["lastBlockReason"] = reason[:200]
    return StopDecision(True, reason)
