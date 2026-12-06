"""Run the C2 agent pipeline once from the shell.

    python -m desk.cli.run --symbol BTC [--as-of 2026-12-05T12:00:00Z] [--profile free|paid]

Prints each stage as it finishes and the final outcome. Network comes from the operator setting only.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone


def _parse_ts(s: str) -> datetime:
    t = datetime.fromisoformat(s.replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _printer(type_: str, run_id, data: dict) -> None:
    if type_ == "agent.started":
        print(f"  .. {data.get('stage')}/{data.get('agent')}"
              + (f" (round {data['round']})" if data.get("round") else ""), flush=True)
    elif type_ == "agent.done":
        print(f"  ok {data.get('agent')} [{data.get('status')}] {json.dumps(data.get('summary', {}))}", flush=True)
    elif type_ == "run.started":
        print(f"run {run_id} started: {json.dumps(data)}", flush=True)
    else:
        print(f"{type_}: {json.dumps(data, default=str)}", flush=True)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="desk.cli.run", description="Run the agent pipeline once")
    p.add_argument("--symbol", required=True, choices=["BTC", "ETH", "SOL", "btc", "eth", "sol"])
    p.add_argument("--as-of", dest="as_of", type=_parse_ts, default=None, help="ISO-8601 UTC timestamp")
    p.add_argument("--profile", choices=["free", "paid"], default=None)
    a = p.parse_args(argv)

    from desk.log import configure

    configure()
    from desk.agents import runs
    from desk.agents.pipeline import run_pipeline
    from desk.audit import audit
    from desk.settings import active_network

    audit(active_network(), "cli", "run.requested", {"symbol": a.symbol.upper(), "as_of": a.as_of,
                                                     "profile": a.profile})
    runs.add_listener(_printer)
    run_id = run_pipeline(a.symbol, as_of=a.as_of, trigger="manual", profile=a.profile)
    run = runs.get_run(run_id) or {}
    print(f"\nrun {run_id}: status={run.get('status')} outcome={run.get('outcome')} "
          f"tokens={run.get('tokens_in')}/{run.get('tokens_out')} cost_usd={run.get('cost_usd')}"
          + (f" error={run['error']}" if run.get("error") else ""))
    return 0 if run.get("status") in ("completed", "no_trade") else 1


if __name__ == "__main__":
    sys.exit(main())
