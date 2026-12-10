"""Zero-config project stack and verification command detector.

Supports the top 5 Antigravity / Gemini CLI stacks out of the box:
TypeScript/JS, Python, Rust, Go, Flutter/Dart, plus Makefile fallback.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class DetectedStack:
    name: str
    verify_commands: list[str]
    suggested_ignores: list[str]


def _detect_node_pm(root: Path, workspace_root: Path | None = None) -> str:
    search_dirs = [root]
    if workspace_root and workspace_root != root:
        search_dirs.append(workspace_root)
    for d in search_dirs:
        if (d / "pnpm-lock.yaml").is_file():
            return "pnpm"
        if (d / "bun.lockb").is_file() or (d / "bun.lock").is_file():
            return "bun"
        if (d / "yarn.lock").is_file():
            return "yarn"
    return "npm"


def _detect_node_commands(root: Path, workspace_root: Path | None = None) -> list[str]:
    pkg_path = root / "package.json"
    if not pkg_path.is_file():
        return []
    try:
        pkg = json.loads(pkg_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    scripts = pkg.get("scripts")
    if not isinstance(scripts, dict):
        return []

    pm = _detect_node_pm(root, workspace_root=workspace_root)
    run_prefix = f"{pm} run" if pm in ("npm", "pnpm", "bun") else pm
    cmds: list[str] = []

    for script_name in ("typecheck", "check", "test", "lint"):
        script_val = scripts.get(script_name)
        if not isinstance(script_val, str) or not script_val.strip():
            continue
        # Ignore default npm placeholder error script
        if "no test specified" in script_val.lower():
            continue
        if script_name == "test":
            cmds.append(f"{pm} test")
        else:
            cmds.append(f"{run_prefix} {script_name}")
    return cmds


def _detect_python_commands(root: Path, workspace_root: Path | None = None) -> list[str]:
    has_pyproject = (root / "pyproject.toml").is_file()
    has_pytest_ini = (root / "pytest.ini").is_file()
    tests_dir = root / "tests"
    has_tests_dir = tests_dir.is_dir() or (root / "test").is_dir()
    has_py_marker = has_pyproject or has_pytest_ini or (root / "setup.py").is_file() or (root / "requirements.txt").is_file()
    if not has_py_marker:
        if tests_dir.is_dir() and any(tests_dir.glob("test_*.py")):
            return ["python3 -m unittest discover -s tests"]
        return []

    has_uv_lock = (root / "uv.lock").is_file() or bool(workspace_root and (workspace_root / "uv.lock").is_file())
    prefix = "uv run " if has_uv_lock else ""
    cmds: list[str] = []
    if has_pytest_ini or has_tests_dir:
        cmds.append(f"{prefix}pytest" if prefix else "pytest")
    if has_pyproject:
        try:
            text = (root / "pyproject.toml").read_text(encoding="utf-8", errors="ignore")
        except OSError:
            text = ""
        if "[tool.pytest" in text and not cmds:
            cmds.append(f"{prefix}pytest" if prefix else "pytest")
        if "[tool.ruff" in text:
            cmds.append(f"{prefix}ruff check ." if prefix else "ruff check .")
        if "[tool.mypy" in text:
            cmds.append(f"{prefix}mypy ." if prefix else "mypy .")
    if not cmds and has_tests_dir:
        cmds.append("python3 -m unittest discover")
    return cmds


def _detect_makefile_commands(root: Path) -> list[str]:
    mk = root / "Makefile"
    if not mk.is_file():
        return []
    try:
        lines = mk.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return []
    targets = {line.split(":", 1)[0].strip() for line in lines if ":" in line and not line.startswith(("\t", " ", "#"))}
    cmds: list[str] = []
    for candidate in ("test", "check", "lint"):
        if candidate in targets:
            cmds.append(f"make {candidate}")
    return cmds


def detect_stacks(workspace: str | Path, *, workspace_root: Path | None = None) -> list[DetectedStack]:
    """Detect all active stacks and recommended verification commands in `workspace`."""
    root = Path(workspace)
    if not root.is_dir():
        return []

    detected: list[DetectedStack] = []

    if (root / "package.json").is_file():
        cmds = _detect_node_commands(root, workspace_root=workspace_root)
        detected.append(
            DetectedStack(
                name="TypeScript/JavaScript",
                verify_commands=cmds,
                suggested_ignores=["node_modules/", "dist/", ".next/", "build/", "coverage/"],
            )
        )

    has_py = any((root / marker).is_file() for marker in ("pyproject.toml", "pytest.ini", "setup.py", "requirements.txt")) or (
        (root / "tests").is_dir() and any((root / "tests").glob("test_*.py"))
    )
    if has_py:
        cmds = _detect_python_commands(root, workspace_root=workspace_root)
        detected.append(
            DetectedStack(
                name="Python",
                verify_commands=cmds,
                suggested_ignores=[".venv/", "venv/", "__pycache__/", ".pytest_cache/", ".mypy_cache/", "dist/"],
            )
        )

    if (root / "Cargo.toml").is_file():
        detected.append(
            DetectedStack(
                name="Rust",
                verify_commands=["cargo test", "cargo check"],
                suggested_ignores=["target/"],
            )
        )

    if (root / "go.mod").is_file():
        detected.append(
            DetectedStack(
                name="Go",
                verify_commands=["go test ./...", "go vet ./..."],
                suggested_ignores=["bin/", "vendor/"],
            )
        )

    if (root / "pubspec.yaml").is_file():
        try:
            pubspec = (root / "pubspec.yaml").read_text(encoding="utf-8", errors="ignore")
        except OSError:
            pubspec = ""
        is_flutter = "flutter:" in pubspec
        cmds = ["flutter test", "dart analyze"] if is_flutter else ["dart test", "dart analyze"]
        detected.append(
            DetectedStack(
                name="Flutter/Dart" if is_flutter else "Dart",
                verify_commands=cmds,
                suggested_ignores=[".dart_tool/", "build/", ".flutter-plugins"],
            )
        )

    if not detected:
        mk_cmds = _detect_makefile_commands(root)
        if mk_cmds:
            detected.append(
                DetectedStack(
                    name="Makefile",
                    verify_commands=mk_cmds,
                    suggested_ignores=["build/", "dist/"],
                )
            )

    return detected


def _has_test_cmd(cmds: list[str]) -> bool:
    return any(
        tok in c for c in cmds for tok in ("test", "pytest", "unittest", "vitest", "jest")
    )


def get_recommended_verify_commands(
    workspace: str | Path,
    configured: list[str] | None = None,
    mutated_files: list[str] | None = None,
) -> list[str]:
    """Return explicit configured verify commands, root stack commands, or nearest monorepo subdir commands."""
    if configured:
        return [c.strip() for c in configured if isinstance(c, str) and c.strip()]
    root = Path(workspace).resolve()
    cmds: list[str] = []
    for stack in detect_stacks(root):
        for cmd in stack.verify_commands:
            if cmd not in cmds:
                cmds.append(cmd)
    if (cmds and _has_test_cmd(cmds)) or not mutated_files:
        return cmds

    # Monorepo fallback: walk up from each mutated file's parent dir to workspace root
    checked_dirs: set[Path] = {root}
    sub_results: list[str] = []
    for mf in mutated_files:
        p = Path(mf)
        full = p if p.is_absolute() else (root / p)
        cur = full.parent.resolve()
        while cur != root and root in cur.parents:
            if cur in checked_dirs:
                cur = cur.parent
                continue
            checked_dirs.add(cur)
            sub_stacks = detect_stacks(cur, workspace_root=root)
            sub_cmds = [c for s in sub_stacks for c in s.verify_commands]
            if sub_cmds:
                rel_dir = cur.relative_to(root).as_posix()
                for c in sub_cmds:
                    scoped = f"(cd {rel_dir} && {c})"
                    if scoped not in sub_results:
                        sub_results.append(scoped)
                break
            cur = cur.parent
    return sub_results + [c for c in cmds if c not in sub_results]
