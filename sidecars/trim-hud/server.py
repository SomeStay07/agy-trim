#!/usr/bin/env python3
"""Zero-dependency local read-only Sidecar HUD server for agy-trim v0.5.

Binds strictly to 127.0.0.1 (`ANTIGRAVITY_SIDECAR_WEB_PORT`, `PORT`,
`SIDECAR_PORT`, or `48712` default).
Reads live metrics and cached exact model-reported tokens from `transcript.jsonl`
(`input_tokens`, `cache_read_tokens`, `output_tokens`, `model`) to display:
- Exact context window tokens + traffic light (<180k / 180k-235k / >=235k)
- Exact last-step & warm session Prompt-Cache Hit Rate % + DOM-safe SVG trend
- Session turn count, active cache freshness timer, compaction & reset counters
- Active loops/guards blocked count + verification evidence badge (PASS/FAIL/MASKED)
"""

from __future__ import annotations

import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from urllib.parse import parse_qs, urlsplit

_PLUGIN_ROOT = str(Path(__file__).resolve().parent.parent.parent)
if _PLUGIN_ROOT not in sys.path:
    sys.path.insert(0, _PLUGIN_ROOT)

from core.config import load_config
from core.state import list_hud_workspaces, resolve_hud_metrics_path
from core.transcript import analyze_transcript

_DEFAULT_HUD_METRICS_PATH = Path(resolve_hud_metrics_path())
HUD_METRICS_PATH = _DEFAULT_HUD_METRICS_PATH

HTML_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>agy-trim HUD</title>
<style>
  :root {
    --bg: #0f172a; --card: #1e293b; --fg: #e2e8f0; --muted: #94a3b8;
    --green: #22c55e; --yellow: #eab308; --red: #ef4444; --accent: #38bdf8;
    --border: rgba(148,163,184,0.18);
  }
  @media (prefers-color-scheme: light) {
    :root {
      --bg: #f8fafc; --card: #ffffff; --fg: #0f172a; --muted: #475569;
      --border: rgba(15,23,42,0.12);
    }
  }
  * { box-sizing: border-box; }
  body { margin: 0; padding: 14px; font: 13px/1.45 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; background: var(--bg); color: var(--fg); }
  .header { display: flex; align-items: center; justify-content: space-between; margin-bottom: 12px; gap: 8px; }
  .title { font-weight: 700; font-size: 14px; letter-spacing: 0.02em; }
  .pills { display: flex; gap: 6px; align-items: center; }
  .pill { padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 600; background: var(--card); border: 1px solid var(--border); }
  .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
  .card { background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 10px 12px; }
  .card.full { grid-column: 1 / -1; }
  .label { font-size: 10.5px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.04em; }
  .value { font-size: 20px; font-weight: 700; margin-top: 2px; }
  .sub { font-size: 11px; color: var(--muted); margin-top: 4px; }
  .bar { height: 7px; border-radius: 999px; background: rgba(148,163,184,0.2); overflow: hidden; margin-top: 8px; }
  .fill { height: 100%; border-radius: 999px; transition: width 0.25s ease; }
  .green { color: var(--green); } .bg-green { background: var(--green); }
  .yellow { color: var(--yellow); } .bg-yellow { background: var(--yellow); }
  .red { color: var(--red); } .bg-red { background: var(--red); }
  .mono { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 11px; word-break: break-word; }
  .chart { width: 100%; height: 48px; margin-top: 8px; display: block; }
  .legend { display: flex; gap: 12px; font-size: 10.5px; color: var(--muted); margin-top: 4px; }
  .dot { display: inline-block; width: 8px; height: 8px; border-radius: 2px; margin-right: 4px; vertical-align: middle; }
