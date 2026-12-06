# Decisions

## Architecture

```
                 ┌──────────────── LLM agents (desk/agents, desk/llm) ─────────────────┐
  as-of facts →  │ Analysts ×3 ∥ → Bull/Bear (≤2 rounds) + Research Mgr → Trader →      │
  (desk/data)    │ Risk debate ×3 ∥ → Portfolio Mgr (sees scored past decisions)        │
                 └───────────────────────────────┬──────────────────────────────────────┘
                                                 │ OrderIntent | NoTrade   (typed, validated)
  ┌──────────── plain code: nothing above can override ───────────────────────────────┐
  │ Risk gate (desk/risk/gate.py) → approval ticket / auto → OMS state machine          │
  │ (desk/execution/oms.py, orders.py) → Venue: Paper | Hyperliquid testnet | mainnet   │
  │ Kill switch + mainnet lock (desk/risk/kill.py, control.py)   Reconcile + fill sync  │
  └───────────────────────────────┬────────────────────────────────────────────────────┘
  WS + REST market data, RSS news ┘→ Postgres (runs, steps, intents, gate decisions, orders,
                                      order events, fills, audit log) → FastAPI + SSE → Next.js
                                      (run view, desk, approvals, history, admin, chat copilot)
```

One Python package (`backend/desk`): `data` (C1), `agents` + `llm` (C2), `risk` (C3), `execution` (C4),
`api` + `alerts` (C5), `chat` + `evals` (C6). The web app is a separate Next.js app that only talks to
FastAPI through a same-origin proxy, so keys never reach the browser. One `worker` process runs the
feeds, gap detection, fill sync and decision scoring. The API process runs reconciliation on start.

## Where the agent design departs from the reference
- **Facts are gathered in code, not by LLM tool calls.** Each analyst gets a numbered fact sheet
  (`[F3] funding 7d z-score = 2.4 (funding|ETH|…)`) built from as-of tools, and must cite fact ids.
  Free models are weak at tool calling, so this makes runs reliable on Llama. It also makes every number
  traceable, because the evidence on an intent is a list of `{label, value, source_table, source_id}`.
- **Trader prices are checked in code.** The limit price must be within 0.5% of mark, and the stop
  between 0.5× and 3× ATR. If not, the Trader gets one repair prompt; after that, code computes the
  levels itself and the run says so.
- **Anti-"no view" rule for the Research Manager.** It must pick long or short unless conviction is
  below 0.35 or the chop score is `extreme`, and it has to cite facts either way. "No trade" stays a
  first-class outcome.
- **Risk debate:** we kept all three voices but run them in parallel on the small model. They are cheap
  and give the PM the arguments for a resize. The *limits* live only in the gate.
- **No LangGraph.** A plain-Python pipeline with a thread pool is easier to explain, test and budget.

## The C2 score: "chop score"
The hunch is "chopped up when funding is extreme and OI is still climbing". The score is computed in
`desk/agents/chop.py`, stored on every run (`runs.chop_score`) and shown to every agent:
- `F` = clip(|z|/3, 0, 1), where z is current hourly funding against its trailing 7-day mean/std.
  F = 1 when annualized |funding| > 50%.
- `O` = clip(OI change over 24h / 10%, 0, 1), and 0 when OI is falling.
- `C` = 1 − |net move| / Σ|moves| over the last 24 hourly closes (choppiness, inverse efficiency ratio).
- **score = 100 · F · O · (0.5 + 0.5·C)**, labelled calm <33, elevated <66, extreme ≥66. The
  crowded side is the sign of funding.

The formula multiplies rather than adds, so the score is high only when *both* conditions hold.
Missing or stale data returns `None` with a reason; nothing is invented. The PM sees
`avg_net_pnl_when_chop_extreme` from scored past decisions, so the desk can check whether the hunch
holds.

**Decision scoring:** every approved or resized decision is scored after a 4h horizon. Net PnL =
gross − 2×taker fee − funding over the horizon. No-trade runs are scored too, by the move they
avoided.

## Trade-offs
- **Gate:** the gate is a pure function with every check reported, including the ones after the first
  failure. The approval ticket shows each line. The kill switch blocks every gated order, so flatten
  uses its own reduce-only path.
- **Idempotency:** client order ids are derived from intent id + leg. A retry after a timeout first
  queries the order by cloid, so it never places a second order. A `UNIQUE(network, client_order_id)`
  constraint backs this.
- **Stops:** stops rest on Hyperliquid as reduce-only trigger orders placed right after the entry ack.
  If the stop fails, the entry is flattened. A position without a stop is the worse failure.
- **Network isolation:** one `network` column on every trading row. Only the active network's agent
  key is ever loaded. Market data always comes from public mainnet; gate prices come from the order's
  own venue.
- **Chat writes:** a chat write is only a *proposal*. The server issues a single-use, 5-minute
  confirm token, and only the UI card's button redeems it. No chat tool exists for limits, network,
  mode, mainnet unlock or config.

## Access and roles (today: one operator login)
Every non-GET route needs the signed session cookie, and a test enumerates all routes to prove it.
To add roles:
- Add a `users(role)` table and a `require_role(...)` dependency.
- **viewer:** GETs only.
- **trader:** runs, approvals, reduce, kill.
- **admin:** network, mainnet unlock, mode, model profile, limits.
- Unlocking mainnet would need two admins.

## What we cut
- Stretch goals.
- Multi-user roles.
- Historical OI backfill. Hyperliquid has no OI history endpoint, so OI history starts when the worker
  starts and the chop score's OI leg is `None` until 24h of snapshots exist.
- TWAP and slicing.
- A replay harness.

## Before unlocking mainnet with real size
1. Run testnet soak for days: reconcile should show zero unexplained differences, and every position
   should have a resting stop on the venue.
2. Put limits on real numbers: daily loss sized to the account, exposure caps, and a price band
   checked against the venue's own oracle as well as mark.
3. Rehearse the kill switch and flatten on testnet with the LLM provider unplugged.
4. Use a new agent wallet with no withdraw rights, keep keys in a secret manager, and rotate them.
5. Fire alerts to a channel someone watches, and run a staffed approval rota.
6. Do a latency/nonce review under concurrent orders, and review the rounding table for every symbol.
7. Run evals ≥ 95% on the chosen model, and require human approval for all orders for the first week.
