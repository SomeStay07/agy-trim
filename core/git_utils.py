"""Fast, safe subprocess git helpers with tight timeouts."""

from __future__ import annotations

import hashlib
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


def is_git_repo(cwd: str | Path) -> bool:
    out = _run_git(cwd, ["rev-parse", "--is-inside-work-tree"])
    return bool(out and out.strip() == "true")


def get_head_info(cwd: str | Path) -> str:
    """Return compact `<branch>@<short-sha>` string, or empty string if not a git repo."""
    sha = _run_git(cwd, ["rev-parse", "--short", "HEAD"])
    if not sha:
        return ""
    branch = _run_git(cwd, ["rev-parse", "--abbrev-ref", "HEAD"])
    branch_name = branch.strip() if branch else "HEAD"
    return f"{branch_name}@{sha.strip()}"


def get_dirty_files(cwd: str | Path) -> list[str]:
    """Return list of modified/untracked file paths from `git status --porcelain`."""
    out = _run_git(cwd, ["status", "--porcelain"])
    if not out:
        return []
    files: list[str] = []
    for line in out.splitlines():
        if len(line) < 4:
            continue
        raw_path = line[3:].strip()
        if " -> " in raw_path:
            raw_path = raw_path.split(" -> ", 1)[1].strip()
        if raw_path.startswith('"') and raw_path.endswith('"'):
            raw_path = raw_path[1:-1]
        if raw_path:
            files.append(raw_path)
    return files


def get_dirty_signature(cwd: str | Path) -> str:
    """Return a short hash of current `git status --porcelain` + `git diff --stat`."""
    status = _run_git(cwd, ["status", "--porcelain"]) or ""
    diff_stat = _run_git(cwd, ["diff", "--stat"]) or ""
    if not status and not diff_stat:
        return ""
    h = hashlib.sha256()
    h.update(status.encode("utf-8", errors="ignore"))
    h.update(b"\n---\n")
    h.update(diff_stat.encode("utf-8", errors="ignore"))
    return h.hexdigest()[:16]
