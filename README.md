# perp-desk

A small multi-agent perp trading desk on **Hyperliquid**:
- LLM agents propose trades.
- A plain-code risk gate can say no.
- Orders go to Hyperliquid testnet, mainnet or a paper venue.
- A Next.js app with a chat copilot runs it.

The model tier (free or paid) and the network (paper, testnet or mainnet) are settings, not code changes.

Deliverables: [DECISIONS.md](DECISIONS.md) · [Results](docs/RESULTS.md) · [Testnet evidence](docs/TESTNET_EVIDENCE.md) · [Demo video](https://drive.google.com/drive/folders/1LUWZ54Gz8P8ftF6J2KI9SujQ58xN4I3Z?usp=sharing) ([shot list](docs/DEMO.md)) · [API contract](docs/API.md)

## Quick start

**Requirements:** Docker Desktop, running ([Mac](https://docs.docker.com/desktop/setup/install/mac-install/) ·
[Windows](https://docs.docker.com/desktop/setup/install/windows-install/) · [Linux](https://docs.docker.com/engine/install/)),
and about 3 GB of disk. Nothing else: Python, Node and Postgres run inside the containers. On Windows, run the
commands below in a WSL terminal (Docker Desktop → Settings → Resources → WSL integration on).

### Option A: one command (recommended)

```bash
git clone https://github.com/chai-and-commits/perp-desk.git && cd perp-desk
./setup.sh
```

`setup.sh` asks two or three questions and does the rest:
1. Checks Docker. If it is missing, it gives the install link for your OS (or installs it, if you agree).
2. Writes `.env`: a random admin password and session secret, your LLM key, and the network.
3. Builds and starts Postgres, the API, the worker and the web app.
4. Loads 30 days of candles and funding for BTC, ETH and SOL from Hyperliquid (public data, no key).
5. On testnet, runs a read-only check of your Hyperliquid account.
6. Prints the URL and the login.

Then open http://localhost:3000. `./setup.sh --yes` skips the questions (paper, free model, and
`OPENROUTER_API_KEY` from your shell if it is set). Running it again is safe.

### Option B: manual, `docker compose up`

If the script does not suit your machine, these are the only steps:

```bash
git clone https://github.com/chai-and-commits/perp-desk.git && cd perp-desk
cp .env.example .env          # optional: set OPENROUTER_API_KEY for agent runs and chat
docker compose up --build     # Postgres :5433, API :8000, worker, web :3000
```

Open http://localhost:3000 and log in with `admin` / `change-me` (from `.env`). This runs on the paper venue
and the free model with no paid key and no venue key. The worker loads the last 30 days of history by itself
on first start (about 30 seconds; `DESK_AUTO_BACKFILL_DAYS` changes it). To load it by hand instead:
`docker compose exec api python -m desk.cli.backfill --days 30`.

For testnet by hand: set `DESK_NETWORK=testnet`, the two `HL_TESTNET_*` keys, and a real
`DESK_ADMIN_PASSWORD` and `DESK_SESSION_SECRET` in `.env` (the API refuses the placeholders off paper),
then `docker compose up -d` and `docker compose exec api python -m desk.cli.venue_check --network testnet`.

### What you need to bring
| | Needed? |
|---|---|
| LLM key | Only for agent runs and the chat. A free OpenRouter key: https://openrouter.ai/settings/keys. Without it, data, desk, gate, kill switch and paper trading still work. |
| Hyperliquid account | **No, for paper** (the default): a simulated venue on live Hyperliquid prices. **Yes, for testnet**: an account address and an API (agent) wallet key from app.hyperliquid-testnet.xyz → More → API, plus test USDC from its faucet. The main wallet key is never used. |
| Anthropic key | Only for the paid model profile. |

On a fresh install the chop score shows a dash for the first 24 hours: it needs open interest from 24 hours ago,
which the worker starts recording on first start.

### If something goes wrong
| Symptom | Fix |
|---|---|
| `Cannot connect to the Docker daemon` | Start Docker Desktop and wait until it says running. |
| `port is already allocated` (3000, 8000 or 5433) | Stop whatever uses that port, then run again. |
| Login fails with "origin not allowed" | You opened the app on another host or port: add it to `DESK_ALLOWED_ORIGINS` in `.env`, then `docker compose up -d`. |
| Agent run fails at once | No LLM key, or the free model's daily limit: set `OPENROUTER_API_KEY` in `.env`, then `docker compose up -d`. |
| Anything else | `docker compose logs -f api worker web`. `docker compose down -v` resets everything, including data. |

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
