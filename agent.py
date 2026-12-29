"""KotakAjaib — a personal receipt agent that lives on a Fly.io Sprite.

The agent watches a Box folder full of messy receipts, invoices and warranty
cards. Through the Sprites Box connector (the Box credential never enters the
Sprite) it reads each file, extracts merchant / date / amount / category,
flags duplicates and expiring warranties, files everything into
KotakAjaib/<month>/<category> folders in Box, and answers questions like
"how much did I spend on transport in December?" with citations to the
actual Box files.

No paid model API is required: extraction and Q&A are deterministic and
explainable, which keeps the agent inside the Fly.io welcome credit.
An optional OpenRouter connector can be layered on later without changing
the Box plumbing.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import urllib.request
from dataclasses import dataclass, field, asdict
from datetime import date, timedelta

CATEGORIES = {
    "transport": ["grab", "gojek", "ojek", "taxi", "taksi", "fuel", "bensin",
                  "pertamina", "toll", "tol ", "parking", "parkir", "train",
                  "kereta", "krl", "flight", "tiket pesawat", "bus"],
    "food": ["kopi", "coffee", "resto", "restaurant", "warteg", "bakso",
             "nasi", "pizza", "burger", "sushi", "cafe", "kafe", "makan",
             "starbucks", "indomaret", "alfamart", "groceries", "sembako"],
    "utilities": ["pln", "listrik", "electric", "pdam", "water", "internet",
                  "indihome", "telkom", "pulsa", "data plan", "wifi"],
    "health": ["apotek", "pharmacy", "klinik", "clinic", "dokter", "doctor",
               "rs ", "hospital", "vitamin", "obat"],
    "work": ["coworking", "software", "subscription", "domain", "hosting",
             "github", "notion", "figma", "laptop", "keyboard", "monitor"],
    "home": ["ikea", "furniture", "perabot", "ace hardware", "informa",
             "cleaning", "laundry", "rent", "sewa", "kos"],
    "fun": ["cinema", "bioskop", "netflix", "spotify", "game", "konser",
            "concert", "hotel", "travel", "wisata"],
}

MONTHS = {m: i + 1 for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july",
     "august", "september", "october", "november", "december"])}
MONTHS.update({m: i + 1 for i, m in enumerate(
    ["januari", "februari", "maret", "april", "mei", "juni", "juli",
     "agustus", "september", "oktober", "november", "desember"])})
MONTHS.update({m[:3]: n for m, n in list(MONTHS.items())})


@dataclass
class Receipt:
    file_id: str
    name: str
    merchant: str = "Unknown"
    when: str = ""            # ISO date
    amount: float = 0.0
    currency: str = "IDR"
    category: str = "other"
    warranty_until: str = ""  # ISO date
    duplicate_of: str = ""
    confidence: float = 0.0
    evidence: list = field(default_factory=list)

    @property
    def month(self) -> str:
        return self.when[:7] if self.when else "undated"


def _amounts(text: str):
    """Yield (value, currency, raw) for money-looking numbers in text."""
    pats = [
        (r"(?:Rp\.?|IDR)\s*([\d][\d\.,]*)", "IDR"),
        (r"(?:US\$|\$|USD)\s*([\d][\d\.,]*)", "USD"),
        (r"(?:total|jumlah|bayar|amount due|grand total)\D{0,12}([\d][\d\.,]*)", None),
    ]
    for pat, cur in pats:
        for m in re.finditer(pat, text, re.I):
            raw = m.group(1).rstrip(".,")
            val = _parse_number(raw)
            if val and val > 0:
                yield val, cur, m.group(0)


def _parse_number(raw: str):
    raw = raw.strip()
    try:
        if "," in raw and "." in raw:
            # 1.250.000,50 (id) or 1,250.50 (en): last separator is decimal
            if raw.rfind(",") > raw.rfind("."):
                return float(raw.replace(".", "").replace(",", "."))
            return float(raw.replace(",", ""))
        if "," in raw:
            parts = raw.split(",")
            if len(parts[-1]) == 3 and all(len(p) == 3 for p in parts[1:]):
                return float(raw.replace(",", ""))
            return float(raw.replace(",", "."))
        if "." in raw:
            parts = raw.split(".")
            if all(len(p) == 3 for p in parts[1:]):
                return float(raw.replace(".", ""))
            return float(raw)
        return float(raw)
    except ValueError:
        return None


def _find_date(text: str):
    m = re.search(r"\b(20\d{2})[-/](0?[1-9]|1[0-2])[-/](0?[1-9]|[12]\d|3[01])\b", text)
    if m:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = re.search(r"\b(0?[1-9]|[12]\d|3[01])[-/](0?[1-9]|1[0-2])[-/](20\d{2})\b", text)
    if m:
        return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    m = re.search(r"\b(0?[1-9]|[12]\d|3[01])\s+([A-Za-z]+)\s+(20\d{2})\b", text)
    if m and m.group(2).lower() in MONTHS:
        return date(int(m.group(3)), MONTHS[m.group(2).lower()], int(m.group(1)))
    m = re.search(r"\b([A-Za-z]+)\s+(0?[1-9]|[12]\d|3[01]),?\s+(20\d{2})\b", text)
    if m and m.group(1).lower() in MONTHS:
        return date(int(m.group(3)), MONTHS[m.group(1).lower()], int(m.group(2)))
    return None


def parse_receipt(file_id: str, name: str, text: str) -> Receipt:
    r = Receipt(file_id=file_id, name=name)
    body = (name + "\n" + (text or "")).strip()
    low = body.lower()

    # Merchant: first non-empty line that is not a date/amount/header word.
    for line in (text or "").splitlines() or [name]:
        s = line.strip(" #-*")
        if len(s) >= 3 and not re.search(r"\d{4}[-/]\d|^(total|receipt|struk|invoice|nota)\b", s, re.I):
            r.merchant = s[:60]
            break

    d = _find_date(body)
    if d:
        r.when = d.isoformat()
        r.evidence.append(f"date {r.when}")
        r.confidence += 0.3

    cands = list(_amounts(body))
    if cands:
        # Prefer an explicit currency; among those, the largest is the total.
        with_cur = [c for c in cands if c[1]]
        pool = with_cur or cands
        val, cur, raw = max(pool, key=lambda c: c[0])
        r.amount, r.currency = val, cur or "IDR"
        r.evidence.append(f"amount {raw.strip()}")
        r.confidence += 0.4

    best, hits = "other", 0
    for cat, words in CATEGORIES.items():
        n = sum(1 for w in words if w in low)
        if n > hits:
            best, hits = cat, n
    r.category = best
    if hits:
        r.evidence.append(f"category keywords x{hits}")
        r.confidence += min(0.3, 0.15 * hits)

    wm = re.search(r"(?:warranty|garansi)[^\n]{0,40}", low)
    if wm:
        wd = _find_date(wm.group(0)) or (d + timedelta(days=365) if d else None)
        if wd:
            r.warranty_until = wd.isoformat()
            r.evidence.append(f"warranty until {r.warranty_until}")
    r.confidence = round(min(1.0, r.confidence), 2)
    return r


def mark_duplicates(receipts: list[Receipt]) -> list[Receipt]:
    seen = {}
    for r in receipts:
        key = hashlib.sha1(
            f"{r.merchant.lower()}|{r.when}|{r.amount}|{r.currency}".encode()
        ).hexdigest()[:12]
        if key in seen and r.amount > 0:
            r.duplicate_of = seen[key]
        else:
            seen[key] = r.file_id
    return receipts


def fmt_money(amount: float, currency: str) -> str:
    if currency == "IDR":
        return "Rp" + f"{amount:,.0f}".replace(",", ".")
    return f"${amount:,.2f}"


class Ledger:
    def __init__(self, receipts: list[Receipt]):
        self.receipts = mark_duplicates(receipts)

    def totals(self, month: str = "", category: str = ""):
        out = {}
        for r in self.receipts:
            if r.duplicate_of:
                continue
            if month and r.month != month:
                continue
            if category and r.category != category:
                continue
            out[r.currency] = out.get(r.currency, 0.0) + r.amount
        return out

    def by_category(self, month: str = ""):
        out = {}
        for r in self.receipts:
            if r.duplicate_of or (month and r.month != month):
                continue
            key = (r.category, r.currency)
            out[key] = out.get(key, 0.0) + r.amount
        return dict(sorted(out.items(), key=lambda kv: -kv[1]))

    def answer(self, question: str) -> dict:
        q = question.lower()
        month = ""
        for name, num in MONTHS.items():
            if re.search(rf"\b{name}\b", q):
                years = re.findall(r"20\d{2}", q)
                year = years[0] if years else max(
                    (r.when[:4] for r in self.receipts if r.when), default="2026")
                month = f"{year}-{num:02d}"
                break
        category = next((c for c in CATEGORIES if c in q), "")
        cited = [r for r in self.receipts
                 if not r.duplicate_of
                 and (not month or r.month == month)
                 and (not category or r.category == category)]

        if "warrant" in q or "garansi" in q:
            soon = [r for r in self.receipts if r.warranty_until]
            soon.sort(key=lambda r: r.warranty_until)
            lines = [f"{r.merchant} — warranty until {r.warranty_until} ({r.name})"
                     for r in soon] or ["No warranty cards found in your Box yet."]
            return {"answer": "\n".join(lines),
                    "citations": [r.file_id for r in soon]}
        if "duplicate" in q or "duplikat" in q or "double" in q:
            dups = [r for r in self.receipts if r.duplicate_of]
            lines = [f"{r.name} looks like a duplicate of file {r.duplicate_of} "
                     f"({r.merchant}, {fmt_money(r.amount, r.currency)})"
                     for r in dups] or ["No duplicates — your Box is clean."]
            return {"answer": "\n".join(lines),
                    "citations": [r.file_id for r in dups]}
        if "biggest" in q or "largest" in q or "terbesar" in q:
            if not cited:
                return {"answer": "Nothing matches that yet.", "citations": []}
            top = max(cited, key=lambda r: r.amount)
            return {"answer": f"Your biggest {' '.join(x for x in [category, month] if x)} "
                              f"receipt is {top.merchant} at "
                              f"{fmt_money(top.amount, top.currency)} on {top.when} ({top.name}).",
                    "citations": [top.file_id]}
        totals = self.totals(month, category)
        if not totals:
            return {"answer": "I found no receipts matching that in your Box.",
                    "citations": []}
        scope = " ".join(x for x in [category, "in " + month if month else ""] if x) or "in total"
        money = " + ".join(fmt_money(v, c) for c, v in sorted(totals.items()))
        return {"answer": f"You spent {money} on {scope}, across "
                          f"{len(cited)} receipt(s). Duplicates excluded.",
                "citations": [r.file_id for r in cited]}

    def to_csv(self) -> str:
        rows = ["date,merchant,category,amount,currency,warranty_until,duplicate_of,file_id,name"]
        for r in sorted(self.receipts, key=lambda x: x.when):
            rows.append(",".join(str(x) for x in [
                r.when, f'"{r.merchant}"', r.category, r.amount, r.currency,
                r.warranty_until, r.duplicate_of, r.file_id, f'"{r.name}"']))
        return "\n".join(rows) + "\n"

    def summary(self) -> dict:
        return {
            "receipts": [asdict(r) for r in self.receipts],
            "totals": self.totals(),
            "by_category": {f"{c}|{cur}": v for (c, cur), v in self.by_category().items()},
            "duplicates": sum(1 for r in self.receipts if r.duplicate_of),
            "warranties": [asdict(r) for r in self.receipts if r.warranty_until],
        }


class BoxConnector:
    """Talks to Box only through the Sprites connector gateway.

    Discovery order: $BOX_GATEWAY_URL, then `sprite-env connectors find box`.
    The Box token itself is held by Fly.io and never enters this Sprite.
    """

    def __init__(self, gateway: str = ""):
        self.gateway = (gateway or os.environ.get("BOX_GATEWAY_URL", "")).rstrip("/")
        self.discovery = "env" if self.gateway else ""
        if not self.gateway:
            self._discover()

    def _discover(self):
        try:
            out = subprocess.run(
                ["sprite-env", "connectors", "find", "box", "--json"],
                capture_output=True, text=True, timeout=20)
            data = json.loads(out.stdout or "{}")
            conn = data.get("connector") or {}
            if data.get("match") == "connected":
                self.gateway = (conn.get("gateway_base_url") or "").rstrip("/")
                self.discovery = "sprite-env"
            else:
                self.discovery = f"match={data.get('match', 'unknown')}"
        except Exception as exc:  # not on a Sprite / no connector yet
            self.discovery = f"unavailable: {exc.__class__.__name__}"

    @property
    def connected(self) -> bool:
        return bool(self.gateway)

    def call(self, method: str, path: str, payload: dict | None = None):
        if not self.connected:
            raise RuntimeError(f"Box connector not connected ({self.discovery})")
        req = urllib.request.Request(
            self.gateway + path, method=method,
            data=json.dumps(payload).encode() if payload is not None else None,
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = resp.read().decode()
            return json.loads(body) if body else {}

    def list_folder(self, folder_id: str = "0", limit: int = 100):
        data = self.call(
            "GET", f"/2.0/folders/{folder_id}/items?limit={limit}"
                   "&fields=id,name,type,description,created_at,modified_at")
        return data.get("entries", [])

    def file_text(self, file_id: str) -> str:
        """Best-effort text: Box description first, then download for .txt/.md."""
        info = self.call("GET", f"/2.0/files/{file_id}?fields=id,name,description")
        text = info.get("description") or ""
        if info.get("name", "").lower().endswith((".txt", ".md", ".csv")):
            try:
                req = urllib.request.Request(
                    f"{self.gateway}/2.0/files/{file_id}/content")
                with urllib.request.urlopen(req, timeout=30) as resp:
                    text += "\n" + resp.read().decode(errors="replace")[:20000]
            except Exception:
                pass
        return text

    def ensure_folder(self, name: str, parent_id: str = "0") -> str:
        for e in self.list_folder(parent_id):
            if e.get("type") == "folder" and e.get("name") == name:
                return e["id"]
        created = self.call("POST", "/2.0/folders",
                            {"name": name, "parent": {"id": parent_id}})
        return created["id"]

    def organize(self, ledger: Ledger) -> list[dict]:
        """File each receipt into KotakAjaib/<month>/<category> in Box."""
        root = self.ensure_folder("KotakAjaib")
        actions = []
        for r in ledger.receipts:
            month_id = self.ensure_folder(r.month, root)
            cat_id = self.ensure_folder(r.category, month_id)
            self.call("PUT", f"/2.0/files/{r.file_id}",
                      {"parent": {"id": cat_id},
                       "description": (f"KotakAjaib: {r.merchant} | {r.when} | "
                                       f"{fmt_money(r.amount, r.currency)} | "
                                       f"{r.category}")})
            actions.append({"file_id": r.file_id, "moved_to":
                            f"KotakAjaib/{r.month}/{r.category}"})
        return actions


def load_demo_receipts(sample_dir: str) -> list[Receipt]:
    out = []
    for i, name in enumerate(sorted(os.listdir(sample_dir))):
        path = os.path.join(sample_dir, name)
        if os.path.isfile(path):
            with open(path, encoding="utf-8", errors="replace") as fh:
                out.append(parse_receipt(f"demo-{i+1}", name, fh.read()))
    return out


def load_box_receipts(box: BoxConnector, folder_id: str = "0") -> list[Receipt]:
    out = []
    for e in box.list_folder(folder_id):
        if e.get("type") == "file":
            out.append(parse_receipt(e["id"], e["name"], box.file_text(e["id"])))
    return out


def discover_connector(provider: str) -> dict:
    """Return {'connected': bool, 'gateway': str, 'match': str} for a provider.

    Asks the Sprites gateway which connections this Sprite may use; the
    gateway base URL is http://sprite.internal/v1/gateway/<provider>/<id>
    and provider API paths hang off it. Credentials stay with Fly.io.
    """
    try:
        req = urllib.request.Request("http://sprite.internal/v1/gateway/list")
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode() or "{}")
        for conn in data.get("connections", []):
            if conn.get("provider") == provider:
                gateway = (conn.get("gateway_base_url") or
                           f"http://sprite.internal/v1/gateway/"
                           f"{provider}/{conn['id']}").rstrip("/")
                return {"connected": True, "gateway": gateway,
                        "match": "connected"}
        return {"connected": False, "gateway": "", "match": "not_connected"}
    except Exception as exc:
        return {"connected": False, "gateway": "",
                "match": f"unavailable: {exc.__class__.__name__}"}


class GitHubConnector:
    """Publishes the receipt ledger to GitHub through the Sprites gateway.

    The GitHub token is held by Fly.io and never enters this Sprite.
    KotakAjaib uses it as its memory: every organize run opens/updates a
    ledger issue in the project repo, so the agent's findings survive
    even while the Sprite sleeps.
    """

    def __init__(self, repo: str = "chy-onchain/kotakajaib"):
        self.repo = repo
        found = discover_connector("github")
        self.gateway = found["gateway"]
        self.discovery = found["match"]

    @property
    def connected(self) -> bool:
        return bool(self.gateway)

    def call(self, method: str, path: str, payload: dict | None = None):
        if not self.connected:
            raise RuntimeError(f"GitHub connector not connected ({self.discovery})")
        req = urllib.request.Request(
            self.gateway + path, method=method,
            data=json.dumps(payload).encode() if payload is not None else None,
            headers={"Content-Type": "application/json",
                     "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = resp.read().decode()
            return json.loads(body) if body else {}

    def sync_ledger(self, ledger: Ledger) -> dict:
        totals = " + ".join(fmt_money(v, c)
                             for c, v in sorted(ledger.totals().items()))
        lines = [f"KotakAjaib ledger — {len(ledger.receipts)} receipts, "
                 f"total {totals}, {ledger.summary()['duplicates']} duplicate(s).",
                 "", "| date | merchant | category | amount |",
                 "|---|---|---|---|"]
        for r in sorted(ledger.receipts, key=lambda x: x.when):
            lines.append(f"| {r.when} | {r.merchant} | {r.category} | "
                         f"{fmt_money(r.amount, r.currency)} |")
        issue = self.call("POST", f"/repos/{self.repo}/issues",
                          {"title": "KotakAjaib ledger sync",
                           "body": "\n".join(lines)})
        return {"issue_url": issue.get("html_url", ""),
                "issue_number": issue.get("number")}


class SlackConnector:
    """Reports the ledger to Slack through the Sprites gateway.

    KotakAjaib lives on its Sprite and sleeps between questions; when it
    organizes receipts it posts the summary to the owner's Slack so the
    result finds the human instead of waiting to be checked. The Slack
    token is held by Fly.io and never enters this Sprite.
    """

    def __init__(self):
        found = discover_connector("slack_bot")
        if not found["connected"]:
            found = discover_connector("slack")
        self.gateway = found["gateway"]
        self.discovery = found["match"]

    @property
    def connected(self) -> bool:
        return bool(self.gateway)

    def call(self, method: str, path: str, payload: dict | None = None):
        if not self.connected:
            raise RuntimeError(f"Slack connector not connected ({self.discovery})")
        req = urllib.request.Request(
            self.gateway + path, method=method,
            data=json.dumps(payload).encode() if payload is not None else None,
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = resp.read().decode()
            return json.loads(body) if body else {}

    def first_channel(self) -> str:
        data = self.call("GET", "/conversations.list?types=public_channel&limit=20")
        channels = data.get("channels", [])
        for ch in channels:
            if ch.get("is_member"):
                return ch["id"]
        return channels[0]["id"] if channels else ""

    def report_ledger(self, ledger: Ledger) -> dict:
        totals = " + ".join(fmt_money(v, c)
                             for c, v in sorted(ledger.totals().items()))
        cats = ", ".join(f"{c} {fmt_money(v, cur)}"
                         for (c, cur), v in list(ledger.by_category().items())[:4])
        text = (f"📦 KotakAjaib filed {len(ledger.receipts)} receipts "
                f"(total {totals}; {ledger.summary()['duplicates']} duplicate). "
                f"Top categories: {cats}. Ask me on my Sprite URL.")
        channel = self.first_channel()
        if channel:
            try:
                self.call("POST", "/conversations.join", {"channel": channel})
            except Exception:
                pass
        if not channel:
            raise RuntimeError("no Slack channel available")
        out = self.call("POST", "/chat.postMessage",
                        {"channel": channel, "text": text})
        return {"channel": channel, "ok": bool(out.get("ok")),
                "ts": out.get("ts", "")}
