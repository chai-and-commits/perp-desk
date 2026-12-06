"""python -m desk.cli.reconcile [--network X]: run reconciliation and print the differences."""
from __future__ import annotations

import argparse

from desk.audit import audit


def main() -> int:
    ap = argparse.ArgumentParser(description="Reconcile local orders/positions against the venue")
    ap.add_argument("--network", choices=["paper", "testnet", "mainnet"])
    args = ap.parse_args()
    from desk.settings import active_network

    network = args.network or active_network()
    from desk.execution.reconcile import reconcile

    diffs = reconcile(network)
    audit(network, "cli", "reconcile_cli", {"count": len(diffs)})
    print(f"network={network} differences={len(diffs)}")
    if diffs:
        print(f"{'kind':<28}{'symbol':<8}{'local':<34}{'venue':<34}action")
        for d in diffs:
            print(f"{d['kind']:<28}{str(d.get('symbol') or '-'):<8}"
                  f"{str(d.get('local'))[:32]:<34}{str(d.get('venue'))[:32]:<34}{d.get('action', '')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
