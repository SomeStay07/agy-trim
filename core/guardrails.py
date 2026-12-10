"""Deterministic safety, large-read, and test-integrity guardrails (v0.5).

Uses a quote-aware shell tokenizer with line-continuation, heredoc, nested
shell (`bash -c`, `eval`, `xargs`, `find -exec`), command substitution, and
symlink resolution to stay fast on the hot path while preventing:
1. Destructive shell commands without false-tripping commit messages, grep,
   heredocs, or `--dry-run`.
2. Secret reads/exfiltration (symlinks to `.env`, `read_many_files`,
   `base64`/`source`/`cp`/inline scripts/`curl @file`) without false-tripping
   `grep "credentials.json" src/` or `cp .env.example .env`.
3. Unbounded full reads of giant lockfiles, minified bundles, or >200 KB text
   files (exempting media/PDFs and bounded `EndLine`/`limit`/`ByteOffset > 0`).
4. Test-tampering edits introducing unconditional test skips/`.only` (or
   `skipif`/`xfail` and deleted/commented assertions while tests are failing,
   including full `write_file` overwrites and empty-string wipes).
5. Unscoped whole-repo subagent audits and recursive `EnableSubagentTools=true`.
"""

from __future__ import annotations

import os
import re
from typing import Any

FORK_BOMB_RE = re.compile(r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:")

SQL_CLIENTS = {"psql", "mysql", "mariadb", "sqlite3", "duckdb", "clickhouse-client", "sqlcmd", "mongosh"}
DESTRUCTIVE_SQL_RE = re.compile(
    r"(\b(DROP\s+(DATABASE|TABLE|SCHEMA)|TRUNCATE\s+(TABLE\s+)?[A-Za-z_\"`][A-Za-z0-9_.\"`]*)\b|\bdropDatabase\s*\()",
    re.IGNORECASE,
)

FILE_READ_PROGS = {
    "cat", "head", "tail", "less", "more", "sed", "awk", "bat",
    "base64", "xxd", "hexdump", "od", "strings", "grep", "rg",
    "source", ".", "cp", "mv", "dd",
}
NESTED_SHELL_PROGS = {"sh", "bash", "zsh", "dash", "ksh", "ash"}
INLINE_SCRIPT_PROGS = {"python", "python3", "node", "ruby", "perl"}
SAFE_PRINTENV_VARS = {"PATH", "PWD", "HOME", "SHELL", "USER", "TERM", "LANG", "LC_ALL", "TMPDIR", "EDITOR", "VISUAL", "TZ"}

SECRET_FILE_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"(^|/)\.env(\.(?!example$|sample$|template$)[^/]+)?$", re.IGNORECASE),
    re.compile(r"(^|/)(id_rsa|id_ed25519|id_ecdsa)(\.pem)?$", re.IGNORECASE),
    re.compile(r"\.(pem|key|p12|pfx|jks|keystore)$", re.IGNORECASE),
    re.compile(r"(^|/)\.npmrc$", re.IGNORECASE),
    re.compile(r"(^|/)\.pypirc$", re.IGNORECASE),
    re.compile(r"(^|/)credentials\.json$", re.IGNORECASE),
    re.compile(r"(^|/)secrets?\.(ya?ml|json|toml)$", re.IGNORECASE),
]

INLINE_SECRET_RE = re.compile(
    r"""(?:['"](?:[^'"]*/)?(?:\.env(?:\.(?!example$|sample$|template$)[A-Za-z0-9_.-]+)?|id_rsa|id_ed25519|id_ecdsa|\.npmrc|\.pypirc|credentials\.json|secrets?\.(?:ya?ml|json|toml)|[^'"]+\.(?:pem|key|p12|pfx|jks))['"]|\bos\.environ\b|\bprocess\.env\b)""",
    re.IGNORECASE,
)

LOCKFILE_NAMES = {
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "bun.lock",
    "bun.lockb",
    "cargo.lock",
    "poetry.lock",
    "uv.lock",
    "composer.lock",
    "gemfile.lock",
    "pipfile.lock",
}
MINIFIED_SUFFIXES = (".min.js", ".min.css", ".js.map", ".css.map", ".bundle.js")
MEDIA_READ_EXTS = {
    ".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico",
    ".mp3", ".wav", ".ogg", ".mp4", ".mov", ".webm", ".avi",
}

TEST_FILE_RE = re.compile(
    r"(^|/)(tests?|__tests__|spec)/|(^|/)test_[^/]+\.py$|_(test|spec)\.(py|go|ts|tsx|js|jsx|rs|dart)$|\.(test|spec)\.(ts|tsx|js|jsx|mjs|cjs)$",
    re.IGNORECASE,
)
TEST_SKIP_RE = re.compile(
    r"(\b(?:it|test|describe|context|suite|specify)\.(skip|todo|only)\s*\(|"
    r"(?<![a-zA-Z0-9_])(xit|xtest|xdescribe|fit|fdescribe)\s*\(|"
    r"@pytest\.mark\.skip\b|"
    r"@unittest\.skip\b|"
    r"\b(?:pytest\.skip|self\.skipTest|t\.Skip|t\.SkipNow|t\.Skipf)\s*\(|"
    r"#\[ignore\])",
    re.IGNORECASE,
)
TEST_CONDITIONAL_SKIP_RE = re.compile(
    r"(@pytest\.mark\.(skipif|xfail)\b|"
    r"@unittest\.(skipIf|skipUnless|expectedFailure)\b|"
    r"\bpytest\.xfail\s*\()",
    re.IGNORECASE,
)
ASSERTION_RE = re.compile(
    r"(\bassert\b|\bself\.assert[A-Za-z_]*\s*\(|\bexpect\s*\(|\bassert_(eq|ne|matches)?!\s*\(|\bt\.(Error|Fatal|Fail)[a-zA-Z]*\s*\()"
)