</style>
</head>
<body>
  <div class="header">
    <span class="title">agy-trim HUD</span>
    <div class="pills">
      <span class="pill mono" id="model-pill">-</span>
      <span class="pill" id="zone-pill">IDLE</span>
    </div>
  </div>
  <div class="grid">
    <div class="card full">
      <div class="label" id="tokens-label">Context Window</div>
      <div class="value" id="tokens-val">0 tok</div>
      <div class="bar"><div class="fill bg-green" id="tokens-bar" style="width:0%"></div></div>
      <div class="sub" id="tokens-hint">Waiting for active session hook event...</div>
    </div>
    <div class="card">
      <div class="label">Prompt Cache Hit Rate</div>
      <div class="value" id="cache-hit-val">-</div>
      <div class="sub" id="cache-hit-sub">Warm avg: - | Resets: 0</div>
    </div>
    <div class="card">
      <div class="label">Turn &amp; Cache Freshness</div>
      <div class="value" id="turn-val">Turn 0</div>
      <div class="sub" id="cache-ttl">Freshness: -</div>
    </div>
    <div class="card full">
      <div class="label">Recent Steps (Cached vs Fresh Tokens)</div>
      <svg class="chart" id="trend-svg" viewBox="0 0 240 48" preserveAspectRatio="none"></svg>
      <div class="legend">
        <span><i class="dot" style="background:#38bdf8"></i>Cached</span>
        <span><i class="dot" style="background:#eab308"></i>Fresh</span>
        <span id="compactions-val">Compactions: 0</span>
      </div>
    </div>
    <div class="card">
      <div class="label">Loops / Guards Blocked</div>
      <div class="value" id="blocked-val">0</div>
      <div class="sub" id="verify-val">Verify: -</div>
    </div>
    <div class="card">
      <div class="label">Session Totals</div>
      <div class="value" id="steps-val">0 steps</div>
      <div class="sub" id="out-tok-val">Output: 0 tok</div>
    </div>
    <div class="card full">
      <div class="label">Last Hook Action</div>
      <div class="sub mono" id="last-block">None yet (100% local &amp; read-only).</div>
    </div>
  </div>
