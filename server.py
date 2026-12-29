"""KotakAjaib web UI — runs on the Sprite, wakes on HTTP request.

Stdlib only, so the Sprite needs no installs and stays inside the trial
credit. Endpoints: / (UI), /api/summary, /api/ask, /api/organize,
/api/ledger.csv, /healthz.
"""
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

from agent import (BoxConnector, GitHubConnector, Ledger, SlackConnector,
                   discover_connector, load_box_receipts, load_demo_receipts)

HERE = os.path.dirname(os.path.abspath(__file__))
BOX = BoxConnector()


def current_ledger() -> tuple[Ledger, str]:
    if BOX.connected:
        try:
            return Ledger(load_box_receipts(BOX, os.environ.get("BOX_FOLDER_ID", "0"))), "box"
        except Exception:
            pass
    return Ledger(load_demo_receipts(os.path.join(HERE, "samples"))), "demo"


PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>KotakAjaib — the receipt goblin in your Box</title>
<style>
:root{--bg:#0f1420;--card:#1a2233;--ink:#eef2f8;--mut:#9fb0c7;--acc:#ffb454}
body.sweater{--bg:#7a1020;--card:#0d5c34;--ink:#fff7d6;--mut:#ffe9a8;--acc:#ffd23f;
 background-image:repeating-linear-gradient(45deg,#7a1020 0 28px,#8f1830 28px 56px)}
body{margin:0;font:16px/1.5 system-ui,sans-serif;background:var(--bg);color:var(--ink)}
main{max-width:880px;margin:0 auto;padding:28px 18px 60px}
h1{font-size:2rem;margin:.2em 0}.sub{color:var(--mut)}
.card{background:var(--card);border-radius:16px;padding:18px;margin:16px 0}
button{background:var(--acc);border:0;border-radius:10px;padding:10px 16px;
 font-weight:700;cursor:pointer}
input{width:100%;box-sizing:border-box;padding:12px;border-radius:10px;border:1px solid #445}
table{width:100%;border-collapse:collapse;font-size:.92rem}
td,th{padding:7px 6px;border-bottom:1px solid #ffffff22;text-align:left}
.badge{display:inline-block;padding:2px 9px;border-radius:99px;background:#ffffff22}
#answer{white-space:pre-wrap;margin-top:12px}
</style></head><body><main>
<h1>📦 KotakAjaib</h1>
<p class="sub">A personal agent living on a Fly.io Sprite. It reads the messy
receipts through Sprites connectors — your keys never
enters the Sprite — files them by month and category, flags duplicates and
expiring warranties, and answers questions about your spending.</p>
<p><span class="badge" id="mode">loading…</span>
<span class="badge" id="live">checking connectors…</span>
<button onclick="document.body.classList.toggle('sweater')">🧶 Ugly sweater mode</button></p>
<div class="card"><h2>Ask your Box</h2>
<input id="q" value="How much did I spend on transport in December 2026?"
 onkeydown="if(event.key==='Enter')ask()">
<p><button onclick="ask()">Ask</button>
<button onclick="organize()">File everything in Box</button>
<a href="/api/ledger.csv"><button type="button">Download ledger CSV</button></a></p>
<div id="answer"></div></div>
<div class="card"><h2>What I found</h2><div id="summary">loading…</div></div>
<script>
async function load(){const s=await(await fetch('/api/summary')).json();
 document.getElementById('mode').textContent =
  s.source==='box' ? '● Live: reading your Box via Sprites connector'
                   : '○ Demo data (Box connector not connected on this Sprite yet)';
 let h='<table><tr><th>Date</th><th>Merchant</th><th>Category</th><th>Amount</th><th>Notes</th></tr>';
 for(const r of s.receipts){h+=`<tr><td>${r.when||'—'}</td><td>${r.merchant}</td>
  <td>${r.category}</td><td>${r.currency} ${r.amount.toLocaleString()}</td>
  <td>${r.duplicate_of?'duplicate':''} ${r.warranty_until?'warranty→'+r.warranty_until:''}</td></tr>`}
 document.getElementById('summary').innerHTML=h+'</table>';}
async function ask(){const q=document.getElementById('q').value;
 const a=await(await fetch('/api/ask?q='+encodeURIComponent(q))).json();
 document.getElementById('answer').textContent=a.answer+
  (a.citations.length?'\n\nCited Box files: '+a.citations.join(', '):'');}
async function organize(){const a=await(await fetch('/api/organize',{method:'POST'})).json();
 document.getElementById('answer').textContent=a.message;load();}
fetch('/healthz').then(r=>r.json()).then(h=>{
 document.getElementById('live').textContent =
  h.slack_connected ? '● LIVE: Slack connector connected, ledger reports post to #all-kotakajaib'
  : '○ Slack connector not connected yet';});
load();
</script></main></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/":
            return self._send(200, PAGE, "text/html; charset=utf-8")
        if u.path == "/healthz":
            gh = discover_connector("github")
            sl = discover_connector("slack_bot")
            return self._send(200, json.dumps(
                {"ok": True, "box_connected": BOX.connected,
                 "github_connected": gh["connected"],
                 "slack_connected": sl["connected"],
                 "connectors": {"box": BOX.discovery,
                                "github": gh["match"]}}))
        ledger, source = current_ledger()
        if u.path == "/api/summary":
            out = ledger.summary()
            out["source"] = source
            return self._send(200, json.dumps(out))
        if u.path == "/api/ask":
            q = parse_qs(u.query).get("q", [""])[0]
            return self._send(200, json.dumps(ledger.answer(q)))
        if u.path == "/api/ledger.csv":
            return self._send(200, ledger.to_csv(), "text/csv")
        return self._send(404, json.dumps({"error": "not found"}))

    def do_POST(self):
        if urlparse(self.path).path == "/api/sync-github":
            gh = GitHubConnector()
            if not gh.connected:
                return self._send(200, json.dumps({"message":
                    "GitHub connector not connected on this Sprite yet "
                    f"({gh.discovery})."}))
            ledger, _ = current_ledger()
            return self._send(200, json.dumps(
                {"message": "Ledger synced to GitHub.",
                 **gh.sync_ledger(ledger)}))
        if urlparse(self.path).path == "/api/report-slack":
            sl = SlackConnector()
            if not sl.connected:
                return self._send(200, json.dumps({"message":
                    "Slack connector not connected on this Sprite yet "
                    f"({sl.discovery})."}))
            ledger, _ = current_ledger()
            return self._send(200, json.dumps(
                {"message": "Ledger reported to Slack.",
                 **sl.report_ledger(ledger)}))
        if urlparse(self.path).path == "/api/organize":
            if not BOX.connected:
                return self._send(200, json.dumps({"message":
                    "Demo mode: connect the Box connector on this Sprite and I "
                    "will file every receipt into KotakAjaib/<month>/<category> "
                    "in your real Box."}))
            ledger, _ = current_ledger()
            actions = BOX.organize(ledger)
            return self._send(200, json.dumps(
                {"message": f"Filed {len(actions)} receipt(s) in Box.",
                 "actions": actions}))
        return self._send(404, json.dumps({"error": "not found"}))

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    print(f"KotakAjaib on :{port} box_connected={BOX.connected} ({BOX.discovery})")
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
