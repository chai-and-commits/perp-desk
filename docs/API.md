# API contract (FastAPI, port 8000)

Shared by backend and web agents. JSON everywhere; timestamps ISO-8601 UTC; money as numbers.
Auth: `POST /api/auth/login {username,password}` sets an httpOnly signed cookie `desk_session`.
**Every non-GET endpoint requires the cookie** (401 otherwise). GETs also require it except `/api/health`.
Web calls the API through a Next.js rewrite (`/api/*` → `API_URL/api/*`) so the cookie is same-origin.
Every response that relates to trading includes `network`.

Security notes:
- Non-GET requests whose `Origin` header is not in `DESK_ALLOWED_ORIGINS` get **403** (CSRF guard; every
  `localhost` port counts as the same site for SameSite cookies). Requests with no `Origin` (CLI, curl) pass.
- Login: 5 **failed** attempts per client per minute, then 429. Successful logins do not count.
- The API refuses to boot on testnet/mainnet with the shipped default `DESK_ADMIN_PASSWORD` /
  `DESK_SESSION_SECRET` (or a secret under 32 chars), and `POST /api/admin/network` refuses to leave paper (409).
- Order errors: 423 when the kill switch / network lock refuses, 409 for a bad order state or input
  (e.g. intent already approved, no open position), 502 when the venue fails.
- Known gap: logout only deletes the cookie (tokens are stateless, valid up to 12h).

## Status (on every screen)
- `GET /api/health` → `{ok, db, llm_provider_ok}`
- `GET /api/status` → `{network, model_profile, kill_engaged, trading_unlocked, mode: "approval"|"auto", mainnet_locked, feeds: [{feed, symbol, status, last_msg_at, age_s}], open_gaps: n, symbols: [...]}`

## Runs (C2, C5 run view)
- `POST /api/runs {symbol, as_of?}` → `{run_id}` (starts pipeline in background)
- `GET /api/runs?limit=50` → `[{id, symbol, network, status, outcome, model_profile, cost_usd, tokens_in, tokens_out, started_at, finished_at, as_of}]`
- `GET /api/runs/{id}` → `{run, steps: [agent_steps rows], intent: intents row | null, gate: gate_decisions row | null, chop_score}`
- `GET /api/runs/{id}/stream` → 404 for an unknown run (or one on another network), else **SSE** of DeskEvent JSON for that run (`agent.started`, `agent.token`, `agent.done`, `run.intent`, `run.no_trade`, `gate.result`, `run.failed`, `run.completed`)

## Global stream
- `GET /api/stream` → **SSE** of all DeskEvents (order.update, fill, kill_switch, feed.status, alert, run.*)
  - Events published in the worker (fill sync's `fill` / `order.update`) reach this stream over Postgres
    LISTEN/NOTIFY: `desk.events.publish()` also sends `pg_notify('desk_events', ...)` and the API lifespan runs
    a listener that re-publishes locally (skipping its own notifications, so no double delivery). Events over
    the 8KB NOTIFY limit go through the `event_overflow` table. Best effort: events sent while the listener is
    reconnecting are lost, so the UI still polls orders and fills. `DESK_EVENTS_PG=0` turns the transport off.

## Approvals (C3/C5 ticket)
- `GET /api/approvals` → `[{intent, evidence, gate: {passed, checks:[{name,passed,detail,limit,value}]}, run_id}]` (status = pending_approval)
- `POST /api/approvals/{intent_id}/approve {notional_usd?}` → re-runs the gate with edited size, submits → `{order_id, gate}`
- `POST /api/approvals/{intent_id}/reject {reason}`

## Desk (C5 desk view)
- `GET /api/desk` → `{network, equity_usd, margin_used, positions: [{symbol, size, side, entry_px, mark_px, liquidation_px, unrealized_pnl, funding_paid, leverage, notional_usd}], open_orders: [...], stale: bool, as_of}`
- `GET /api/orders?limit=100&state=` → orders rows (+ `events` when `?include=events`)
- `GET /api/orders/{id}` → `{order, events, fills, gate}`
- `GET /api/fills?since=&limit=` → fills rows
- `POST /api/positions/{symbol}/reduce {fraction}` → goes through the gate → `{order_id, gate}`

## History (C5)
- `GET /api/audit?limit=200&action=` → audit_log rows
- `GET /api/metrics/latency` → `{p50_ms, p95_ms, count, histogram: [{bucket_ms, count}]}`
- `GET /api/metrics/costs` → `[{run_id, model_profile, cost_usd, tokens_in, tokens_out, duration_s}]` + totals
- `GET /api/data/health` → `{feeds: [...], gaps: [{dataset, symbol, gap_start, gap_end}]}`
- `GET /api/market/{symbol}?as_of=` → `{snapshot, funding: [...], candles: [...]}` (as-of safe)

## Control (operator only — never reachable from agents or chat tools)
- `POST /api/kill {flatten: bool}` → cancels all open orders, optional flatten, blocks new orders
- `POST /api/kill/rearm`
- `POST /api/admin/mode {mode}` (mainnet forces approval)
- `POST /api/admin/network {network, confirm: "<network name typed>"}` → switches active network (mainnet comes up locked)
- `POST /api/admin/unlock-mainnet {confirm: "UNLOCK MAINNET"}`
- `POST /api/admin/model-profile {profile}`
- `GET /api/limits` → active network limits (read-only)

## Chat (C6)
- `POST /api/chat {messages: [{role, content}]}` → **SSE**: `{type:"token", text}`, `{type:"tool_call", name, args}`, `{type:"tool_result", name, result, sources:[{kind:"run"|"order"|"row", id, label, href}]}`, `{type:"confirm", token, action, summary, params, gate_preview}`, `{type:"done"}`
- `POST /api/chat/confirm {token}` → executes the pending write (same gate) → `{ok, result}`. Token is server-issued, single-use, 5-min expiry. A typed "yes" never executes anything.
- `POST /api/chat/cancel {token}`

## DeskEvent shape
`{type, network, run_id?, order_id?, data: {...}, ts}`