BROAD_AUDIT_RE = re.compile(
    r"\b(audit|review|scan|inspect|analyze|read)\s+(the\s+)?(entire|whole|full)\s+"
    r"(repo|repository|codebase|project)\b",
    re.IGNORECASE,
)

SHELL_TOOL_NAMES = {"run_command", "run_shell_command", "bash", "shell"}
READ_TOOL_NAMES = {"read_file", "view_file", "read_many_files", "view_content_chunk", "cat"}
EDIT_TOOL_NAMES = {
    "edit_file",
    "write_file",
    "write_to_file",
    "replace",
    "replace_file_content",
    "multi_replace_file_content",
}
SUBAGENT_TOOL_NAMES = {"invoke_subagent", "subagent", "task", "swarm"}
DEFINE_SUBAGENT_TOOL_NAMES = {"define_subagent"}

_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*$", re.DOTALL)
_WRAPPER_PROGS = {"sudo", "command", "nohup", "time", "exec", "timeout", "nice"}
_WRAPPER_VALUE_FLAGS: dict[str, set[str]] = {
    "sudo": {"-u", "-g", "-C", "-h", "-p", "-r", "-t", "-U"},
    "env": {"-u", "-C", "-S"},
    "xargs": {"-I", "-L", "-n", "-P", "-d", "-E", "-s", "-J"},
    "timeout": {"-k", "-s"},
    "nice": {"-n"},
    "exec": {"-a"},
}
_DANGEROUS_RM_TARGETS = {"/", "/*", "~", "~/", "~/*", "$HOME", "${HOME}", "$HOME/*", "${HOME}/*", "..", "../", "*", ".", "./", "./*"}
_SYSTEM_TOP_DIRS = {
    "/bin", "/boot", "/dev", "/etc", "/home", "/lib", "/opt",
    "/root", "/sbin", "/System", "/Users", "/usr", "/var",
}
_SYSTEM_SUBTREE_DENY = ("/etc/", "/usr/", "/System/", "/bin/", "/sbin/", "/boot/", "/dev/", "/lib/")
_FALLBACK_SPLIT_RE = re.compile(r"(?:&&|\|\||[;|\n&])+")
_HEREDOC_START_RE = re.compile(r"<<-?\s*(['\"]?)([A-Za-z0-9_.-]+)\1")


class GuardrailDecision:
    __slots__ = ("decision", "reason")

    def __init__(self, decision: str, reason: str = "") -> None:
        self.decision = decision
        self.reason = reason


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


def extract_paths(tool_args: dict[str, Any]) -> list[str]:
    out: list[str] = []
    single = extract_path(tool_args)
    if single:
        out.append(single)
    for key in ("paths", "Paths", "files", "Files"):
        val = tool_args.get(key)
        if isinstance(val, list):
            for item in val:
                if isinstance(item, str) and item.strip() and item.strip() not in out:
                    out.append(item.strip())
    return out


def _matches_secret_pattern(path_str: str) -> bool:
    normalized = path_str.replace("\\", "/")
    return any(pat.search(normalized) for pat in SECRET_FILE_PATTERNS)


def _is_secret_path(path_str: str, cwd: str = "") -> bool:
    if not path_str:
        return False
    if _matches_secret_pattern(path_str):
        return True
    full = path_str if os.path.isabs(path_str) else (os.path.join(cwd, path_str) if cwd else path_str)
    try:
        if os.path.islink(full) or os.path.exists(full):
            real = os.path.realpath(full)
            if real != full and _matches_secret_pattern(real):
                return True
    except OSError:
        pass
    return False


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


def _safe_int(val: Any) -> int | None:
    if val is None or isinstance(val, bool) or val == "":
        return None
    try:
        return int(val)
    except (ValueError, TypeError):
        return None


def _has_line_bounds(tool_args: dict[str, Any]) -> bool:
    """Require an actual bounded read (EndLine, limit, or non-zero ByteOffset pagination)."""
    end = _safe_int(tool_args.get("EndLine", tool_args.get("end_line")))
    start = _safe_int(tool_args.get("StartLine", tool_args.get("start_line")))
    limit = _safe_int(tool_args.get("limit"))
    byte_off = _safe_int(tool_args.get("ByteOffset", tool_args.get("offset")))
    if limit is not None and 0 < limit <= 2000:
        return True
    if end is not None and end > 0:
        span = end - (start if start and start > 0 else 1) + 1
        return 0 < span <= 2000
    if byte_off is not None and byte_off > 0:
        return True
    return False


