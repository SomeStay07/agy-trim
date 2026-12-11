"""Lean deterministic safety, lockfile/large-read, and test-integrity guardrails (v0.6).

Focused on high-signal, zero-false-positive protection for daily engineering:
1. Destructive shell commands (`rm -rf /`, `git push --force`, `git reset --hard`,
   `git clean -fd`, destructive SQL on DB clients) without false-tripping commit
   messages, grep, heredocs, or `--dry-run`.
2. Secret file access (`.env`, SSH keys, `.pem`/`.key`, symlinks, `read_many_files`,
   bare `env`/`printenv`) and push/publish/deploy confirmations.
3. Unbounded reads of giant lockfiles, minified bundles, or >200 KB text files.
4. Test-tampering edits introducing `.skip()`/`.only()`/`@pytest.mark.skip`/`#[ignore]`
   or weakening/commenting-out assertions while tests are failing.
5. Unscoped whole-repo subagent audits on expensive tiers and `EnableSubagentTools=true`.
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
FILE_READ_PROGS = {"cat", "head", "tail", "less", "more", "sed", "awk", "bat", "base64", "source", ".", "cp"}
SAFE_PRINTENV_VARS = {"PATH", "PWD", "HOME", "SHELL", "USER", "TERM", "LANG", "LC_ALL", "TMPDIR", "EDITOR", "TZ"}

SECRET_FILE_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"(^|/)\.env(\.(?!example$|sample$|template$)[^/]+)?$", re.IGNORECASE),
    re.compile(r"(^|/)(id_rsa|id_ed25519|id_ecdsa)(\.pem)?$", re.IGNORECASE),
    re.compile(r"\.(pem|key|p12|pfx|jks|keystore)$", re.IGNORECASE),
    re.compile(r"(^|/)\.npmrc$", re.IGNORECASE),
    re.compile(r"(^|/)\.pypirc$", re.IGNORECASE),
    re.compile(r"(^|/)credentials\.json$", re.IGNORECASE),
    re.compile(r"(^|/)secrets?\.(ya?ml|json|toml)$", re.IGNORECASE),
]

LOCKFILE_NAMES = {
    "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "bun.lock", "bun.lockb",
    "cargo.lock", "poetry.lock", "uv.lock", "composer.lock", "gemfile.lock", "pipfile.lock",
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
    r"@pytest\.mark\.skip\b|@unittest\.skip\b|"
    r"\b(?:pytest\.skip|self\.skipTest|t\.Skip|t\.SkipNow|t\.Skipf)\s*\(|#\[ignore\])",
    re.IGNORECASE,
)
TEST_CONDITIONAL_SKIP_RE = re.compile(
    r"(@pytest\.mark\.(skipif|xfail)\b|@unittest\.(skipIf|skipUnless|expectedFailure)\b|\bpytest\.xfail\s*\()",
    re.IGNORECASE,
)
ASSERTION_RE = re.compile(
    r"(\bassert\b|\bself\.assert[A-Za-z_]*\s*\(|\bexpect\s*\(|\bassert_(eq|ne|matches)?!\s*\(|\bt\.(Error|Fatal|Fail)[a-zA-Z]*\s*\()"
)
BROAD_AUDIT_RE = re.compile(
    r"\b(audit|review|scan|inspect|analyze|read)\s+(the\s+)?(entire|whole|full)\s+(repo|repository|codebase|project)\b",
    re.IGNORECASE,
)

SHELL_TOOL_NAMES = {"run_command", "run_shell_command", "bash", "shell"}
READ_TOOL_NAMES = {"read_file", "view_file", "read_many_files", "view_content_chunk", "cat"}
EDIT_TOOL_NAMES = {
    "edit_file", "write_file", "write_to_file", "replace",
    "replace_file_content", "multi_replace_file_content",
}
SUBAGENT_TOOL_NAMES = {"invoke_subagent", "subagent", "task", "swarm"}
DEFINE_SUBAGENT_TOOL_NAMES = {"define_subagent"}

_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*$", re.DOTALL)
_WRAPPER_PROGS = {"sudo", "command", "nohup", "time", "exec"}
_WRAPPER_VALUE_FLAGS = {"sudo": {"-u", "-g", "-C", "-h", "-p"}, "env": {"-u", "-C", "-S"}}
_DANGEROUS_RM_TARGETS = {"/", "/*", "~", "~/", "~/*", "$HOME", "${HOME}", "..", "../", "*", ".", "./", "./*"}
_SYSTEM_TOP_DIRS = {"/bin", "/boot", "/dev", "/etc", "/home", "/lib", "/opt", "/root", "/sbin", "/System", "/Users", "/usr", "/var"}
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


def _safe_int(val: Any) -> int | None:
    if val is None or isinstance(val, bool) or val == "":
        return None
    try:
        return int(val)
    except (ValueError, TypeError):
        return None


def _is_secret_path(path_str: str, cwd: str = "") -> bool:
    if not path_str:
        return False
    norm = path_str.replace("\\", "/")
    if any(pat.search(norm) for pat in SECRET_FILE_PATTERNS):
        return True
    full = path_str if os.path.isabs(path_str) else (os.path.join(cwd, path_str) if cwd else path_str)
    try:
        if os.path.islink(full) or os.path.exists(full):
            real = os.path.realpath(full).replace("\\", "/")
            if real != norm and any(pat.search(real) for pat in SECRET_FILE_PATTERNS):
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
    return pm in ("", "auto") or any(tok in pm for tok in ("pro", "opus", "neon", "ultra", "high"))


def _has_line_bounds(tool_args: dict[str, Any]) -> bool:
    end = _safe_int(tool_args.get("EndLine", tool_args.get("end_line")))
    start = _safe_int(tool_args.get("StartLine", tool_args.get("start_line")))
    limit = _safe_int(tool_args.get("limit"))
    byte_off = _safe_int(tool_args.get("ByteOffset", tool_args.get("offset")))
    if limit is not None and 0 < limit <= 2000:
        return True
    if end is not None and end > 0:
        span = end - (start if start and start > 0 else 1) + 1
        return 0 < span <= 2000
    return byte_off is not None and byte_off > 0


def _extract_edit_pairs(tool_args: dict[str, Any]) -> list[tuple[str, str]]:
    edits = tool_args.get("Edits") or tool_args.get("ReplacementChunks")
    if isinstance(edits, list):
        return [
            (str(it.get("Target") or it.get("TargetContent") or ""), str(it.get("Replacement") or it.get("ReplacementContent") or ""))
            for it in edits if isinstance(it, dict)
        ]
    tgt = str(tool_args.get("Target") or tool_args.get("TargetContent") or tool_args.get("old_string") or "")
    has_rep = any(k in tool_args for k in ("Replacement", "ReplacementContent", "new_string", "Content", "content", "CodeContent"))
    rep = str(
        tool_args.get("Replacement") or tool_args.get("ReplacementContent")
        or tool_args.get("new_string") or tool_args.get("Content")
        or tool_args.get("content") or tool_args.get("CodeContent") or ""
    )
    return [(tgt, rep)] if (tgt or rep or has_rep) else []


def _strip_comment_lines(code: str) -> str:
    return "\n".join(ln for ln in code.splitlines() if not ln.lstrip().startswith(("#", "//")))


def _check_test_integrity(tool_args: dict[str, Any], i_cfg: dict[str, Any], tests_failing: bool, cwd: str = "") -> GuardrailDecision:
    path_str = extract_path(tool_args)
    if not path_str or not TEST_FILE_RE.search(path_str.replace("\\", "/")):
        return GuardrailDecision("allow")
    pairs = _extract_edit_pairs(tool_args)
    if not pairs:
        return GuardrailDecision("allow")

    if len(pairs) == 1 and pairs[0][0] == "":
        full = path_str if os.path.isabs(path_str) else (os.path.join(cwd, path_str) if cwd else path_str)
        if os.path.isfile(full):
            try:
                if os.path.getsize(full) <= 512_000:
                    with open(full, "r", encoding="utf-8", errors="ignore") as fh:
                        pairs = [(fh.read(), pairs[0][1])]
            except OSError:
                pass

    base = os.path.basename(path_str.replace("\\", "/"))
    if i_cfg.get("blockTestSkipping", True):
        for tgt, rep in pairs:
            new_m = TEST_SKIP_RE.findall(rep)
            if len(new_m) > len(TEST_SKIP_RE.findall(tgt)):
                return GuardrailDecision(
                    "force_ask",
                    f"[agy-trim integrity guard] Edit introduces test skip/ignore/only in `{base}`. Fix the failing behavior or confirm explicitly.",
                )
            if tests_failing and len(TEST_CONDITIONAL_SKIP_RE.findall(rep)) > len(TEST_CONDITIONAL_SKIP_RE.findall(tgt)):
                return GuardrailDecision(
                    "force_ask",
                    f"[agy-trim integrity guard] Edit introduces skipif/xfail in `{base}` while tests are failing. Confirm explicitly if intended.",
                )

    if tests_failing and i_cfg.get("blockAssertionWeakening", True):
        old_a = sum(len(ASSERTION_RE.findall(_strip_comment_lines(t))) for t, _ in pairs)
        new_a = sum(len(ASSERTION_RE.findall(_strip_comment_lines(r))) for _, r in pairs)
        if old_a > 0 and new_a < old_a:
            return GuardrailDecision(
                "force_ask",
                f"[agy-trim integrity guard] Edit reduces active assertions in `{base}` ({old_a} -> {new_a}) while tests are failing.",
            )
    return GuardrailDecision("allow")


def _preprocess_shell(cmd: str) -> str:
    """Strip heredoc bodies, join line continuations, strip `#` comments, and turn unquoted newlines into `;`."""
    if "<<" in cmd and "\n" in cmd:
        kept: list[str] = []
        delim: str | None = None
        for ln in cmd.splitlines():
            if delim is not None:
                if ln.strip() == delim:
                    delim = None
                continue
            m = _HEREDOC_START_RE.search(ln)
            if m:
                delim = m.group(2)
            kept.append(ln)
        cmd = "\n".join(kept)

    out: list[str] = []
    in_sq = in_dq = False
    i, n = 0, len(cmd)
    while i < n:
        ch = cmd[i]
        if ch == "\\" and not in_sq and i + 1 < n:
            if cmd[i + 1] == "\n":
                i += 2
                continue
            out.extend((ch, cmd[i + 1]))
            i += 2
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
        elif ch == '"' and not in_sq:
            in_dq = not in_dq
        elif ch == "#" and not in_sq and not in_dq:
            if not out or out[-1] in (" ", "\t", "\n", ";", "|", "&", "("):
                while i < n and cmd[i] != "\n":
                    i += 1
                continue
        elif ch == "\n" and not in_sq and not in_dq:
            out.append(" ; ")
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _split_shell_segments(cmd: str) -> list[list[str]]:
    """Split a shell command line into quote-aware command token lists."""
    import shlex

    pre = _preprocess_shell(cmd)
    if not pre.strip():
        return []
    try:
        lex = shlex.shlex(pre, posix=True, punctuation_chars=";|&")
        lex.commenters = ""
        lex.whitespace_split = True
        tokens = list(lex)
    except ValueError:
        return [p.strip().split() for p in _FALLBACK_SPLIT_RE.split(pre) if p.strip()]

    segments: list[list[str]] = []
    cur: list[str] = []
    for tok in tokens:
        if tok in ("&&", "||", ";", "|", "&"):
            if cur:
                segments.append(cur)
                cur = []
        else:
            cleaned = tok.strip("()")
            if cleaned:
                cur.append(cleaned)
    if cur:
        segments.append(cur)
    return segments


def _unwrap_command(tokens: list[str]) -> tuple[str, list[str]]:
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        if tok == "!" or _ENV_ASSIGN_RE.match(tok):
            idx += 1
            continue
        base = os.path.basename(tok).lower()
        if base in _WRAPPER_PROGS:
            vflags = _WRAPPER_VALUE_FLAGS.get(base, set())
            idx += 1
            while idx < len(tokens) and tokens[idx].startswith("-"):
                f = tokens[idx]
                idx += 1
                if f in vflags and idx < len(tokens):
                    idx += 1
            continue
        if base == "env":
            vflags = _WRAPPER_VALUE_FLAGS["env"]
            look = idx + 1
            while look < len(tokens):
                t = tokens[look]
                if t == "--":
                    look += 1
                    break
                if t.startswith("-"):
                    look += 2 if (t in vflags and look + 1 < len(tokens)) else 1
                    continue
                if _ENV_ASSIGN_RE.match(t):
                    look += 1
                    continue
                break
            if look < len(tokens):
                idx = look
                continue
        return base, tokens[idx + 1 :]
    return "", []


def _extract_git_subcommand(args: list[str]) -> tuple[str, list[str]]:
    idx = 0
    val_flags = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env"}
    while idx < len(args):
        a = args[idx]
        if a in val_flags:
            idx += 2
        elif a.startswith("-"):
            idx += 1
        else:
            return a.lower(), args[idx + 1 :]
    return "", []


def _positional_args(args: list[str], val_flags: set[str] | None = None) -> list[str]:
    vf = val_flags or set()
    pos: list[str] = []
    idx = 0
    while idx < len(args):
        a = args[idx]
        if a == "--":
            pos.extend(args[idx + 1 :])
            break
        if a.startswith("-"):
            idx += 2 if (a in vf and idx + 1 < len(args)) else 1
            continue
        pos.append(a)
        idx += 1
    return pos


def _is_dangerous_rm_target(target: str) -> bool:
    t = target.strip()
    if not t:
        return False
    stripped = t.rstrip("/") or "/"
    if t in _DANGEROUS_RM_TARGETS or stripped in _DANGEROUS_RM_TARGETS or stripped in _SYSTEM_TOP_DIRS:
        return True
    if any(t.startswith(p) for p in _SYSTEM_SUBTREE_DENY) or t.startswith(".."):
        return True
    if ".." in t or t.startswith("//") or t.endswith("/."):
        norm = os.path.normpath(t)
        return norm in _DANGEROUS_RM_TARGETS or norm in _SYSTEM_TOP_DIRS or norm.startswith("..")
    return False


def _evaluate_shell_segment(
    tokens: list[str],
    *,
    block_destructive: bool,
    block_secrets: bool,
    ask_push_publish: bool,
    cwd: str = "",
) -> GuardrailDecision:
    prog, args = _unwrap_command(tokens)
    if not prog:
        return GuardrailDecision("allow")

    if block_destructive:
        if prog == "rm":
            has_rf = any(
                (a.startswith("-") and not a.startswith("--") and ("r" in a.lower() or "f" in a.lower()))
                or a in ("--recursive", "--force")
                for a in args
            )
            if has_rf and any(_is_dangerous_rm_target(a) for a in args if not a.startswith("-")):
                return GuardrailDecision("deny", "[agy-trim guardrail] Blocked destructive `rm` on root, home, parent, or system path.")

        if prog == "git":
            sub, sub_args = _extract_git_subcommand(args)
            if sub == "push" and "--dry-run" not in sub_args and "-n" not in sub_args:
                short = "".join(a[1:] for a in sub_args if a.startswith("-") and not a.startswith("--"))
                has_force = (
                    "f" in short
                    or any(a in ("--force", "--force-with-lease", "--force-if-includes", "--delete", "-d") or a.startswith("--force-with-lease=") for a in sub_args)
                    or any(not a.startswith("-") and a.startswith(("+", ":")) for a in sub_args)
                )
                if has_force:
                    return GuardrailDecision("deny", "[agy-trim guardrail] Blocked force/delete `git push`. Use normal push or confirm explicitly.")
            elif sub == "reset" and "--hard" in sub_args:
                return GuardrailDecision("deny", "[agy-trim guardrail] Blocked `git reset --hard` to prevent discarding uncommitted work.")
            elif sub == "clean":
                flags = "".join(a[1:] for a in sub_args if a.startswith("-") and not a.startswith("--"))
                if ("f" in flags or "--force" in sub_args) and "d" in flags:
                    return GuardrailDecision("deny", "[agy-trim guardrail] Blocked `git clean -fd` to prevent deleting untracked files.")

        if prog in SQL_CLIENTS and DESTRUCTIVE_SQL_RE.search(" ".join(args)):
            return GuardrailDecision("deny", "[agy-trim guardrail] Blocked destructive SQL statement (DROP/TRUNCATE).")

        if prog.startswith("mkfs") or (prog == "dd" and any(a.startswith("of=/dev/") for a in args)):
            return GuardrailDecision("deny", "[agy-trim guardrail] Blocked low-level disk overwrite command.")

    if block_secrets:
        if prog == "env":
            return GuardrailDecision("force_ask", "[agy-trim guardrail] Dumping environment variables (`env`) may expose secrets. Confirm explicitly.")
        if prog == "printenv":
            vars_req = [a for a in args if not a.startswith("-")]
            if not vars_req or any(v not in SAFE_PRINTENV_VARS for v in vars_req):
                return GuardrailDecision("force_ask", "[agy-trim guardrail] Dumping environment variables (`printenv`) may expose secrets. Confirm explicitly.")
        if prog in FILE_READ_PROGS:
            pos = _positional_args(args, {"-n", "-c", "-e", "-f"})
            cands = pos[:-1] if (prog == "cp" and len(pos) >= 2) else (pos[1:] if prog in ("sed", "awk") and not any(a in ("-e", "-f") for a in args) else pos)
            for c in cands:
                if _is_secret_path(c, cwd=cwd):
                    return GuardrailDecision("force_ask", f"[agy-trim guardrail] Shell command accesses sensitive file `{c}`. Confirm explicitly.")

    if ask_push_publish:
        if prog == "git":
            sub, sub_args = _extract_git_subcommand(args)
            if sub == "push" and "--dry-run" not in sub_args and "-n" not in sub_args:
                return GuardrailDecision("ask", "[agy-trim guardrail] Pushing commits to a remote repository requires confirmation.")
        if "--dry-run" not in args and not any(a.startswith("--dry-run=") for a in args):
            if prog in ("npm", "pnpm", "yarn", "bun", "poetry", "uv", "cargo"):
                pos = _positional_args(args, {"-C", "--prefix", "--cwd", "--registry", "--manifest-path", "--directory"})
                if pos and pos[0] == "publish":
                    return GuardrailDecision("force_ask", "[agy-trim guardrail] Publishing a package requires confirmation.")
            elif prog == "twine" and _positional_args(args)[:1] == ["upload"]:
                return GuardrailDecision("force_ask", "[agy-trim guardrail] Publishing a package requires confirmation.")
            elif (
                (prog == "terraform" and _positional_args(args, {"-chdir"})[:1] == ["apply"])
                or (prog == "kubectl" and _positional_args(args, {"-n", "--namespace", "--context", "-f", "--kubeconfig"})[:1] in (["apply"], ["delete"]))
                or (prog == "fly" and _positional_args(args, {"-a", "--app", "-c", "--config"})[:1] == ["deploy"])
                or (prog == "vercel" and "--prod" in args)
                or (prog == "railway" and _positional_args(args, {"-s", "--service", "-e", "--environment"})[:1] == ["up"])
            ):
                return GuardrailDecision("force_ask", "[agy-trim guardrail] Infrastructure / production deployment command requires confirmation.")
            elif prog == "gh" and _positional_args(args, {"-R", "--repo"})[:2] == ["pr", "merge"]:
                return GuardrailDecision("force_ask", "[agy-trim guardrail] Merging a pull request requires confirmation.")

    return GuardrailDecision("allow")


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

    if name in DEFINE_SUBAGENT_TOOL_NAMES and s_cfg.get("enabled", True) and s_cfg.get("blockEnableSubagentTools", True):
        if bool(tool_args.get("EnableSubagentTools")):
            return GuardrailDecision(
                "force_ask",
                "[agy-trim subagent guard] Defining a subagent with `EnableSubagentTools=true` can trigger recursive subagent deadlocks. Confirm explicitly.",
            )

    if name in SUBAGENT_TOOL_NAMES and s_cfg.get("enabled", True) and s_cfg.get("blockBroadProAudit", True):
        entries = [tool_args] + ([s for s in tool_args["subagents"] if isinstance(s, dict)] if isinstance(tool_args.get("subagents"), list) else [])
        for entry in entries:
            prompt = str(entry.get("Prompt") or entry.get("prompt") or entry.get("brief") or "")
            sub_model = str(entry.get("Model") or entry.get("model") or "")
            if prompt and BROAD_AUDIT_RE.search(prompt) and _is_expensive_model_tier(sub_model, parent_model):
                return GuardrailDecision(
                    "force_ask",
                    f"[agy-trim subagent guard] Unscoped whole-repo audit on expensive tier (Model={sub_model or 'inherit'}). Scope to specific dirs or use `flash_lite`/`flash`.",
                )

    if name in EDIT_TOOL_NAMES and i_cfg.get("enabled", True):
        t_dec = _check_test_integrity(tool_args, i_cfg, tests_failing, cwd=cwd)
        if t_dec.decision != "allow":
            return t_dec

    if not g_cfg.get("enabled", True):
        return GuardrailDecision("allow")

    if name in READ_TOOL_NAMES:
        bound_hint = "`offset` and `limit`" if runtime == "gemini" else "`StartLine` and `EndLine`"
        max_bytes = _safe_int(g_cfg.get("maxUnboundedReadBytes", 204800)) or 204800
        bounded = _has_line_bounds(tool_args)
        for path_str in extract_paths(tool_args):
            base = os.path.basename(path_str.replace("\\", "/"))
            if g_cfg.get("blockSecretReads", True) and _is_secret_path(path_str, cwd=cwd):
                return GuardrailDecision("force_ask", f"[agy-trim guardrail] Reading sensitive file `{base}` may expose secrets. Confirm explicitly.")
            if g_cfg.get("blockUnboundedLargeReads", True) and not bounded:
                base_lower = base.lower()
                if os.path.splitext(base_lower)[1] in MEDIA_READ_EXTS:
                    continue
                if base_lower in LOCKFILE_NAMES or base_lower.endswith(MINIFIED_SUFFIXES):
                    return GuardrailDecision("deny", f"[agy-trim quota shield] Blocked unbounded read of `{base}` (lockfile/minified). Use grep or pass {bound_hint}.")
                full = path_str if os.path.isabs(path_str) else (os.path.join(cwd, path_str) if cwd else path_str)
                try:
                    if os.path.isfile(full):
                        fsize = os.path.getsize(full)
                        if max_bytes > 0 and fsize > max_bytes:
                            return GuardrailDecision("deny", f"[agy-trim quota shield] `{base}` is {fsize // 1024} KB (~{fsize // 4:,} tokens). Pass {bound_hint} or use search/grep.")
                except OSError:
                    pass

    if name in SHELL_TOOL_NAMES:
        cmd = extract_command(tool_args)
        if not cmd:
            return GuardrailDecision("allow")
        block_d = bool(g_cfg.get("blockDestructiveCommands", True))
        block_s = bool(g_cfg.get("blockSecretReads", True))
        ask_p = bool(g_cfg.get("askOnPushOrPublish", True))

        if block_d and FORK_BOMB_RE.search(cmd):
            return GuardrailDecision("deny", "[agy-trim guardrail] Blocked fork bomb pattern.")

        for raw_pat in g_cfg.get("extraDenyPatterns", []):
            if isinstance(raw_pat, str) and raw_pat:
                try:
                    if re.search(raw_pat, cmd):
                        return GuardrailDecision("deny", f"[agy-trim guardrail] Command matched custom deny pattern `{raw_pat}`.")
                except re.error:
                    pass

        segments = _split_shell_segments(cmd)
        if block_d and DESTRUCTIVE_SQL_RE.search(cmd):
            if any(_unwrap_command(seg)[0] in SQL_CLIENTS for seg in segments):
                return GuardrailDecision("deny", "[agy-trim guardrail] Blocked destructive SQL sent to database client (DROP/TRUNCATE).")

        rank = {"allow": 0, "ask": 1, "force_ask": 2, "deny": 3}
        best = GuardrailDecision("allow")
        for seg in segments:
            dec = _evaluate_shell_segment(seg, block_destructive=block_d, block_secrets=block_s, ask_push_publish=ask_p, cwd=cwd)
            if rank[dec.decision] > rank[best.decision]:
                best = dec
                if best.decision == "deny":
                    return best
        if best.decision != "allow":
            return best

        for raw_pat in g_cfg.get("extraAskPatterns", []):
            if isinstance(raw_pat, str) and raw_pat:
                try:
                    if re.search(raw_pat, cmd):
                        return GuardrailDecision("force_ask", f"[agy-trim guardrail] Command matched custom ask pattern `{raw_pat}`.")
                except re.error:
                    pass

    return GuardrailDecision("allow")
