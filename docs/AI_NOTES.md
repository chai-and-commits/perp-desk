# How AI was used, and where it was wrong

## Setup
One planning model read the brief and wrote the shared contracts first:
- the schema (`001_init.sql`)
- `desk/types.py`
- the `Venue` and `LLM` protocols
- `docs/API.md`
- `config/*.yaml`

It then split the build into ~20 `feat/*` branches. Each branch went to a coding agent in its own git worktree: stronger models for risk, execution and the agent pipeline, faster models for UI, alerts and docs. Every agent owned one folder, used its own test database, and could not edit the contracts without saying so. Branches were merged into `main` with `--no-ff`, and I fixed the integration seams by hand.

## Where it helped
- **Parallel build.** Data, risk, execution, agents, API, chat, evals and four UI areas were written at the same time against the same contracts. Merges had no textual conflicts because folder ownership was strict.
- **Tests written alongside the code.** Agents wrote tests next to the code: gate property tests, state-machine transitions, cloid idempotency, rounding tables and an auth test over every route. There are about 380 tests.
- **Boring correctness work.** This covered the Hyperliquid rounding rules (`szDecimals`, 5 significant figures), backfill paging and gap detection, and SSE replay-then-live without missing events.

## Where it was wrong (and how it was caught)
| What the agent did | How we caught it | Fix |
|---|---|---|
| Paid-model pricing in config was copied from an older model ($3/$15 per M tokens) | LLM-layer agent flagged it while writing cost accounting | Corrected to $2/$10 |
| Execution and reconcile agents disagreed on `orders.transition()`: reconcile passed `payload=`, the state machine had no such parameter | Two reconcile tests failed after merging both | Added `payload` (recorded on the event row only) |
| The memory module returns `{decisions, summary}`; the pipeline agent assumed a list and would have sent dict keys to the PM | Read at merge time against the memory module's signature | `_pm_memory` normalises both shapes |
| The OMS never applied the intent's leverage on Hyperliquid, so entries used the account default | Integration review of OMS against the venue API | `submit_intent` calls `venue.set_leverage` before entries |
| The pipeline agent's docstring named `desk.agents.score.chop_score`, but the module is `desk.agents.chop` | The agent reported the mismatch itself | Docstring fixed |
| API agent sent named SSE events; web agents read only `onmessage`, so the UI never got live updates | Browser check: stream stuck on "connecting" | Unnamed events, type kept in the payload; streams open with a comment so the Next proxy flushes headers |
| A full reduce left the position's stop resting on the book | Paper smoke test: desk showed an open stop with no position | Reduce cancels protective orders once flat |
| Plan assumed Groq for the free tier | Groq's API returned 403 from our network; then Gemma's free endpoint returned 429 on every call | Free tier moved to OpenRouter Nemotron models; Groq kept as `free_groq` |
| A missing chop score showed as `0` (reads as "calm") | Run view in the browser | `null` renders as "—" |
| Migration SQL containing `%` broke psycopg parameter parsing | `make migrate` failed | Migrations run through the raw driver connection with no parameters |
| Compose `env_file` object syntax wasn't supported by the installed Docker Compose | `docker compose up` failed | Switched to `environment: ${VAR:-}` |

## What we did not trust AI with
- **Limits and the kill switch.** They are plain code. No model output can change a limit, the network, the mode or the mainnet lock. Chat writes are proposals that only the UI button can confirm.
- **Every number the agents reason about** comes from a code-built fact sheet with source rows. The chop score is computed in code, not by a model.
- **Keys.** No agent ever saw a real key. `.env` is filled in by a person, and logs redact anything shaped like a key.