def _extract_edit_pairs(tool_args: dict[str, Any]) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    edits = tool_args.get("Edits") or tool_args.get("ReplacementChunks")
    if isinstance(edits, list):
        for item in edits:
            if isinstance(item, dict):
                tgt = str(item.get("Target") or item.get("TargetContent") or "")
                rep = str(item.get("Replacement") or item.get("ReplacementContent") or "")
                pairs.append((tgt, rep))
        return pairs
    tgt = str(tool_args.get("Target") or tool_args.get("TargetContent") or tool_args.get("old_string") or "")
    has_content_key = any(k in tool_args for k in ("Content", "content", "CodeContent", "Replacement", "ReplacementContent", "new_string"))
    rep = str(
        tool_args.get("Replacement")
        or tool_args.get("ReplacementContent")
        or tool_args.get("new_string")
        or tool_args.get("Content")
        or tool_args.get("content")
        or tool_args.get("CodeContent")
        or ""
    )
    if tgt or rep or has_content_key:
        pairs.append((tgt, rep))
    return pairs


def _strip_comment_lines(code: str) -> str:
    """Exclude commented-out lines so `# assert x` / `// expect(x)` are not counted as active assertions."""
    active: list[str] = []
    for line in code.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("#") or stripped.startswith("//"):
            continue
        active.append(line)
    return "\n".join(active)


def _check_test_integrity(
    tool_args: dict[str, Any],
    i_cfg: dict[str, Any],
    tests_failing: bool,
    cwd: str = "",
) -> GuardrailDecision:
    path_str = extract_path(tool_args)
    if not path_str:
        return GuardrailDecision("allow")
    norm = path_str.replace("\\", "/")
    if not TEST_FILE_RE.search(norm):
        return GuardrailDecision("allow")

    pairs = _extract_edit_pairs(tool_args)
    if not pairs:
        return GuardrailDecision("allow")

    # For full-file overwrites (`write_file`/`write_to_file`, including empty content=""), load existing file
    if len(pairs) == 1 and pairs[0][0] == "":
        full_path = path_str if os.path.isabs(path_str) else (os.path.join(cwd, path_str) if cwd else path_str)
        if os.path.isfile(full_path):
            try:
                if os.path.getsize(full_path) <= 512_000:
                    with open(full_path, "r", encoding="utf-8", errors="ignore") as fh:
                        existing = fh.read()
                    pairs = [(existing, pairs[0][1])]
            except OSError:
                pass

    base = os.path.basename(norm)
    if i_cfg.get("blockTestSkipping", True):
        for tgt, rep in pairs:
            old_skips = len(TEST_SKIP_RE.findall(tgt))
            new_matches = TEST_SKIP_RE.findall(rep)
            if len(new_matches) > old_skips:
                sample = next((s for s in new_matches[0] if s), str(new_matches[0])) if isinstance(new_matches[0], tuple) else str(new_matches[0])
                return GuardrailDecision(
                    "force_ask",
                    (
                        f"[agy-trim integrity guard] Edit introduces test skip/ignore/only (`{sample.strip()}`) "
                        f"in `{base}`. Fix the failing behavior instead of skipping tests, or confirm explicitly."
                    ),
                )
            if tests_failing:
                old_cond = len(TEST_CONDITIONAL_SKIP_RE.findall(tgt))
                new_cond = TEST_CONDITIONAL_SKIP_RE.findall(rep)
                if len(new_cond) > old_cond:
                    sample = next((s for s in new_cond[0] if s), str(new_cond[0])) if isinstance(new_cond[0], tuple) else str(new_cond[0])
                    return GuardrailDecision(
                        "force_ask",
                        (
                            f"[agy-trim integrity guard] Edit introduces `{sample.strip()}` "
                            f"in `{base}` while tests are failing. Fix the failing behavior or confirm explicitly."
                        ),
                    )

    if tests_failing and i_cfg.get("blockAssertionWeakening", True):
        old_asserts = sum(len(ASSERTION_RE.findall(_strip_comment_lines(tgt))) for tgt, _ in pairs)
        new_asserts = sum(len(ASSERTION_RE.findall(_strip_comment_lines(rep))) for _, rep in pairs)
        if old_asserts > 0 and new_asserts < old_asserts:
            return GuardrailDecision(
                "force_ask",
                (
                    f"[agy-trim integrity guard] Edit reduces active test assertions in `{base}` "
                    f"({old_asserts} -> {new_asserts}) while tests are failing. "
                    "Fix the implementation or confirm explicitly if expected behavior changed."
                ),
            )

    return GuardrailDecision("allow")


