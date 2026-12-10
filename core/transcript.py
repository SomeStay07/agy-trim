"""Fast, zero-dependency Antigravity & Gemini CLI transcript telemetry parser (v0.5).

Reads exact model-reported `input_tokens`, `cache_read_tokens`, `output_tokens`,
and `model` directly from local `transcript.jsonl` (and Gemini CLI `chats/*.json`):
- `read_latest_usage()` reads expanding tail windows (64 KB -> 256 KB -> 1 MB -> 4 MB)
  so giant trailing tool outputs never blind exact token tracking.
- `analyze_transcript()` streams line-by-line (no full-file RAM spike) and caches
  parsed results by `(path, mtime_ns, size, trend_limit)` for instant HUD polling.
"""

from __future__ import annotations

import json
import os
from typing import Any

_TAIL_WINDOWS = (65536, 262144, 1048576, 4194304)
_MAX_ANALYSIS_BYTES = 64 * 1024 * 1024
_ANALYSIS_CACHE: dict[tuple[str, int, int, int], dict[str, Any]] = {}
_ANALYSIS_CACHE_MAX = 32


def _safe_int(val: Any) -> int:
    if val is None or isinstance(val, bool):
        return 0
    try:
        return max(0, int(val))
    except (ValueError, TypeError):
        return 0


def _extract_step_usage(obj: dict[str, Any]) -> tuple[int, int, int, str] | None:
    inp = _safe_int(obj.get("input_tokens"))
    cr = _safe_int(obj.get("cache_read_tokens"))
    out = _safe_int(obj.get("output_tokens"))
    if inp + cr <= 0:
        return None
    model = str(obj.get("model") or "")
    return inp, cr, out, model


def _extract_gemini_chat_steps(path: str, size: int) -> list[tuple[int, int, int, int, str]]:
    """Parse Gemini CLI `chats/*.json` token records if present."""
    if size > 16 * 1024 * 1024:
        return []
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(data, dict):
        return []
    msgs = data.get("messages")
    if not isinstance(msgs, list):
        return []
    steps: list[tuple[int, int, int, int, str]] = []
    for m in msgs:
        if not isinstance(m, dict):
            continue
        toks = m.get("tokens")
        if not isinstance(toks, dict):
            continue
        inp = _safe_int(toks.get("input") or toks.get("inputTokens"))
        cr = _safe_int(toks.get("cached") or toks.get("cachedTokens"))
        out = _safe_int(toks.get("output") or toks.get("outputTokens"))
        # Gemini CLI `tokens.input` already includes `tokens.cached` when `input >= cached`
        if cr > 0 and inp >= cr:
            total = inp
            fresh = inp - cr
        else:
            total = inp + cr
            fresh = inp
        if total <= 0:
            continue
        model = str(m.get("model") or data.get("model") or "")
        steps.append((fresh, cr, out, total, model))
    return steps


def read_latest_usage(transcript_path: str | None) -> dict[str, Any]:
    """Expanding backward tail-read returning exact latest context tokens & cache hit rate.

    Falls back to `file_size // 4` only when no structured token fields exist
    (e.g., plain text or tokenless synthetic fixtures).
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
    except OSError:
        return empty

    # Gemini CLI multi-line JSON transcript support
    if transcript_path.endswith(".json"):
        g_steps = _extract_gemini_chat_steps(transcript_path, size)
        if g_steps:
            inp, cr, out, ctx, model = g_steps[-1]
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
        empty["contextTokens"] = size // 4
        return empty

    saw_jsonl = False
    try:
        with open(transcript_path, "rb") as fh:
            for window in _TAIL_WINDOWS:
                read_len = min(size, window)
                fh.seek(size - read_len)
                if size > read_len:
                    # Discard partial first line unless we are at BOF
                    fh.readline()
                tail = fh.read().decode("utf-8", errors="ignore")
                if '"type"' in tail:
                    saw_jsonl = True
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
                if read_len >= size:
                    break
    except OSError:
        return empty

    # Avoid 10x false inflation when structured JSONL simply had >4MB trailing tool output
    if saw_jsonl:
        return empty
    empty["contextTokens"] = size // 4
    return empty


def _build_analysis_result(
    size: int,
    steps: list[tuple[int, int, int, int, str]],
    trend_limit: int,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "exact": False,
        "bytes": size,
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
    if not steps:
        est = size // 4
        result["currentContextTokens"] = est
        result["peakContextTokens"] = est
        return result

    prev_ctx = 0
    compactions = 0
    cache_resets = 0
    for idx, (inp, cr, _out, ctx, _model) in enumerate(steps):
        if prev_ctx >= 20_000 and ctx < int(prev_ctx * 0.7):
            compactions += 1
        if prev_ctx >= 10_000 and cr == 0 and idx > 0:
            cache_resets += 1
        prev_ctx = ctx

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
            "recentTrend": (
                [{"fresh": s[0], "cached": s[1], "total": s[3]} for s in steps[-trend_limit:]]
                if trend_limit > 0
                else []
            ),
        }
    )
    return result


def analyze_transcript(transcript_path: str | None, trend_limit: int = 12) -> dict[str, Any]:
    """Full-session streaming transcript telemetry with `(mtime_ns, size)` caching."""
    empty = _build_analysis_result(0, [], trend_limit)
    if not transcript_path or not os.path.isfile(transcript_path):
        return empty

    try:
        st = os.stat(transcript_path)
    except OSError:
        return empty

    size = st.st_size
    if size <= 0:
        return empty

    cache_key = (transcript_path, st.st_mtime_ns, size, trend_limit)
    cached = _ANALYSIS_CACHE.get(cache_key)
    if cached is not None:
        return dict(cached)

    steps: list[tuple[int, int, int, int, str]] = []
    if transcript_path.endswith(".json"):
        steps = _extract_gemini_chat_steps(transcript_path, size)
    elif size <= _MAX_ANALYSIS_BYTES:
        try:
            with open(transcript_path, "r", encoding="utf-8", errors="ignore") as fh:
                for line in fh:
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
                    steps.append((inp, cr, out, inp + cr, model))
        except OSError:
            return empty
    else:
        # Guard against adversarial/huge files (>64MB): inspect tail only
        latest = read_latest_usage(transcript_path)
        if latest["exact"]:
            steps.append(
                (
                    latest["freshInputTokens"],
                    latest["cacheReadTokens"],
                    latest["outputTokens"],
                    latest["contextTokens"],
                    latest["model"],
                )
            )

    result = _build_analysis_result(size, steps, trend_limit)
    if len(_ANALYSIS_CACHE) >= _ANALYSIS_CACHE_MAX:
        _ANALYSIS_CACHE.clear()
    _ANALYSIS_CACHE[cache_key] = result
    return dict(result)
