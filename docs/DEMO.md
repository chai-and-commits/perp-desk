# Demo video (5–8 min)

Link: https://drive.google.com/drive/folders/1LUWZ54Gz8P8ftF6J2KI9SujQ58xN4I3Z?usp=sharing

## What the recorded video shows
Recorded on the **paper** venue with the free OpenRouter models (no funded testnet wallet was available in time).
Paper uses the same risk gate, OMS, state machine and live Hyperliquid prices; only the final submit differs.

| Required scene | In the video |
|---|---|
| Full run, analysis to fill | Yes: live agent pipeline on BTC, PM resizes, approval, fill (paper) |
| Approval | Yes: size edited, gate re-checked 14/14, approved |
| Gate rejection | Yes: ETH $5,000 rejected, shown in History → audit log |
| Kill switch | Yes: engaged from the UI, open order cancelled, CLI order blocked, re-armed |
| Chat reading and acting | Yes: exposure and funding answered from tools; "cut BTC in half" → confirm card → filled |
| Restart that reconciles | Not recorded. Startup reconcile and `python -m desk.cli.reconcile` are covered by tests |
| Free ↔ paid model switch | Yes: Admin, header updates live |
| Mainnet lock holding | Yes: red LOCKED banner; CLI order refused on `mainnet_lock` |

Testnet signing was verified separately; see [TESTNET_EVIDENCE.md](TESTNET_EVIDENCE.md).

## Model-call budget (free tier: 50 OpenRouter requests a day)
Only three scenes call a model. Everything else is plain code and costs nothing.

| Scene | Model calls |
|---|---|
| 1. Agent run | ~13–16 |
| 5a. Chat read | ~2–3 |
| 5b. Chat write | ~2–3 |
| **Total** | **~20**, which leaves room for one retake |

Don't run `make eval` or extra analyses on the recording day.

## Before recording
- `.env`: `OPENROUTER_API_KEY`, the testnet keys (see [TESTNET_EVIDENCE.md](TESTNET_EVIDENCE.md)), and
  `DESK_NETWORK=testnet`. Optional for scene 8: `HL_MAINNET_ACCOUNT_ADDRESS` (public address only, no key).
- Run `python -m desk.cli.venue_check --network testnet` and check every line says `ok`.
- Start `make api`, `make worker` and `make web`, then log in at http://localhost:3000.
- Let the worker run at least 2 minutes so the live price snapshots are fresh.
- Terminal ready in `backend/` with the venv active.

## Script (narration ideas in italics)
1. **Full testnet run** (Runs → New analysis, BTC). Show the pipeline filling in live: 3 analysts in
   parallel → bull/bear rounds → research manager → trader → 3 risk voices → PM.
   Click an agent card to show its report citing fact ids.
   *Every number comes from a fact sheet built in code. The chop score is computed in code, not by a model.*
2. **Approval ticket** (Approvals). Show the evidence with source rows and each gate check on its own line.
   Edit the size (e.g. 600 → 300), approve, confirm. Then on Desk: the fill, plus the stop and TP resting
   on the venue. Show the same orders in the Hyperliquid testnet UI.
3. **Gate rejection**:
   `python -m desk.cli.propose --symbol ETH --side buy --notional 5000`.
   `max_order_notional`, `max_position` and `max_total_exposure` fail, with their reasons. Show it in
   History → audit log. *No model can override this; it's a pure function.*
4. **Kill switch**: header **Kill switch**, then confirm. Open orders are cancelled.
   Try `python -m desk.cli.propose --symbol SOL --side buy --notional 50`: the `kill_switch` check fails.
   Then re-arm with `make rearm` (CLI, which works with the LLM provider down) or Admin.
5. **Chat** (Chat button):
   a. "What is my exposure right now, and what has funding cost me?" The answer cites tool results.
   b. "Cut my BTC position in half." A confirm card appears with a gate preview. Click Confirm and the
      reduce order fills. *Chat can only propose; the button redeems a one-time token.*
6. **Crash and reconcile**: approve a limit order far from the market so it rests. Stop the API (Ctrl+C),
   cancel that order in the Hyperliquid testnet UI, then restart with `make api`. The startup reconcile
   logs the difference and fixes the local order. Also run `python -m desk.cli.reconcile`.
7. **Model profile switch**: Admin → Model profile `paid` and back to `free`, or
   `python -m desk.cli.admin set-profile paid`. The status bar shows the change. Models per role come
   from `config/models.yaml`, so this is config, not code.
8. **Mainnet**: Admin → switch network to `mainnet` (type the name to confirm). The status bar turns red
   and shows MAINNET, LOCKED. The Desk reads the account (read-only, needs only the public address).
   `python -m desk.cli.propose --symbol BTC --side buy --notional 20` fails on `mainnet_lock`.
   Switch back to testnet.