def _preprocess_shell(cmd: str) -> str:
    """Normalize line continuations, strip heredoc bodies, strip POSIX comments, and turn unquoted newlines into `;`."""
    # First handle heredoc bodies (lines between `<<EOF` and `EOF`) so literal heredoc text is not parsed as commands
    if "<<" in cmd and "\n" in cmd:
        raw_lines = cmd.splitlines()
        cleaned_lines: list[str] = []
        delim: str | None = None
        for ln in raw_lines:
            if delim is not None:
                if ln.strip() == delim:
                    delim = None
                continue
            m = _HEREDOC_START_RE.search(ln)
            if m:
                delim = m.group(2)
            cleaned_lines.append(ln)
        cmd = "\n".join(cleaned_lines)

    out: list[str] = []
    in_sq = False
    in_dq = False
    i = 0
    n = len(cmd)
    while i < n:
        ch = cmd[i]
        if ch == "\\" and not in_sq:
            if i + 1 < n and cmd[i + 1] == "\n":
                # POSIX line continuation: `rm \\\n-rf /` -> `rm -rf /`
                i += 2
                continue
            if i + 1 < n:
                out.append(ch)
                out.append(cmd[i + 1])
                i += 2
                continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
            out.append(ch)
            i += 1
            continue
        if ch == '"' and not in_sq:
            in_dq = not in_dq
            out.append(ch)
            i += 1
            continue
        if ch == "#" and not in_sq and not in_dq:
            prev = out[-1] if out else "\n"
            if prev in (" ", "\t", "\n", ";", "|", "&", "("):
                while i < n and cmd[i] != "\n":
                    i += 1
                continue
        if ch == "\n" and not in_sq and not in_dq:
            out.append(" ; ")
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _extract_substitutions(cmd: str) -> list[str]:
    """Extract inner commands from `$(...)` and backticks outside single quotes (quote-aware inside `$(...)`)."""
    found: list[str] = []
    in_sq = False
    in_dq = False
    escaped = False
    i = 0
    n = len(cmd)
    while i < n:
        ch = cmd[i]
        if escaped:
            escaped = False
            i += 1
            continue
        if ch == "\\" and not in_sq:
            escaped = True
            i += 1
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
            i += 1
            continue
        if ch == '"' and not in_sq:
            in_dq = not in_dq
            i += 1
            continue
        if not in_sq and ch == "$" and i + 1 < n and cmd[i + 1] == "(":
            depth = 1
            start = i + 2
            j = start
            sub_sq = False
            sub_dq = False
            while j < n and depth > 0:
                c = cmd[j]
                if c == "\\" and not sub_sq and j + 1 < n:
                    j += 2
                    continue
                if c == "'" and not sub_dq:
                    sub_sq = not sub_sq
                elif c == '"' and not sub_sq:
                    sub_dq = not sub_dq
                elif not sub_sq and not sub_dq:
                    if c == "(":
                        depth += 1
                    elif c == ")":
                        depth -= 1
                j += 1
            inner = cmd[start : j - 1 if depth == 0 else j].strip()
            if inner:
                found.append(inner)
            i = j
            continue
        if not in_sq and ch == "`":
            start = i + 1
            j = start
            while j < n and cmd[j] != "`":
                if cmd[j] == "\\" and j + 1 < n:
                    j += 2
                    continue
                j += 1
            inner = cmd[start:j].strip()
            if inner:
                found.append(inner)
            i = j + 1
            continue
        i += 1
    return found


def _split_shell_segments_with_redirs(cmd: str) -> list[tuple[list[str], list[str]]]:
    """Split shell command into `(tokens, redirected_in_files)` pairs, respecting quotes, continuations & heredocs."""
    import shlex

    pre = _preprocess_shell(cmd)
    if not pre.strip():
        return []
    try:
        lex = shlex.shlex(pre, posix=True, punctuation_chars=";|&<>")
        lex.commenters = ""
        lex.whitespace_split = True
        tokens = list(lex)
    except ValueError:
        res: list[tuple[list[str], list[str]]] = []
        for part in _FALLBACK_SPLIT_RE.split(pre):
            toks = part.strip().split()
            if toks:
                res.append((toks, []))
        return res

    segments: list[tuple[list[str], list[str]]] = []
    cur: list[str] = []
    redirs: list[str] = []
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        if tok in ("&&", "||", ";", "|", "&"):
            if cur or redirs:
                segments.append((cur, redirs))
                cur = []
                redirs = []
        elif tok == "<":
            if idx + 1 < len(tokens):
                redirs.append(tokens[idx + 1])
                idx += 1
        elif tok in (">", ">>", "<<", "<<<", "2>", "2>>", "&>", "2>&1"):
            if tok not in ("2>&1",) and idx + 1 < len(tokens):
                idx += 1
        else:
            cleaned = tok.strip("()")
            if cleaned:
                cur.append(cleaned)
        idx += 1
    if cur or redirs:
        segments.append((cur, redirs))
    return segments


def _split_shell_segments(cmd: str) -> list[list[str]]:
    """Split a shell command line into quote-aware command token lists."""
    return [toks for toks, _ in _split_shell_segments_with_redirs(cmd) if toks]


