"""Fast, zero-dependency Antigravity & Gemini CLI transcript telemetry parser.

Reads exact model-reported `input_tokens`, `cache_read_tokens`, `output_tokens`,
and `model` directly from local `transcript.jsonl` files:
- `read_latest_usage()` seeks only the last 64 KB (< 1 ms) for the hook hot path.
- `analyze_transcript()` parses full session curves, warm prompt-cache hit rate,
  auto-compaction drops, and cache resets for Sidecar HUD & `doctor.py`.
"""

from __future__ import annotations

import json
import os
from typing import Any

_TAIL_BYTES = 65536


def _extract_step_usage(obj: dict[str, Any]) -> tuple[int, int, int, str] | None:
    inp = int(obj.get("input_tokens") or 0)
    cr = int(obj.get("cache_read_tokens") or 0)
    out = int(obj.get("output_tokens") or 0)
    if inp + cr <= 0:
        return None
    model = str(obj.get("model") or "")
    return inp, cr, out, model


def read_latest_usage(transcript_path: str | None) -> dict[str, Any]:
    """O(1) tail-read (< 1 ms) returning exact latest context tokens & cache hit rate.

    Falls back to `file_size // 4` only when no structured token fields exist
    (e.g., plain Gemini CLI chat files or synthetic test fixtures).
    """
    empty: dict[str, Any] = {
        "contextTokens": 0,
        "freshInputTokens": 0,
        "cacheReadTokens": 0,
        "outputTokens": 0,
        "lastCacheHitPct": None,
        "model": "",
        "exact": False,
    }
    if not transcript_path or not os.path.isfile(transcript_path):
        return empty

    try:
        size = os.path.getsize(transcript_path)
        if size <= 0:
            return empty
        with open(transcript_path, "rb") as fh:
            if size > _TAIL_BYTES:
                fh.seek(size - _TAIL_BYTES)
                # Discard partial first line
                fh.readline()
            tail = fh.read().decode("utf-8", errors="ignore")
    except OSError:
        return empty

    for line in reversed(tail.splitlines()):
        if '"input_tokens"' not in line and '"cache_read_tokens"' not in line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        usage = _extract_step_usage(obj)
        if usage is None:
            continue
        inp, cr, out, model = usage
        ctx = inp + cr
        hit_pct = round((cr / ctx) * 100.0, 1) if ctx > 0 else 0.0
        return {
            "contextTokens": ctx,
            "freshInputTokens": inp,
            "cacheReadTokens": cr,
            "outputTokens": out,
            "lastCacheHitPct": hit_pct,
            "model": model,
            "exact": True,
        }

    # Fallback heuristic for non-JSONL or tokenless transcripts
    empty["contextTokens"] = size // 4
    return empty


def analyze_transcript(transcript_path: str | None, trend_limit: int = 12) -> dict[str, Any]:
    """Full-session transcript telemetry for Sidecar HUD and `doctor.py --sessions`."""
    result: dict[str, Any] = {
        "exact": False,
        "bytes": 0,
        "currentContextTokens": 0,
        "peakContextTokens": 0,
        "freshInputTokens": 0,
        "cacheReadTokens": 0,
        "totalOutputTokens": 0,
        "lastCacheHitPct": None,
        "warmCacheHitPct": None,
        "plannerSteps": 0,
        "compactions": 0,
        "cacheResets": 0,
        "model": "",
        "recentTrend": [],
    }
    if not transcript_path or not os.path.isfile(transcript_path):
        return result

    try:
        size = os.path.getsize(transcript_path)
        result["bytes"] = size
        if size <= 0:
            return result
        with open(transcript_path, "r", encoding="utf-8", errors="ignore") as fh:
            raw = fh.read()
    except OSError:
        return result

    steps: list[tuple[int, int, int, int, str]] = []
    prev_ctx = 0
    compactions = 0
    cache_resets = 0

    for line in raw.splitlines():
        if '"input_tokens"' not in line and '"cache_read_tokens"' not in line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        usage = _extract_step_usage(obj)
        if usage is None:
            continue
        inp, cr, out, model = usage
        ctx = inp + cr
        if prev_ctx >= 20_000 and ctx < int(prev_ctx * 0.7):
            compactions += 1
        if prev_ctx >= 10_000 and cr == 0 and len(steps) > 0:
            cache_resets += 1
        prev_ctx = ctx
        steps.append((inp, cr, out, ctx, model))

    if not steps:
        est = size // 4
        result["currentContextTokens"] = est
        result["peakContextTokens"] = est
        return result

    last_inp, last_cr, _, last_ctx, last_model = steps[-1]
    peak_ctx = max(s[3] for s in steps)
    warm = steps[1:] if len(steps) > 1 else steps
    warm_in = sum(s[0] for s in warm)
    warm_cr = sum(s[1] for s in warm)
    warm_tot = warm_in + warm_cr

    result.update(
        {
            "exact": True,
            "currentContextTokens": last_ctx,
            "peakContextTokens": peak_ctx,
            "freshInputTokens": last_inp,
            "cacheReadTokens": last_cr,
            "totalOutputTokens": sum(s[2] for s in steps),
            "lastCacheHitPct": round((last_cr / last_ctx) * 100.0, 1) if last_ctx > 0 else 0.0,
            "warmCacheHitPct": round((warm_cr / warm_tot) * 100.0, 1) if warm_tot > 0 else 0.0,
            "plannerSteps": len(steps),
            "compactions": compactions,
            "cacheResets": cache_resets,
            "model": last_model,
            "recentTrend": [
                {"fresh": s[0], "cached": s[1], "total": s[3]}
                for s in steps[-trend_limit:]
            ],
        }
    )
    return result
