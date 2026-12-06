"""Operator-written order intent through the same risk gate and OMS the agents use. No LLM involved.

    python -m desk.cli.propose --symbol ETH --side buy --notional 5000          # over the limit: gate rejects
    python -m desk.cli.propose --symbol ETH --side buy --notional 200 --stop-pct 2

The gate result (every check) is printed and stored in gate_decisions and the audit log. A passing intent
follows the active mode: in approval mode it waits on the Approvals screen.
"""
from __future__ import annotations

import argparse
import json
import sys
from uuid import uuid4


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--symbol", required=True)
    ap.add_argument("--side", choices=["buy", "sell"], required=True)
    ap.add_argument("--notional", type=float, required=True, help="USD notional")
    ap.add_argument("--leverage", type=float, default=2)
    ap.add_argument("--stop-pct", type=float, default=2.0, help="stop distance from mark, percent")
    args = ap.parse_args(argv)

    from desk.db import execute
    from desk.execution import oms
    from desk.execution.venue import get_venue
    from desk.settings import active_network

    net = active_network()
    sym = args.symbol.upper()
    mark, _ = get_venue(net).mark_price(sym)
    k = args.stop_pct / 100
    stop = round(mark * (1 - k) if args.side == "buy" else mark * (1 + k), 6)
    iid = uuid4()
    execute(
        "INSERT INTO intents (id, network, origin, symbol, side, notional_usd, order_type, leverage, reduce_only,"
        " tif, stop_loss, thesis, invalidation, status) VALUES (:id, :n, 'operator', :s, :side, :notional,"
        " 'market', :lev, false, 'Ioc', :stop, :thesis, 'operator stop', 'proposed')",
        {"id": iid, "n": net, "s": sym, "side": args.side, "notional": args.notional, "lev": args.leverage,
         "stop": stop, "thesis": f"operator CLI: {args.side} {sym} ${args.notional:,.0f}"},
    )
    out = oms.process_intent(iid, actor="operator:cli")
    gate = out.get("gate")
    checks = getattr(gate, "checks", None) or []
    print(f"{net}: {args.side} {sym} ${args.notional:,.2f} (mark {mark}, stop {stop}) -> status {out.get('status')}")
    for c in checks:
        print(f"  {'✓' if c.passed else '✗'} {c.name}: {c.value} vs {c.limit} - {c.detail}")
    if not checks:
        print(json.dumps(out, default=str, indent=2))
    print(f"intent {iid}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
