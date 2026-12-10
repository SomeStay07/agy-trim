#!/usr/bin/env python3
"""Zero-dependency local read-only Sidecar HUD server for agy-trim.

Binds strictly to 127.0.0.1 (PORT env var or 48712 default).
Reads `/tmp/agy-trim-hud-metrics.json` and `stat()`s the active `transcriptPath`
to display:
- Context traffic light (Green <180k / Yellow 180k-235k / Red >=235k)
- 10-turn AGY cache cycle indicator + cache freshness timer (5m/60m)
- Active loops/guards blocked count + verification evidence badge
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

HUD_METRICS_PATH = Path(tempfile.gettempdir()) / "agy-trim-hud-metrics.json"
WARN_TOKENS = 180_000
CRIT_TOKENS = 235_000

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
  .header { display: flex; align-items: center; justify-content: space-between; margin-bottom: 12px; }
  .title { font-weight: 700; font-size: 14px; letter-spacing: 0.02em; }
  .pill { padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 600; background: var(--card); border: 1px solid var(--border); }
  .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
  .card { background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 10px 12px; }
  .card.full { grid-column: 1 / -1; }
  .label { font-size: 11px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.04em; }
  .value { font-size: 20px; font-weight: 700; margin-top: 2px; }
  .sub { font-size: 11px; color: var(--muted); margin-top: 4px; }
  .bar { height: 7px; border-radius: 999px; background: rgba(148,163,184,0.2); overflow: hidden; margin-top: 8px; }
  .fill { height: 100%; border-radius: 999px; transition: width 0.25s ease; }
  .green { color: var(--green); } .bg-green { background: var(--green); }
  .yellow { color: var(--yellow); } .bg-yellow { background: var(--yellow); }
  .red { color: var(--red); } .bg-red { background: var(--red); }
  .mono { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 11px; word-break: break-word; }
</style>
</head>
<body>
  <div class="header">
    <span class="title">agy-trim HUD</span>
    <span class="pill" id="zone-pill">IDLE</span>
  </div>
  <div class="grid">
    <div class="card full">
      <div class="label">Context Window (Transcript Estimate)</div>
      <div class="value" id="tokens-val">0 tok</div>
      <div class="bar"><div class="fill bg-green" id="tokens-bar" style="width:0%"></div></div>
      <div class="sub" id="tokens-hint">Waiting for active session hook event...</div>
    </div>
    <div class="card">
      <div class="label">10-Turn Cache Cycle</div>
      <div class="value" id="turn-val">0 / 10</div>
      <div class="sub" id="cache-ttl">Freshness: —</div>
    </div>
    <div class="card">
      <div class="label">Loops / Guards Blocked</div>
      <div class="value" id="blocked-val">0</div>
      <div class="sub" id="verify-val">Verify: —</div>
    </div>
    <div class="card full">
      <div class="label">Last Hook Action</div>
      <div class="sub mono" id="last-block">None yet (100% local &amp; read-only).</div>
    </div>
  </div>
<script>
async function refresh() {
  try {
    const r = await fetch('/api/metrics');
    const d = await r.json();
    const toks = d.estTranscriptTokens || 0;
    const zone = toks >= 235000 ? 'red' : (toks >= 180000 ? 'yellow' : 'green');
    const pct = Math.min(100, Math.round((toks / 250000) * 100));
    document.getElementById('tokens-val').textContent = toks.toLocaleString() + ' tok';
    const bar = document.getElementById('tokens-bar');
    bar.style.width = pct + '%';
    bar.className = 'fill bg-' + zone;
    const pill = document.getElementById('zone-pill');
    pill.textContent = zone === 'red' ? 'COMPACT ZONE' : (zone === 'yellow' ? 'WARM CACHE' : 'LEAN');
    pill.className = 'pill ' + zone;
    document.getElementById('tokens-hint').textContent =
      zone === 'red' ? 'Near ~240k auto-compaction cliff. Run trim-handoff or /compact after commit.' :
      zone === 'yellow' ? 'Ride hot prompt cache in same files; /compact after next clean commit.' :
      'Healthy context budget (0 network requests).';
    const turn = d.turnNumber || 0;
    const cycle = turn === 0 ? 0 : ((turn - 1) % 10) + 1;
    document.getElementById('turn-val').textContent = cycle + ' / 10 (T' + turn + ')';
    const age = d.cacheAgeSeconds;
    let ttl = '—';
    if (typeof age === 'number' && age >= 0) {
      const m = Math.floor(age / 60), s = Math.floor(age % 60);
      const state = age < 300 ? 'HOT (<5m)' : (age < 3600 ? 'WARM (<1h)' : 'COLD (>1h)');
      ttl = state + ' · ' + m + 'm ' + s + 's ago';
    }
    document.getElementById('cache-ttl').textContent = ttl;
    document.getElementById('blocked-val').textContent = String(d.blockedCount || 0);
    document.getElementById('verify-val').textContent =
      d.lastVerifyPassed ? 'Verify: PASS' : (d.codeMutated ? 'Verify: PENDING' : 'Verify: clean');
    document.getElementById('last-block').textContent =
      d.lastBlockReason || 'No blocks recorded yet (100% local & read-only).';
  } catch (e) {}
}
refresh();
setInterval(refresh, 2500);
</script>
</body>
</html>
"""


def read_live_metrics() -> dict[str, Any]:
    data: dict[str, Any] = {
        "estTranscriptTokens": 0,
        "turnNumber": 0,
        "blockedCount": 0,
        "lastBlockReason": "",
        "lastVerifyPassed": False,
        "codeMutated": False,
        "cacheAgeSeconds": None,
    }
    if HUD_METRICS_PATH.is_file():
        try:
            loaded = json.loads(HUD_METRICS_PATH.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data.update(loaded)
        except (OSError, json.JSONDecodeError):
            pass

    t_path = str(data.get("transcriptPath") or "")
    if t_path:
        try:
            p = Path(t_path)
            if p.is_file():
                data["estTranscriptTokens"] = p.stat().st_size // 4
        except OSError:
            pass

    last_turn = float(data.get("lastTurnEpoch") or 0.0)
    if last_turn > 0:
        data["cacheAgeSeconds"] = max(0.0, time.time() - last_turn)
    return data


class HudHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return

    def do_GET(self) -> None:
        if self.path.startswith("/api/metrics"):
            body = json.dumps(read_live_metrics()).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        body = HTML_PAGE.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main() -> int:
    port = int(os.environ.get("PORT") or os.environ.get("SIDECAR_PORT") or "48712")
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