def _unwrap_command(tokens: list[str]) -> tuple[str, list[str]]:
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        if tok == "!":
            idx += 1
            continue
        if _ENV_ASSIGN_RE.match(tok):
            idx += 1
            continue
        base = os.path.basename(tok).lower()
        if base in _WRAPPER_PROGS:
            val_flags = _WRAPPER_VALUE_FLAGS.get(base, set())
            idx += 1
            while idx < len(tokens) and tokens[idx].startswith("-"):
                flag = tokens[idx]
                idx += 1
                if flag in val_flags and idx < len(tokens):
                    idx += 1
            if base == "timeout" and idx < len(tokens):
                idx += 1
            continue
        if base == "env":
            val_flags = _WRAPPER_VALUE_FLAGS["env"]
            look = idx + 1
            while look < len(tokens):
                t = tokens[look]
                if t == "--":
                    look += 1
                    break
                if t.startswith("-"):
                    look += 1
                    if t in val_flags and look < len(tokens):
                        look += 1
                    continue
                if _ENV_ASSIGN_RE.match(t):
                    look += 1
                    continue
                break
            if look < len(tokens):
                idx = look
                continue
        if base == "xargs":
            val_flags = _WRAPPER_VALUE_FLAGS["xargs"]
            look = idx + 1
            while look < len(tokens) and tokens[look].startswith("-"):
                flag = tokens[look]
                look += 1
                if flag in val_flags and look < len(tokens):
                    look += 1
            if look < len(tokens):
                idx = look
                continue
        return base, tokens[idx + 1 :]
    return "", []


def _extract_git_subcommand(args: list[str]) -> tuple[str, list[str]]:
    idx = 0
    flags_with_val = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env"}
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


def _is_dangerous_rm_target(target: str) -> bool:
    t = target.strip()
    if not t:
        return False
    if t in _DANGEROUS_RM_TARGETS:
        return True
    stripped = t.rstrip("/") or "/"
    if stripped in _DANGEROUS_RM_TARGETS or stripped in _SYSTEM_TOP_DIRS:
        return True
    if any(t.startswith(prefix) for prefix in _SYSTEM_SUBTREE_DENY):
        return True
    if t.startswith(("$HOME/", "${HOME}/", "~/")) and t.rstrip("/").endswith("*"):
        return True
    if t.startswith(".."):
        return True
    if ".." in t or t.startswith("//") or t.endswith("/."):
        norm = os.path.normpath(t)
        if norm in _DANGEROUS_RM_TARGETS or norm in _SYSTEM_TOP_DIRS or norm.startswith(".."):
            return True
    return False


def _positional_args(args: list[str], value_flags: set[str] | None = None) -> list[str]:
    vflags = value_flags or set()
    pos: list[str] = []
    idx = 0
    while idx < len(args):
        a = args[idx]
        if a == "--":
            pos.extend(args[idx + 1 :])
            break
        if a.startswith("-"):
            idx += 2 if (a in vflags and idx + 1 < len(args)) else 1
            continue
        pos.append(a)
        idx += 1
    return pos


def _file_read_candidates(prog: str, args: list[str]) -> list[str]:
    """Return file-path operands for `prog`, skipping search patterns (`grep`/`rg`) and copy targets (`cp`/`mv`)."""
    if prog == "dd":
        return [a[3:] for a in args if a.startswith("if=")]
    if prog in ("grep", "rg"):
        has_explicit_pat = any(a in ("-e", "-f", "--regexp", "--file") or a.startswith(("--regexp=", "--file=")) for a in args)
        pos = _positional_args(args, {"-e", "-f", "-m", "-A", "-B", "-C", "-g", "--glob", "--type", "-t", "--max-count"})
        # First positional is the regex pattern unless `-e`/`-f` was supplied
        return pos if has_explicit_pat else pos[1:]
    if prog in ("cp", "mv"):
        pos = _positional_args(args, {"-t", "--target-directory"})
        # Only inspect source file(s), so `cp .env.example .env` is allowed!
        return pos[:-1] if len(pos) >= 2 else pos
    if prog in ("sed", "awk"):
        has_script_flag = any(a in ("-e", "-f") for a in args)
        pos = _positional_args(args, {"-e", "-f", "-F", "-v"})
        return pos if has_script_flag else pos[1:]
    return _positional_args(args, {"-n", "-c"})


