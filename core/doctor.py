"""Workspace Token & Quota Leak Doctor v0.3 (100% offline, zero network).

Audits a repository & optional local session transcripts:
- Missing or incomplete `.antigravityignore` (heavy build/vendor folders exposed)
- Per-category baseline token breakdown (Workspace + Global Rules, Skills, MCP schemas, Handoff)
- Aggregate rules budget tracking (% of Antigravity's 20,000-token rules budget)
- Duplicate rule filename detection across global (`~/.gemini/config/`) vs workspace
- Local bloated session transcripts (warm >=150k, bloated >=240k auto-compaction zone) via `--sessions`
- Safe public sharing via `--redact` (anonymizes paths, MCP names & conversation IDs)
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any

_PLUGIN_ROOT = Path(__file__).resolve().parent.parent
if str(_PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(_PLUGIN_ROOT))

from core.detect import detect_stacks
from core.transcript import analyze_transcript

AGGREGATE_RULES_BUDGET_TOKENS = 20_000
SESSION_WARM_TOKENS = 150_000
SESSION_BLOATED_TOKENS = 240_000

HEAVY_DIR_CANDIDATES = [
    "node_modules",
    "dist",
    "build",
    ".next",
    "target",
    ".venv",
    "venv",
    "__pycache__",
    ".dart_tool",
    "coverage",
    "vendor",
]


def _est_tokens(text: str) -> int:
    return max(1, (len(text) + 3) // 4) if text else 0


def _est_tokens_from_bytes(num_bytes: int) -> int:
    return max(1, (num_bytes + 3) // 4) if num_bytes > 0 else 0


def _redact_str(value: str, label: str = "redacted") -> str:
    digest = hashlib.sha256(value.encode("utf-8", errors="ignore")).hexdigest()[:8]
    return f"<{label}:{digest}>"


def _collect_workspace_rule_files(root: Path) -> list[Path]:
    candidates: list[Path] = []
    for name in ("AGENTS.md", "GEMINI.md", "CLAUDE.md"):
        p = root / name
        if p.is_file():
            candidates.append(p)
    rules_dir = root / ".agents" / "rules"
    if rules_dir.is_dir():
        for md in sorted(rules_dir.glob("*.md")):
            if md not in candidates:
                candidates.append(md)
    return candidates


def _disabled_plugin_names(home: Path) -> set[str]:
    cfg_file = home / ".gemini" / "config" / "config.json"
    if not cfg_file.is_file():
        return set()
    try:
        data = json.loads(cfg_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return set()
    plugins = data.get("plugins")
    if not isinstance(plugins, dict):
        return set()
    return {
        name for name, val in plugins.items()
        if isinstance(val, dict) and val.get("enabled") is False
    }


def _collect_global_rule_files(home: Path) -> list[Path]:
    cfg_root = home / ".gemini" / "config"
    candidates: list[Path] = []
    for name in ("AGENTS.md", "GEMINI.md"):
        p = cfg_root / name
        if p.is_file():
            candidates.append(p)
    rules_dir = cfg_root / "rules"
    if rules_dir.is_dir():
        for md in sorted(rules_dir.glob("*.md")):
            if md not in candidates:
                candidates.append(md)
    # Include enabled installed plugin rules (`~/.gemini/config/plugins/<name>/rules/*.md`)
    plugins_dir = cfg_root / "plugins"
    disabled = _disabled_plugin_names(home)
    if plugins_dir.is_dir():
        for plugin_dir in sorted(p for p in plugins_dir.iterdir() if p.is_dir() and not p.name.startswith(".")):
            if plugin_dir.name in disabled:
                continue
            p_rules = plugin_dir / "rules"
            if p_rules.is_dir():
                for md in sorted(p_rules.glob("*.md")):
                    if md not in candidates:
                        candidates.append(md)
    return candidates


def _scan_skills(skills_dir: Path) -> tuple[int, int]:
    if not skills_dir.is_dir():
        return 0, 0
    count = 0
    meta_tokens = 0
    for skill_md in sorted(skills_dir.glob("*/SKILL.md")):
        count += 1
        try:
            head = skill_md.read_text(encoding="utf-8", errors="ignore")[:800]
        except OSError:
            head = ""
        if head.startswith("---"):
            end = head.find("\n---", 3)
            fm = head[: end + 4] if end != -1 else head[:400]
        else:
            fm = head[:300]
        meta_tokens += _est_tokens(fm)
    return count, meta_tokens


def _inspect_mcp_config(path: Path) -> dict[str, Any]:
    empty = {
        "count": 0,
        "names": [],
        "bytes": 0,
        "estConfigTokens": 0,
        "estRuntimeSchemaTokens": 0,
        "invalidJson": False,
    }
    if not path.is_file():
        return empty
    try:
        raw = path.read_text(encoding="utf-8", errors="ignore")
        data = json.loads(raw)
    except json.JSONDecodeError:
        empty["invalidJson"] = True
        return empty
    except OSError:
        return empty
    if not isinstance(data, dict):
        empty["invalidJson"] = True
        return empty
    servers = data.get("mcpServers")
    if isinstance(servers, dict):
        names = [
            name for name, cfg in servers.items()
            if not (isinstance(cfg, dict) and cfg.get("disabled") is True)
        ]
        return {
            "count": len(names),
            "names": names,
            "bytes": len(raw.encode("utf-8")),
            "estConfigTokens": _est_tokens(raw),
            "estRuntimeSchemaTokens": len(names) * 1200,
            "invalidJson": False,
        }
    return empty


def scan_local_sessions(home_dir: Path | None = None, redact: bool = False, limit: int = 10) -> dict[str, Any]:
    """Read-only scan of local AGY / Gemini CLI session transcripts (warm >=150k, bloated >=240k)."""
    home = home_dir or Path.home()
    roots = [
        home / ".gemini" / "antigravity-cli" / "brain",
        home / ".gemini" / "antigravity" / "brain",
        home / ".gemini" / "tmp",
    ]
    sessions: list[dict[str, Any]] = []
    for base in roots:
        if not base.is_dir():
            continue
        patterns = ("*/.system_generated/logs/transcript.jsonl", "*/chats/*.json")
        for pat in patterns:
            for f in base.glob(pat):
                if not f.is_file():
                    continue
                analysis = analyze_transcript(str(f), trend_limit=0)
                size_bytes = analysis["bytes"]
                est_tokens = analysis["peakContextTokens"] or analysis["currentContextTokens"]
                raw_id = f.parent.parent.parent.name if f.name == "transcript.jsonl" else f.stem
                tier = "bloated" if est_tokens >= SESSION_BLOATED_TOKENS else ("warm" if est_tokens >= SESSION_WARM_TOKENS else "lean")
                sessions.append(
                    {
                        "id": _redact_str(raw_id, "session") if redact else raw_id,
                        "source": base.parent.name if base.name == "brain" else "gemini-cli",
                        "bytes": size_bytes,
                        "estTokens": est_tokens,
                        "exactTokens": analysis["exact"],
                        "warmCacheHitPct": analysis["warmCacheHitPct"],
                        "compactions": analysis["compactions"],
                        "tier": tier,
                        "bloated": tier == "bloated",
                    }
                )

    sessions.sort(key=lambda s: s["estTokens"], reverse=True)
    return {
        "scanned": len(sessions),
        "warmOver150k": sum(1 for s in sessions if s["tier"] == "warm"),
        "bloatedOver240k": sum(1 for s in sessions if s["tier"] == "bloated"),
        "largest": sessions[:limit],
    }


def run_doctor(
    workspace: str | Path,
    *,
    include_sessions: bool = False,
    redact: bool = False,
    home_dir: Path | None = None,
) -> dict[str, Any]:
    root = Path(workspace).resolve()
    home = home_dir or Path.home()
    findings: list[dict[str, str]] = []

    # 1. Detect stacks
    stacks = detect_stacks(root)
    stack_summary = [{"name": s.name, "verifyCommands": s.verify_commands} for s in stacks]

    # 2. Check `.antigravityignore` vs existing heavy directories
    ignore_path = root / ".antigravityignore"
    ignore_lines: set[str] = set()
    if ignore_path.is_file():
        try:
            for line in ignore_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                s = line.strip()
                if not s or s.startswith("#"):
                    continue
                # Normalize glob forms like `**/node_modules`, `/dist/`, `dist/**`, `./build`
                s = s.removeprefix("**/").removeprefix("./").lstrip("/").removesuffix("/**").rstrip("/")
                if s:
                    ignore_lines.add(s)
        except OSError:
            pass

    existing_heavy = [d for d in HEAVY_DIR_CANDIDATES if (root / d).is_dir()]
    unignored_heavy = [d for d in existing_heavy if d not in ignore_lines]

    if not ignore_path.is_file() and existing_heavy:
        findings.append(
            {
                "severity": "HIGH",
                "area": "ignore",
                "message": (
                    f"No `.antigravityignore` found, but heavy folders exist: {', '.join(existing_heavy)}. "
                    "Add `.antigravityignore` to stop indexing junk into context."
                ),
            }
        )
    elif unignored_heavy:
        findings.append(
            {
                "severity": "MEDIUM",
                "area": "ignore",
                "message": f"Heavy directories missing from `.antigravityignore`: {', '.join(unignored_heavy)}.",
            }
        )

    # 3. Audit workspace + global rules & detect duplicates / 20k budget share
    ws_rule_files = _collect_workspace_rule_files(root)
    gl_rule_files = _collect_global_rule_files(home)
    rule_stats: list[dict[str, Any]] = []
    total_rule_tokens = 0
    ws_rule_names: set[str] = set()
    gl_rule_names: set[str] = set()
    gl_name_counts: dict[str, int] = {}

    for scope, files in (("workspace", ws_rule_files), ("global", gl_rule_files)):
        for rf in files:
            try:
                text = rf.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            toks = _est_tokens(text)
            total_rule_tokens += toks
            if scope == "workspace":
                rel = str(rf.relative_to(root))
                ws_rule_names.add(rf.name)
            else:
                rel = f"~/.gemini/config/{rf.relative_to(home / '.gemini' / 'config')}"
                gl_rule_names.add(rf.name)
                gl_name_counts[rf.name] = gl_name_counts.get(rf.name, 0) + 1
            display_rel = (
                _redact_str(rel, "rule")
                if redact and rf.name not in ("AGENTS.md", "GEMINI.md", "CLAUDE.md")
                else rel
            )
            rule_stats.append(
                {"scope": scope, "file": display_rel, "bytes": len(text.encode("utf-8")), "estTokens": toks}
            )
            if toks > 2000:
                findings.append(
                    {
                        "severity": "HIGH",
                        "area": "rules",
                        "message": f"`{display_rel}` ({scope}) is ~{toks:,} tokens (always loaded every turn). Trim to < 1,000 tokens or move detail into on-demand skills.",
                    }
                )

    intra_global_dups = {n for n, cnt in gl_name_counts.items() if cnt > 1}
    duplicate_rule_names = sorted((ws_rule_names & gl_rule_names) | intra_global_dups)
    display_dups = [
        _redact_str(n, "rule") if redact and n not in ("AGENTS.md", "GEMINI.md", "CLAUDE.md") else n
        for n in duplicate_rule_names
    ]
    if display_dups:
        findings.append(
            {
                "severity": "MEDIUM",
                "area": "rules",
                "message": (
                    f"Rule filename(s) exist in BOTH global `~/.gemini/config/` and workspace: "
                    f"{', '.join(display_dups)}. Check for duplicated or conflicting instructions."
                ),
            }
        )

    rules_budget_pct = round((total_rule_tokens / AGGREGATE_RULES_BUDGET_TOKENS) * 100, 1)
    if total_rule_tokens > 3500:
        findings.append(
            {
                "severity": "HIGH",
                "area": "rules",
                "message": f"Combined workspace+global rules consume ~{total_rule_tokens:,} tokens ({rules_budget_pct}% of Antigravity's 20k aggregate rules budget).",
            }
        )

    # 4. Audit Skills metadata overhead (workspace + global + enabled installed plugins)
    ws_skills_cnt, ws_skills_toks = _scan_skills(root / ".agents" / "skills")
    gl_skills_cnt, gl_skills_toks = _scan_skills(home / ".gemini" / "config" / "skills")
    pl_skills_cnt = 0
    pl_skills_toks = 0
    plugins_dir = home / ".gemini" / "config" / "plugins"
    disabled = _disabled_plugin_names(home)
    if plugins_dir.is_dir():
        for plugin_dir in sorted(p for p in plugins_dir.iterdir() if p.is_dir() and not p.name.startswith(".")):
            if plugin_dir.name in disabled:
                continue
            c, t = _scan_skills(plugin_dir / "skills")
            pl_skills_cnt += c
            pl_skills_toks += t
    total_skills_cnt = ws_skills_cnt + gl_skills_cnt + pl_skills_cnt
    total_skills_meta_toks = ws_skills_toks + gl_skills_toks + pl_skills_toks
    if total_skills_cnt > 25:
        findings.append(
            {
                "severity": "MEDIUM",
                "area": "skills",
                "message": f"{total_skills_cnt} skills discovered (~{total_skills_meta_toks:,} metadata tokens/turn). Prune unused skill packs.",
            }
        )

    # 5. Audit MCP servers & estimated schema weight (workspace + global AGY & Gemini configs)
    ws_mcp = _inspect_mcp_config(root / ".agents" / "mcp_config.json")
    global_mcp_paths = [
        (home / ".gemini" / "config" / "mcp_config.json", "~/.gemini/config/mcp_config.json"),
        (home / ".gemini" / "antigravity" / "mcp_config.json", "~/.gemini/antigravity/mcp_config.json"),
        (home / ".gemini" / "settings.json", "~/.gemini/settings.json"),
    ]
    gl_mcp_names: list[str] = []
    if ws_mcp["invalidJson"]:
        findings.append(
            {
                "severity": "HIGH",
                "area": "mcp",
                "message": "Invalid JSON in workspace `.agents/mcp_config.json`. Fix syntax so MCP servers parse cleanly.",
            }
        )
    for gpath, glabel in global_mcp_paths:
        res = _inspect_mcp_config(gpath)
        if res["invalidJson"]:
            findings.append(
                {
                    "severity": "HIGH",
                    "area": "mcp",
                    "message": f"Invalid JSON in global `{glabel}`. Fix syntax so MCP servers parse cleanly.",
                }
            )
        for name in res["names"]:
            if name not in gl_mcp_names:
                gl_mcp_names.append(name)
    gl_mcp = {
        "count": len(gl_mcp_names),
        "names": gl_mcp_names,
        "estRuntimeSchemaTokens": len(gl_mcp_names) * 1200,
    }
    total_mcp_count = ws_mcp["count"] + gl_mcp["count"]
    est_mcp_runtime_toks = ws_mcp["estRuntimeSchemaTokens"] + gl_mcp["estRuntimeSchemaTokens"]
    if total_mcp_count >= 5:
        findings.append(
            {
                "severity": "MEDIUM",
                "area": "mcp",
                "message": (
                    f"{total_mcp_count} MCP servers configured (est. ~{est_mcp_runtime_toks:,} runtime schema tokens/turn). "
                    "Disable unused MCP servers to cut baseline quota burn."
                ),
            }
        )

    # 6. Check `.agents/HANDOFF.md` size
    handoff_path = root / ".agents" / "HANDOFF.md"
    handoff_tokens = 0
    if handoff_path.is_file():
        try:
            h_text = handoff_path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            h_text = ""
        handoff_tokens = _est_tokens(h_text)
        if handoff_tokens > 800:
            findings.append(
                {
                    "severity": "LOW",
                    "area": "handoff",
                    "message": f"`.agents/HANDOFF.md` is ~{handoff_tokens} tokens. Keep it under ~600 tokens.",
                }
            )

    # 7. Check verification readiness
    all_verify_cmds = [cmd for s in stacks for cmd in s.verify_commands]
    if not all_verify_cmds:
        findings.append(
            {
                "severity": "INFO",
                "area": "verification",
                "message": "No test/lint runner auto-detected. Optionally add `verification.verifyCommands` in `.agy-trim.json`.",
            }
        )

    # 8. Optional offline session transcript scan
    session_report: dict[str, Any] | None = None
    if include_sessions:
        session_report = scan_local_sessions(home_dir=home, redact=redact)
        if session_report["bloatedOver240k"] > 0:
            findings.append(
                {
                    "severity": "MEDIUM",
                    "area": "sessions",
                    "message": (
                        f"{session_report['bloatedOver240k']} local session transcript(s) exceed ~240k estimated tokens "
                        "(auto-compaction risk zone). Use `/compact` after clean commits or `trim-handoff` when switching tasks."
                    ),
                }
            )

    est_total_baseline = total_rule_tokens + total_skills_meta_toks + est_mcp_runtime_toks + handoff_tokens

    return {
        "workspace": _redact_str(str(root), "workspace") if redact else str(root),
        "privacy": "100% offline (zero network requests)",
        "stacks": stack_summary,
        "categoryBreakdown": {
            "rulesTokens": total_rule_tokens,
            "rulesBudgetPct": rules_budget_pct,
            "duplicateRuleNames": display_dups,
            "skillsMetadataTokens": total_skills_meta_toks,
            "skillsCount": total_skills_cnt,
            "mcpEstSchemaTokens": est_mcp_runtime_toks,
            "mcpServerCount": total_mcp_count,
            "handoffTokens": handoff_tokens,
            "estBaselineTotalTokens": est_total_baseline,
        },
        "rules": rule_stats,
        "totalRuleTokens": total_rule_tokens,
        "mcpServers": {
            "workspace": [_redact_str(n, "mcp") for n in ws_mcp["names"]] if redact else ws_mcp["names"],
            "global": [_redact_str(n, "mcp") for n in gl_mcp["names"]] if redact else gl_mcp["names"],
        },
        "sessions": session_report,
        "findings": findings,
    }


def format_report(report: dict[str, Any]) -> str:
    cb = report["categoryBreakdown"]
    lines: list[str] = [
        "# agy-trim Doctor Report (v0.6)",
        f"- Workspace: `{report['workspace']}`",
        f"- Mode: {report['privacy']}",
    ]
    stacks = report["stacks"]
    if stacks:
        stack_str = ", ".join(
            f"{s['name']} ({', '.join(s['verifyCommands']) or 'no runner'})" for s in stacks
        )
    else:
        stack_str = "None auto-detected"
    lines.append(f"- Detected stacks: {stack_str}")
    lines.append("")
    lines.append("## Baseline Context Breakdown (Per-Turn Estimate)")
    lines.append(
        f"- Always-on rules (workspace + global): ~{cb['rulesTokens']:,} tokens "
        f"({cb['rulesBudgetPct']}% of 20k budget, {len(report['rules'])} file(s))"
    )
    lines.append(f"- Skill metadata: ~{cb['skillsMetadataTokens']:,} tokens ({cb['skillsCount']} skill(s))")
    lines.append(f"- MCP tool schemas (est.): ~{cb['mcpEstSchemaTokens']:,} tokens ({cb['mcpServerCount']} server(s))")
    lines.append(f"- Active HANDOFF.md: ~{cb['handoffTokens']:,} tokens")
    lines.append(f"- **Estimated total baseline:** ~{cb['estBaselineTotalTokens']:,} tokens")

    if report.get("sessions") is not None:
        sr = report["sessions"]
        lines.append("")
        lines.append("## Local Session Transcripts")
        lines.append(
            f"- Scanned: {sr['scanned']} | Warm (150k–240k): {sr['warmOver150k']} | "
            f"Bloated (>240k auto-compact zone): {sr['bloatedOver240k']}"
        )
        for item in sr["largest"][:5]:
            flag = f" [{item['tier'].upper()}]" if item["tier"] != "lean" else ""
            cache_note = f", cache {item['warmCacheHitPct']}%" if item.get("warmCacheHitPct") is not None else ""
            comp_note = f", {item['compactions']} compact(s)" if item.get("compactions") else ""
            tok_prefix = "" if item.get("exactTokens") else "~"
            lines.append(
                f"  - `{item['id']}` ({item['source']}): {tok_prefix}{item['estTokens']:,} tokens{cache_note}{comp_note}{flag}"
            )

    lines.append("")
    lines.append("## Findings")
    if not report["findings"]:
        lines.append("- [OK] No quota or bloat leaks detected.")
    else:
        for f in report["findings"]:
            lines.append(f"- [{f['severity']}] ({f['area']}): {f['message']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    as_json = "--json" in args
    include_sessions = "--sessions" in args
    redact = "--redact" in args
    positional = [a for a in args if not a.startswith("--")]
    target = positional[0] if positional else "."
    report = run_doctor(target, include_sessions=include_sessions, redact=redact)
    if as_json:
        print(json.dumps(report, indent=2))
    else:
        print(format_report(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
