"""Backfill historical candles + funding from Hyperliquid mainnet (public data, no keys).

    python -m desk.cli.backfill --days 30 [--symbols BTC,ETH,SOL] [--interval 1h]

Idempotent and resumable: run it twice and the printed row counts are identical.
"""
from __future__ import annotations

import argparse
import logging
import sys

from desk.audit import audit
from desk.data.backfill import run_backfill
from desk.data.hl_rest import INTERVAL_MS
from desk.db import migrate
from desk.log import configure


def main(argv: list[str] | None = None) -> int:
    from desk.settings import active_network
    from desk.settings import symbols as default_symbols

    p = argparse.ArgumentParser(prog="python -m desk.cli.backfill",
                                description="Backfill candles + funding from Hyperliquid mainnet.")
    p.add_argument("--days", type=float, default=30)
    p.add_argument("--symbols", default=",".join(default_symbols()))
    p.add_argument("--interval", default="1h", choices=sorted(INTERVAL_MS, key=INTERVAL_MS.get))
    args = p.parse_args(argv)
    if args.days <= 0:
        p.error("--days must be > 0")
    syms = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]

    configure()
    logging.getLogger("httpx").setLevel(logging.WARNING)
    migrate()
    res = run_backfill(syms, days=args.days, interval=args.interval)
    audit(active_network(), "cli", "data.backfill",
          {"days": args.days, "symbols": syms, "interval": args.interval, "source": "mainnet",
           "inserted": {f"{j['job']}:{j['symbol']}": j["inserted"] for j in res.jobs}})

    print(f"\nrow counts (interval={args.interval}, days={args.days:g})")
    print(f"{'table':<16}" + "".join(f"{s:>10}" for s in syms))
    for table, per in res.counts.items():
        print(f"{table:<16}" + "".join(f"{per.get(s, 0):>10}" for s in syms))
    return 0


if __name__ == "__main__":
    sys.exit(main())
