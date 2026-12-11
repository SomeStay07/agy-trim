"""Fast, safe git helpers with zero-subprocess HEAD reads and tight timeouts."""

from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path


def _run_git(cwd: str | Path, args: list[str], timeout: float = 2.0) -> str | None:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        if proc.returncode != 0:
            return None
        return proc.stdout
    except (OSError, subprocess.SubprocessError):
        return None


def _find_git_dir(cwd: str | Path) -> str | None:
    """Locate the `.git` directory for `cwd` in pure Python (<0.1ms)."""
    try:
        cur = os.path.realpath(os.fspath(cwd))
    except OSError:
        return None
    while True:
        dot_git = os.path.join(cur, ".git")
        if os.path.isdir(dot_git):
            return dot_git
        if os.path.isfile(dot_git):
            try:
                with open(dot_git, "r", encoding="utf-8", errors="ignore") as fh:
                    first = fh.readline().strip()
                if first.lower().startswith("gitdir:"):
                    raw_dir = first.split(":", 1)[1].strip()
                    resolved = raw_dir if os.path.isabs(raw_dir) else os.path.normpath(os.path.join(cur, raw_dir))
                    if os.path.isdir(resolved):
                        return resolved
            except OSError:
                return None
        parent = os.path.dirname(cur)
        if parent == cur:
            return None
        cur = parent


def _read_head_fast(cwd: str | Path) -> str | None:
    """Read `<branch>@<short-sha>` directly from `.git/HEAD` without spawning git."""
    git_dir = _find_git_dir(cwd)
    if not git_dir:
        return None
    head_file = os.path.join(git_dir, "HEAD")
    try:
        with open(head_file, "r", encoding="utf-8", errors="ignore") as fh:
            head = fh.readline().strip()
    except OSError:
        return None
    if not head:
        return None

    # Handle worktrees whose common refs live in commondir
    common_dir = git_dir
    commondir_file = os.path.join(git_dir, "commondir")
    if os.path.isfile(commondir_file):
        try:
            with open(commondir_file, "r", encoding="utf-8", errors="ignore") as fh:
                rel_common = fh.readline().strip()
            if rel_common:
                common_dir = rel_common if os.path.isabs(rel_common) else os.path.normpath(os.path.join(git_dir, rel_common))
        except OSError:
            pass

    if head.startswith("ref:"):
        ref = head[4:].strip()
        branch = ref[len("refs/heads/") :] if ref.startswith("refs/heads/") else ref
        sha = ""
        for base in (git_dir, common_dir):
            ref_path = os.path.join(base, *ref.split("/"))
            if os.path.isfile(ref_path):
                try:
                    with open(ref_path, "r", encoding="utf-8", errors="ignore") as fh:
                        sha = fh.readline().strip()
                    break
                except OSError:
                    pass
        if not sha:
            packed = os.path.join(common_dir, "packed-refs")
            if os.path.isfile(packed):
                try:
                    with open(packed, "r", encoding="utf-8", errors="ignore") as fh:
                        for line in fh:
                            if line.startswith("#") or line.startswith("^"):
                                continue
                            parts = line.strip().split(" ", 1)
                            if len(parts) == 2 and parts[1] == ref:
                                sha = parts[0]
                                break
                except OSError:
                    pass
        if len(sha) >= 7:
            return f"{branch}@{sha[:7]}"
        return None

    # Detached HEAD
    if len(head) >= 7 and all(c in "0123456789abcdefABCDEF" for c in head[:7]):
        return f"HEAD@{head[:7]}"
    return None


def is_git_repo(cwd: str | Path) -> bool:
    if _find_git_dir(cwd) is not None:
        return True
    out = _run_git(cwd, ["rev-parse", "--is-inside-work-tree"])
    return bool(out and out.strip() == "true")


def get_head_info(cwd: str | Path) -> str:
    """Return compact `<branch>@<short-sha>` string, or empty string if not a git repo."""
    fast = _read_head_fast(cwd)
    if fast:
        return fast
    sha = _run_git(cwd, ["rev-parse", "--short", "HEAD"])
    if not sha:
        return ""
    branch = _run_git(cwd, ["rev-parse", "--abbrev-ref", "HEAD"])
    branch_name = branch.strip() if branch else "HEAD"
    return f"{branch_name}@{sha.strip()}"


def _subdir_prefix(cwd: str | Path) -> str:
    """Return POSIX relative prefix when `cwd` is a subdirectory inside a git repo, else `""`."""
    git_dir = _find_git_dir(cwd)
    if not git_dir or os.path.basename(git_dir) != ".git":
        return ""
    repo_root = os.path.dirname(git_dir)
    try:
        real_cwd = os.path.realpath(os.fspath(cwd))
        rel = os.path.relpath(real_cwd, repo_root).replace("\\", "/")
    except (OSError, ValueError):
        return ""
    if rel in ("", ".") or rel.startswith(".."):
        return ""
    return rel.rstrip("/") + "/"


def get_dirty_files(cwd: str | Path) -> list[str]:
    """Return list of modified/untracked file paths relative to `cwd`."""
    out = _run_git(cwd, ["-c", "core.quotePath=false", "status", "--porcelain"])
    if not out:
        return []
    prefix = _subdir_prefix(cwd)
    files: list[str] = []
    for line in out.splitlines():
        if len(line) < 4:
            continue
        raw_path = line[3:].strip()
        if " -> " in raw_path:
            raw_path = raw_path.split(" -> ", 1)[1].strip()
        if raw_path.startswith('"') and raw_path.endswith('"'):
            raw_path = raw_path[1:-1]
        if not raw_path:
            continue
        if prefix:
            if not raw_path.startswith(prefix):
                continue
            raw_path = raw_path[len(prefix) :]
        if raw_path:
            files.append(raw_path)
    return files


def get_dirty_signature(cwd: str | Path) -> str:
    """Return a short hash of current `git status --porcelain` + `git diff --stat`."""
    status = _run_git(cwd, ["-c", "core.quotePath=false", "status", "--porcelain"]) or ""
    diff_stat = _run_git(cwd, ["diff", "--stat"]) or ""
    if not status and not diff_stat:
        return ""
    h = hashlib.sha256()
    h.update(status.encode("utf-8", errors="ignore"))
    h.update(b"\n---\n")
    h.update(diff_stat.encode("utf-8", errors="ignore"))
    return h.hexdigest()[:16]
