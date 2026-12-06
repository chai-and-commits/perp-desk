# perp-desk

A small multi-agent perp trading desk on **Hyperliquid**:
- LLM agents propose trades.
- A plain-code risk gate can say no.
- Orders go to Hyperliquid testnet, mainnet or a paper venue.
- A Next.js app with a chat copilot runs it.

The model tier (free or paid) and the network (paper, testnet or mainnet) are settings, not code changes.

Deliverables: [DECISIONS.md](DECISIONS.md) · [Results](docs/RESULTS.md) · [Testnet evidence](docs/TESTNET_EVIDENCE.md) · [Demo video](https://drive.google.com/drive/folders/1LUWZ54Gz8P8ftF6J2KI9SujQ58xN4I3Z?usp=sharing) ([shot list](docs/DEMO.md)) · [API contract](docs/API.md)

## Quick start (paper venue, free model, no venue key, no paid key)

```bash
cp .env.example .env          # add OPENROUTER_API_KEY (free at openrouter.ai) for agent runs and chat
docker compose up --build     # Postgres :5433, API :8000, worker, web :3000
docker compose exec api python -m desk.cli.backfill --days 30   # 30d candles + funding, BTC/ETH/SOL
```

Open http://localhost:3000 and log in with `DESK_ADMIN_USER` / `DESK_ADMIN_PASSWORD` from `.env`.
Without an LLM key everything except LLM runs and chat still works: data, desk, gate, kill switch and
paper trading.

### Local development
```bash
make db                       # Postgres only
cd backend && python -m venv .venv && .venv/bin/pip install -e '.[dev]' && cd ..
make migrate && make backfill
make api      # FastAPI on :8000 (runs reconciliation on start)
make worker   # WS market data, RSS news, gap/stale detection, fill sync, decision scoring
make web      # Next.js on :3000 (cd web && pnpm install first)
```

## Switching profiles (operator only; agents and chat cannot do this)
| What | How |
|---|---|
| Model profile | `DESK_MODEL_PROFILE=free\|free_groq\|paid` in `.env`, or Admin screen, or `python -m desk.cli.admin set-profile paid`. Each role's model is set in [`config/models.yaml`](config/models.yaml). |
| Network | `DESK_NETWORK=paper\|testnet\|mainnet` in `.env`, or Admin screen (type the network name to confirm), or `python -m desk.cli.admin set-network testnet`. |
| Mainnet unlock | Mainnet always starts **locked**. To unlock: Admin screen and type `UNLOCK MAINNET`, or `python -m desk.cli.admin unlock-mainnet`. Mainnet then runs in approval mode with its own tighter limits. |
| Limits | Per network in [`config/networks.yaml`](config/networks.yaml). |
| Approval / auto | Admin screen or `python -m desk.cli.admin set-mode auto`. Approval is the default; mainnet refuses auto. |

Testnet needs `HL_TESTNET_ACCOUNT_ADDRESS` (your main address) and `HL_TESTNET_AGENT_PRIVATE_KEY`, an
**API/agent wallet** key from app.hyperliquid-testnet.xyz → API. The main wallet key is never used.
Only the keys for the active network are loaded. The API refuses to start on testnet/mainnet with the
shipped placeholder `DESK_ADMIN_PASSWORD` / `DESK_SESSION_SECRET` (paper is fine); generate a secret with
`python -c "import secrets; print(secrets.token_urlsafe(48))"`.

## Common commands
```bash
make test                         # unit + DB tests (gate, state machine, rounding, idempotency, backfill, ...)
make eval                         # chat copilot eval suite on free and paid tiers → pass rate, latency, cost
python -m desk.cli.run --symbol BTC [--as-of 2026-12-05T12:00:00Z] [--profile paid]
make kill ARGS=--flatten          # kill switch from the CLI (works with the LLM provider down)
make rearm
python -m desk.cli.reconcile      # local vs venue reconciliation report
python -m desk.cli.venue_check --network testnet [--order-test]   # pre-flight: keys, agent approval, account
python -m desk.cli.report --write docs/RESULTS.md
```

## Layout
- `backend/desk/data`: market data, C1
- `backend/desk/agents` and `backend/desk/llm`: agent pipeline and LLM providers, C2
- `backend/desk/risk`: risk gate, kill switch, operator controls, C3
- `backend/desk/execution`: venues (paper and Hyperliquid), OMS, reconcile, C4
- `backend/desk/api` and `backend/desk/alerts`: FastAPI with SSE, and Discord alerts
- `backend/desk/chat` and `backend/evals`: chat copilot and its evals, C6
- `web/`: Next.js app, C5

## How AI tools were used
The build was planned by one model and then split across ~20 coding agents working in parallel on
`feat/*` branches. Each agent owned one folder and coded against shared contracts written first:
schema, types, venue and LLM protocols, and the API document. Branches were merged with `--no-ff`
merge commits, so the history shows how the work was split.

Where the agents were wrong is recorded in [docs/AI_NOTES.md](docs/AI_NOTES.md).

## Known gaps
See "What we cut and known gaps" in [DECISIONS.md](DECISIONS.md).
