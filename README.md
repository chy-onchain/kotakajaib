# KotakAjaib — the receipt goblin that lives on a Sprite

*Kotak ajaib* is Indonesian for "magic box". This one is a personal agent
that lives on a [Fly.io Sprite](https://fly.io/sprites), tidies receipts,
invoices and warranty cards, answers questions about your spending, and
reports its ledger to Slack through a **Sprites connector** — the Slack
credential is held by Fly.io and never enters the Sprite.

Built for **Fly.io Hack-mas 2026** (26 Dec 2026 – 1 Jan 2027).
Live demo: https://kotakajaib-call3.sprites.app

## What it does

1. **Reads receipts** (Indonesian and English formats, IDR and USD) and
   extracts merchant, date, amount, category, and warranty expiry —
   deterministically, with evidence for every field. No paid model API,
   so it runs inside the Fly.io welcome credit.
2. **Flags duplicates** (same merchant + date + amount) and **warranties**
   before they expire.
3. **Answers questions** — *"How much did I spend on transport in December
   2026?"*, *"Any duplicates?"*, *"Which warranties do I have?"* — with
   citations to the source files, plus a downloadable CSV ledger.
4. **Reports to Slack** through the Sprites Slack Bot connector: the agent
   discovers the connector gateway itself
   (`GET http://sprite.internal/v1/gateway/list`), finds the `slack_bot`
   connection granted to Sprites with name prefix `kotakajaib`, and posts
   the ledger to `#all-kotakajaib`. No Slack token exists on the Sprite;
   `/healthz` proves it live: `{"slack_connected": true, ...}`.
5. **Box and GitHub ready**: the same gateway discovery drives a Box
   connector client (file receipts into `KotakAjaib/<month>/<category>`,
   stamp descriptions) and a GitHub ledger sync. Without those connected
   it serves clearly-labeled demo data from `samples/`.
6. Has an **ugly sweater mode**, because Hack-mas.

## Why a Sprite

The agent sleeps when nobody is asking it anything, wakes on the next
HTTP request with its files intact, and can be checkpointed before it
reorganizes anything. Your receipts never live on your laptop, and your
Slack/Box/GitHub keys never live on the Sprite.

## Run it

Python 3 stdlib only, nothing to install:

```sh
python3 server.py            # PORT=8080 by default
open http://localhost:8080
```

On a Sprite, connect Slack (Bot) in the Fly.io dashboard under
Connectors, grant access to the Sprite (name prefix `kotakajaib`),
invite the Sprites Bot to your channel, then click
**Report ledger to Slack** in the UI or `POST /api/report-slack`.

## Layout

- `agent.py` — extraction, duplicate/warranty logic, Q&A, connector clients
- `server.py` — stdlib web UI + JSON API (`/api/summary`, `/api/ask`,
  `/api/organize`, `/api/report-slack`, `/api/sync-github`,
  `/api/ledger.csv`, `/healthz`)
- `samples/` — synthetic Indonesian receipts used for the demo
- `tests/` — parser and ledger tests

## Demo script (60 seconds)

1. Open the demo — the badge says **LIVE: Slack connector connected**.
2. Ask *"How much did I spend on transport in December 2026?"* →
   Rp148.500 with cited receipts.
3. Ask *"Any duplicates?"* → the double-uploaded coffee receipt is caught.
4. Click **Report ledger to Slack** → the ledger lands in
   `#all-kotakajaib`, posted through the connector.
5. Toggle ugly sweater mode. Obviously.