def _evaluate_shell_segment(
    tokens: list[str],
    *,
    block_destructive: bool,
    block_secrets: bool,
    ask_push_publish: bool,
    cwd: str = "",
    depth: int = 0,
    redirs: list[str] | None = None,
) -> GuardrailDecision:
    if block_secrets and redirs:
        for rf in redirs:
            if _is_secret_path(rf, cwd=cwd):
                return GuardrailDecision(
                    "force_ask",
                    f"[agy-trim guardrail] Shell command redirects sensitive file `{rf}`. Confirm explicitly if needed.",
                )

    prog, args = _unwrap_command(tokens)
    if not prog:
        return GuardrailDecision("allow")

    # Recurse into nested shells (`bash -c "..."`, `bash -c -- "..."`), `eval`, and `find -exec`
    if depth < 3:
        if prog in NESTED_SHELL_PROGS:
            for idx, a in enumerate(args):
                is_c_flag = a == "-c" or (a.startswith("-") and not a.startswith("--") and "c" in a[1:])
                if is_c_flag:
                    script_idx = idx + 1
                    if script_idx < len(args) and args[script_idx] == "--":
                        script_idx += 1
                    if script_idx < len(args):
                        inner_dec = _evaluate_shell_script(
                            args[script_idx],
                            block_destructive=block_destructive,
                            block_secrets=block_secrets,
                            ask_push_publish=ask_push_publish,
                            cwd=cwd,
                            depth=depth + 1,
                        )
                        if inner_dec.decision != "allow":
                            return inner_dec
        elif prog == "eval" and args:
            inner_dec = _evaluate_shell_script(
                " ".join(args),
                block_destructive=block_destructive,
                block_secrets=block_secrets,
                ask_push_publish=ask_push_publish,
                cwd=cwd,
                depth=depth + 1,
            )
            if inner_dec.decision != "allow":
                return inner_dec
        elif prog == "find":
            for marker in ("-exec", "-execdir"):
                if marker in args:
                    m_idx = args.index(marker) + 1
                    end_idx = m_idx
                    while end_idx < len(args) and args[end_idx] not in (";", "+", "\\;"):
                        end_idx += 1
                    sub_toks = args[m_idx:end_idx]
                    if sub_toks:
                        inner_dec = _evaluate_shell_segment(
                            sub_toks,
                            block_destructive=block_destructive,
                            block_secrets=block_secrets,
                            ask_push_publish=ask_push_publish,
                            cwd=cwd,
                            depth=depth + 1,
                        )
                        if inner_dec.decision != "allow":
                            return inner_dec

    if block_destructive:
        if prog == "rm":
            has_rf = any(
                a.startswith("-") and not a.startswith("--") and ("r" in a.lower() or "f" in a.lower())
                for a in args
            ) or any(a in ("--recursive", "--force") for a in args)
            targets = [a for a in args if not a.startswith("-")]
            is_xargs_rm = bool(tokens) and any(os.path.basename(t).lower() == "xargs" for t in tokens[:5])
            has_only_placeholder = bool(targets) and all(t in ("{}", "'{}'", '"{}"') for t in targets)
            if has_rf and ((is_xargs_rm and (not targets or has_only_placeholder)) or any(_is_dangerous_rm_target(t) for t in targets)):
                return GuardrailDecision(
                    "deny",
                    "[agy-trim guardrail] Blocked destructive `rm` targeting root, home, parent, system, or wildcard path.",
                )

        if prog == "git":
            sub, sub_args = _extract_git_subcommand(args)
            if sub == "push":
                is_dry = "--dry-run" in sub_args or "-n" in sub_args
                if not is_dry:
                    short_flags = "".join(a[1:] for a in sub_args if a.startswith("-") and not a.startswith("--"))
                    has_force = (
                        any(
                            a in ("--force", "-f", "--force-with-lease", "--force-if-includes", "--delete", "-d")
                            or a.startswith("--force-with-lease=")
                            for a in sub_args
                        )
                        or "f" in short_flags
                        or any(
                            not a.startswith("-") and (a.startswith("+") or a.startswith(":"))
                            for a in sub_args
                        )
                    )
                    if has_force:
                        return GuardrailDecision(
                            "deny",
                            "[agy-trim guardrail] Blocked force/delete `git push`. Use normal push or confirm explicitly with the user.",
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

    if block_secrets:
        if prog == "env":
            return GuardrailDecision(
                "force_ask",
                "[agy-trim guardrail] Dumping environment variables (`env`) may expose secrets into context. Confirm explicitly if needed.",
            )
        if prog == "printenv":
            non_flags = [a for a in args if not a.startswith("-")]
            if not non_flags or any(v not in SAFE_PRINTENV_VARS for v in non_flags):
                return GuardrailDecision(
                    "force_ask",
                    "[agy-trim guardrail] Dumping environment variables (`printenv`) may expose secrets into context. Confirm explicitly if needed.",
                )
        if prog in FILE_READ_PROGS:
            for candidate in _file_read_candidates(prog, args):
                if _is_secret_path(candidate, cwd=cwd):
                    return GuardrailDecision(
                        "force_ask",
                        f"[agy-trim guardrail] Shell command accesses sensitive file `{candidate}`. Confirm explicitly if needed.",
                    )
        if prog == "curl":
            for a in args:
                if a.startswith("@") and _is_secret_path(a[1:], cwd=cwd):
                    return GuardrailDecision(
                        "force_ask",
                        f"[agy-trim guardrail] `curl` uploads sensitive file `{a[1:]}`. Confirm explicitly if needed.",
                    )
        if prog in INLINE_SCRIPT_PROGS:
            for idx, a in enumerate(args):
                if a in ("-c", "-e", "-p") and idx + 1 < len(args):
                    if INLINE_SECRET_RE.search(args[idx + 1]):
                        return GuardrailDecision(
                            "force_ask",
                            f"[agy-trim guardrail] Inline `{prog}` script accesses secrets/environment. Confirm explicitly if needed.",
                        )

    if ask_push_publish:
        if prog == "git":
            sub, sub_args = _extract_git_subcommand(args)
            if sub == "push" and "--dry-run" not in sub_args and "-n" not in sub_args:
                return GuardrailDecision(
                    "ask",
                    "[agy-trim guardrail] Pushing commits to a remote repository requires confirmation.",
                )
        is_dry_long = "--dry-run" in args or any(a.startswith("--dry-run=") for a in args)
        if not is_dry_long:
            if prog in ("npm", "pnpm", "yarn", "bun"):
                pos = _positional_args(args, {"-C", "--prefix", "--cwd", "--registry"})
                if pos and pos[0] == "publish":
                    return GuardrailDecision(
                        "force_ask",
                        "[agy-trim guardrail] Publishing a package to a registry requires confirmation.",
                    )
            if prog == "twine":
                pos = _positional_args(args)
                if pos and pos[0] == "upload":
                    return GuardrailDecision(
                        "force_ask",
                        "[agy-trim guardrail] Publishing a package requires confirmation.",
                    )
            if prog in ("poetry", "uv", "cargo"):
                pos = _positional_args(args, {"--manifest-path", "--directory", "-C"})
                if pos and pos[0] == "publish":
                    return GuardrailDecision(
                        "force_ask",
                        "[agy-trim guardrail] Publishing a package requires confirmation.",
                    )
            if prog == "terraform":
                pos = _positional_args(args, {"-chdir"})
                if pos and pos[0] == "apply":
                    return GuardrailDecision(
                        "force_ask",
                        "[agy-trim guardrail] Infrastructure / production deployment command requires confirmation.",
                    )
            if prog == "kubectl":
                pos = _positional_args(args, {"-n", "--namespace", "--context", "-f", "--kubeconfig"})
                if pos and pos[0] in ("apply", "delete"):
                    return GuardrailDecision(
                        "force_ask",
                        "[agy-trim guardrail] Infrastructure / production deployment command requires confirmation.",
                    )
            if prog == "fly":
                pos = _positional_args(args, {"-a", "--app", "-c", "--config"})
                if pos and pos[0] == "deploy":
                    return GuardrailDecision(
                        "force_ask",
                        "[agy-trim guardrail] Infrastructure / production deployment command requires confirmation.",
                    )
            if prog == "vercel" and "--prod" in args:
                return GuardrailDecision(
                    "force_ask",
                    "[agy-trim guardrail] Infrastructure / production deployment command requires confirmation.",
                )
            if prog == "railway":
                pos = _positional_args(args, {"-s", "--service", "-e", "--environment"})
                if pos and pos[0] == "up":
                    return GuardrailDecision(
                        "force_ask",
                        "[agy-trim guardrail] Infrastructure / production deployment command requires confirmation.",
                    )
            if prog == "gh":
                pos = _positional_args(args, {"-R", "--repo"})
                if len(pos) >= 2 and pos[0] == "pr" and pos[1] == "merge":
                    return GuardrailDecision(
                        "force_ask",
                        "[agy-trim guardrail] Merging a pull request requires confirmation.",
                    )

    return GuardrailDecision("allow")


def _evaluate_shell_script(
    cmd: str,
    *,
    block_destructive: bool,
    block_secrets: bool,
    ask_push_publish: bool,
    cwd: str = "",
    depth: int = 0,
) -> GuardrailDecision:
    severity_rank = {"allow": 0, "ask": 1, "force_ask": 2, "deny": 3}
    best = GuardrailDecision("allow")
    seg_pairs = _split_shell_segments_with_redirs(cmd)

    # Catch piped / heredoc destructive SQL (`echo "DROP TABLE users;" | psql mydb`)
    if block_destructive and DESTRUCTIVE_SQL_RE.search(cmd):
        for seg, _ in seg_pairs:
            p, _ = _unwrap_command(seg)
            if p in SQL_CLIENTS:
                return GuardrailDecision(
                    "deny",
                    "[agy-trim guardrail] Blocked destructive SQL piped/sent to database client (DROP/TRUNCATE).",
                )

    for seg, redirs in seg_pairs:
        dec = _evaluate_shell_segment(
            seg,
            block_destructive=block_destructive,
            block_secrets=block_secrets,
            ask_push_publish=ask_push_publish,
            cwd=cwd,
            depth=depth,
            redirs=redirs,
        )
        if severity_rank[dec.decision] > severity_rank[best.decision]:
            best = dec
            if best.decision == "deny":
                return best

    if depth < 3:
        for inner in _extract_substitutions(cmd):
            dec = _evaluate_shell_script(
                inner,
                block_destructive=block_destructive,
                block_secrets=block_secrets,
                ask_push_publish=ask_push_publish,
                cwd=cwd,
                depth=depth + 1,
            )
            if severity_rank[dec.decision] > severity_rank[best.decision]:
                best = dec
                if best.decision == "deny":
                    return best

    return best


def evaluate_guardrails(
    tool_name: str,
    tool_args: dict[str, Any],
    cfg: dict[str, Any],
    parent_model: str = "",
    *,
    cwd: str = "",
    tests_failing: bool = False,
    runtime: str = "agy",
) -> GuardrailDecision:
    g_cfg = cfg.get("guardrails", {})
    s_cfg = cfg.get("subagentGuard", {})
    i_cfg = cfg.get("integrityGuard", {})
    name = (tool_name or "").lower()

    # 0a. Recursive subagent tool definition guard
    if name in DEFINE_SUBAGENT_TOOL_NAMES and s_cfg.get("enabled", True) and s_cfg.get("blockEnableSubagentTools", True):
        if bool(tool_args.get("EnableSubagentTools")):
            return GuardrailDecision(
                "force_ask",
                (
                    "[agy-trim subagent guard] Defining a subagent with `EnableSubagentTools=true` "
                    "can trigger recursive subagent deadlocks (child spawning grandchild). Confirm explicitly if needed."
                ),
            )

    # 0b. Subagent expensive broad-audit guard (including `subagents[]` batch array)
    if name in SUBAGENT_TOOL_NAMES and s_cfg.get("enabled", True) and s_cfg.get("blockBroadProAudit", True):
        entries: list[dict[str, Any]] = [tool_args]
        subs = tool_args.get("subagents")
        if isinstance(subs, list):
            entries.extend(s for s in subs if isinstance(s, dict))
        for entry in entries:
            prompt = str(entry.get("Prompt") or entry.get("prompt") or entry.get("brief") or "")
            sub_model = str(entry.get("Model") or entry.get("model") or "")
            if prompt and BROAD_AUDIT_RE.search(prompt) and _is_expensive_model_tier(sub_model, parent_model):
                return GuardrailDecision(
                    "force_ask",
                    (
                        "[agy-trim subagent guard] Unscoped whole-repo audit requested on an expensive/auto model tier "
                        f"(Model={sub_model or 'inherit'}). Scope the prompt to specific directories/git diff, "
                        "or set Model='flash_lite'/'flash' for discovery first to protect quota."
                    ),
                )

    # 0c. Anti-test-tampering integrity guard
    if name in EDIT_TOOL_NAMES and i_cfg.get("enabled", True):
        t_dec = _check_test_integrity(tool_args, i_cfg, tests_failing, cwd=cwd)
        if t_dec.decision != "allow":
            return t_dec

    if not g_cfg.get("enabled", True):
        return GuardrailDecision("allow")

    # 1. File read guards (secrets + symlinks + read_many_files + unbounded large-file/lockfile shield)
    if name in READ_TOOL_NAMES:
        paths = extract_paths(tool_args)
        bound_hint = "`offset` and `limit`" if runtime == "gemini" else "`StartLine` and `EndLine`"
        max_bytes = _safe_int(g_cfg.get("maxUnboundedReadBytes", 204800)) or 204800
        bounded = _has_line_bounds(tool_args)
        for path_str in paths:
            base = os.path.basename(path_str.replace("\\", "/"))
            if g_cfg.get("blockSecretReads", True) and _is_secret_path(path_str, cwd=cwd):
                return GuardrailDecision(
                    "force_ask",
                    f"[agy-trim guardrail] Reading sensitive file `{base}` may expose secrets into context. Confirm explicitly if needed.",
                )
            if g_cfg.get("blockUnboundedLargeReads", True) and not bounded:
                base_lower = base.lower()
                _, ext = os.path.splitext(base_lower)
                if ext in MEDIA_READ_EXTS:
                    continue
                if base_lower in LOCKFILE_NAMES or base_lower.endswith(MINIFIED_SUFFIXES):
                    return GuardrailDecision(
                        "deny",
                        (
                            f"[agy-trim quota shield] Blocked unbounded read of `{base}` (lockfile/minified bundle). "
                            f"Use grep/search or pass {bound_hint} to avoid flooding context."
                        ),
                    )
                full_path = path_str if os.path.isabs(path_str) else (os.path.join(cwd, path_str) if cwd else path_str)
                try:
                    if os.path.isfile(full_path):
                        fsize = os.path.getsize(full_path)
                        if max_bytes > 0 and fsize > max_bytes:
                            kb = fsize // 1024
                            est_tok = fsize // 4
                            return GuardrailDecision(
                                "deny",
                                (
                                    f"[agy-trim quota shield] `{base}` is {kb} KB (~{est_tok:,} tokens). "
                                    f"Pass {bound_hint} (or use search/grep) instead of reading the whole file."
                                ),
                            )
                except OSError:
                    pass

    # 2. Shell command guards
    if name in SHELL_TOOL_NAMES:
        cmd = extract_command(tool_args)
        if not cmd:
            return GuardrailDecision("allow")

        block_destructive = bool(g_cfg.get("blockDestructiveCommands", True))
        block_secrets = bool(g_cfg.get("blockSecretReads", True))
        ask_push_publish = bool(g_cfg.get("askOnPushOrPublish", True))

        if block_destructive and FORK_BOMB_RE.search(cmd):
            return GuardrailDecision("deny", "[agy-trim guardrail] Blocked fork bomb pattern.")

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

        best = _evaluate_shell_script(
            cmd,
            block_destructive=block_destructive,
            block_secrets=block_secrets,
            ask_push_publish=ask_push_publish,
            cwd=cwd,
        )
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