<script>
const SVG_NS = 'http://www.w3.org/2000/svg';
function renderTrend(trend) {
  const svg = document.getElementById('trend-svg');
  while (svg.firstChild) svg.removeChild(svg.firstChild);
  if (!Array.isArray(trend) || !trend.length) {
    const t = document.createElementNS(SVG_NS, 'text');
    t.setAttribute('x', '0');
    t.setAttribute('y', '28');
    t.setAttribute('fill', '#64748b');
    t.setAttribute('font-size', '11');
    t.textContent = 'No planner steps recorded yet';
    svg.appendChild(t);
    return;
  }
  const safe = trend.map(s => ({
    cached: Math.max(0, Number(s && s.cached) || 0),
    fresh: Math.max(0, Number(s && s.fresh) || 0),
    total: Math.max(1, Number(s && s.total) || 1),
  }));
  const maxTot = Math.max(...safe.map(s => s.total), 1);
  const w = 240 / safe.length;
  safe.forEach((s, i) => {
    const x = (i * w + 2).toFixed(1);
    const bw = Math.max(4, w - 4).toFixed(1);
    const ch = Math.round((s.cached / maxTot) * 44);
    const fh = Math.max(s.fresh > 0 ? 2 : 0, Math.round((s.fresh / maxTot) * 44));
    const cy = 46 - ch;
    const fy = Math.max(2, cy - fh);

    const rCached = document.createElementNS(SVG_NS, 'rect');
    rCached.setAttribute('x', x);
    rCached.setAttribute('y', String(cy));
    rCached.setAttribute('width', bw);
    rCached.setAttribute('height', String(ch));
    rCached.setAttribute('rx', '2');
    rCached.setAttribute('fill', '#38bdf8');
    rCached.setAttribute('opacity', '0.85');
    const tc = document.createElementNS(SVG_NS, 'title');
    tc.textContent = `Step ${i + 1}: ${s.cached.toLocaleString()} cached / ${s.fresh.toLocaleString()} fresh`;
    rCached.appendChild(tc);
    svg.appendChild(rCached);

    const rFresh = document.createElementNS(SVG_NS, 'rect');
    rFresh.setAttribute('x', x);
    rFresh.setAttribute('y', String(fy));
    rFresh.setAttribute('width', bw);
    rFresh.setAttribute('height', String(Math.max(0, Math.min(fh, cy - fy))));
    rFresh.setAttribute('rx', '2');
    rFresh.setAttribute('fill', '#eab308');
    const tf = document.createElementNS(SVG_NS, 'title');
    tf.textContent = `Step ${i + 1}: ${s.fresh.toLocaleString()} fresh`;
    rFresh.appendChild(tf);
    svg.appendChild(rFresh);
  });
}
async function refresh() {
  try {
    const r = await fetch('/api/metrics');
    if (!r.ok) return;
    const d = await r.json();
    const toks = Number(d.currentContextTokens || d.estTranscriptTokens || 0) || 0;
    const warnAt = Number(d.contextWarnTokens || 180000) || 180000;
    const critAt = Number(d.contextCriticalTokens || 235000) || 235000;
    const zone = toks >= critAt ? 'red' : (toks >= warnAt ? 'yellow' : 'green');
    const pct = Math.min(100, Math.round((toks / Math.max(critAt + 15000, 250000)) * 100));
    document.getElementById('tokens-label').textContent = d.exactTokens ? 'Context Window (Exact)' : 'Context Window (Estimate)';
    document.getElementById('tokens-val').textContent = toks.toLocaleString() + ' tok';
    const bar = document.getElementById('tokens-bar');
    bar.style.width = pct + '%';
    bar.className = 'fill bg-' + zone;
    const pill = document.getElementById('zone-pill');
    pill.textContent = zone === 'red' ? 'COMPACT ZONE' : (zone === 'yellow' ? 'WARM CACHE' : 'LEAN');
    pill.className = 'pill ' + zone;
    document.getElementById('model-pill').textContent = d.model || d.activeModel || 'idle';
    document.getElementById('tokens-hint').textContent =
      zone === 'red' ? 'Near auto-compaction cliff. Run trim-handoff, or /compact (/compress) after commit.' :
      zone === 'yellow' ? 'Ride hot prompt cache in same files; compact after next clean commit.' :
      'Healthy context budget (0 network requests).';
    const hit = d.lastCacheHitPct;
    document.getElementById('cache-hit-val').textContent = typeof hit === 'number' ? hit.toFixed(1) + '%' : '-';
    const warm = d.warmCacheHitPct;
    document.getElementById('cache-hit-sub').textContent =
      'Warm avg: ' + (typeof warm === 'number' ? warm.toFixed(1) + '%' : '-') + ' | Resets: ' + (Number(d.cacheResets) || 0);
    const turn = Number(d.turnNumber) || 0;
    document.getElementById('turn-val').textContent = 'Turn ' + turn;
    const age = d.cacheAgeSeconds;
    let ttl = '-';
    if (typeof age === 'number' && age >= 0) {
      const m = Math.floor(age / 60), s = Math.floor(age % 60);
      const st = age < 300 ? 'HOT (<5m)' : (age < 3600 ? 'WARM (<1h)' : 'COLD (>1h)');
      ttl = st + ' | ' + m + 'm ' + s + 's ago';
    }
    document.getElementById('cache-ttl').textContent = ttl;
    document.getElementById('compactions-val').textContent = 'Compactions: ' + (Number(d.compactions) || 0);
    document.getElementById('blocked-val').textContent = String(Number(d.blockedCount) || 0);
    document.getElementById('verify-val').textContent =
      d.lastVerifyPassed ? 'Verify: PASS' :
      (d.lastVerifyMasked ? 'Verify: MASKED PIPE' :
      (d.lastVerifyFailed ? 'Verify: FAIL' :
      (d.codeMutated ? 'Verify: PENDING' : 'Verify: clean')));
    document.getElementById('steps-val').textContent = (Number(d.plannerSteps) || 0) + ' steps';
    document.getElementById('out-tok-val').textContent = 'Output: ' + (Number(d.totalOutputTokens) || 0).toLocaleString() + ' tok';
    document.getElementById('last-block').textContent =
      d.lastBlockReason || 'No blocks recorded yet (100% local & read-only).';
    renderTrend(d.recentTrend || []);
  } catch (e) {
    document.getElementById('tokens-hint').textContent = 'HUD sidecar disconnected or reloading...';
  }
}
refresh();
setInterval(refresh, 2500);
</script>
</body>
</html>
"""


def _active_metrics_path(workspace: str = "") -> Path:
    if HUD_METRICS_PATH != _DEFAULT_HUD_METRICS_PATH:
        return HUD_METRICS_PATH
    ws = workspace or os.environ.get("ANTIGRAVITY_WORKSPACE", "")
    if ws:
        ws_path = Path(resolve_hud_metrics_path(ws))
        if ws_path.is_file():
            return ws_path
    return Path(resolve_hud_metrics_path())


def read_live_metrics(workspace: str = "") -> dict[str, Any]:
    data: dict[str, Any] = {
        "exactTokens": False,
        "currentContextTokens": 0,
        "estTranscriptTokens": 0,
        "contextWarnTokens": 180000,
        "contextCriticalTokens": 235000,
        "lastCacheHitPct": None,
        "warmCacheHitPct": None,
        "plannerSteps": 0,
        "totalOutputTokens": 0,
        "compactions": 0,
        "cacheResets": 0,
        "model": "",
        "recentTrend": [],
        "turnNumber": 0,
        "blockedCount": 0,
        "lastBlockReason": "",
        "lastVerifyPassed": False,
        "lastVerifyFailed": False,
        "lastVerifyMasked": False,
        "codeMutated": False,
        "cacheAgeSeconds": None,
        "activeWorkspaces": [],
    }
    metrics_path = _active_metrics_path(workspace)
    if metrics_path.is_file():
        try:
            loaded = json.loads(metrics_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data.update(loaded)
        except (OSError, json.JSONDecodeError):
            pass

    workspace = str(data.get("workspace") or "")
    if workspace:
        h_cfg = load_config(workspace).get("handoff")
        if isinstance(h_cfg, dict):
            try:
                data["contextWarnTokens"] = int(h_cfg.get("contextWarnTokens", 180000))
            except (ValueError, TypeError):
                pass
            try:
                data["contextCriticalTokens"] = int(h_cfg.get("contextCriticalTokens", 235000))
            except (ValueError, TypeError):
                pass

    t_path = str(data.get("transcriptPath") or "")
    if t_path:
        analysis = analyze_transcript(t_path, trend_limit=12)
        if analysis["currentContextTokens"] > 0:
            data["exactTokens"] = analysis["exact"]
            data["currentContextTokens"] = analysis["currentContextTokens"]
            data["estTranscriptTokens"] = analysis["currentContextTokens"]
            data["lastCacheHitPct"] = analysis["lastCacheHitPct"]
            data["warmCacheHitPct"] = analysis["warmCacheHitPct"]
            data["plannerSteps"] = analysis["plannerSteps"]
            data["totalOutputTokens"] = analysis["totalOutputTokens"]
            data["compactions"] = analysis["compactions"]
            data["cacheResets"] = analysis["cacheResets"]
            if analysis["model"]:
                data["model"] = analysis["model"]
            data["recentTrend"] = analysis["recentTrend"]

    last_activity = float(data.get("lastEventEpoch") or data.get("lastTurnEpoch") or 0.0)
    if last_activity > 0:
        data["cacheAgeSeconds"] = max(0.0, time.time() - last_activity)
    data["activeWorkspaces"] = [
        os.path.basename(str(item.get("workspace") or ""))
        for item in list_hud_workspaces()
        if item.get("workspace")
    ]
    return data


def _resolve_port() -> int:
    for var in ("ANTIGRAVITY_SIDECAR_WEB_PORT", "PORT", "SIDECAR_PORT"):
        raw = os.environ.get(var)
        if raw and raw.strip().isdigit():
            return int(raw.strip())
    return 48712


class HudHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return

    def _is_allowed_host(self) -> bool:
        host = (self.headers.get("Host") or "").split(":", 1)[0].strip().lower()
        return host in ("", "127.0.0.1", "localhost", "[::1]")

    def do_GET(self) -> None:
        if not self._is_allowed_host():
            self.send_response(403)
            self.end_headers()
            return

        parsed = urlsplit(self.path)
        path = parsed.path
        if path == "/api/metrics":
            qs = parse_qs(parsed.query)
            req_ws = (qs.get("workspace") or [""])[0]
            body = json.dumps(read_live_metrics(workspace=req_ws)).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if path in ("/", "/index.html"):
            body = HTML_PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:",
            )
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        self.send_response(404)
        self.end_headers()


def main() -> int:
    port = _resolve_port()
    server = ThreadingHTTPServer(("127.0.0.1", port), HudHandler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
