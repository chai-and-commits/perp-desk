"""python -m desk.cli.kill [--network X] [--flatten] [--rearm] [--reason ...]. No LLM imports."""
from __future__ import annotations

import argparse
import json

from desk.risk import kill


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="desk.cli.kill")
    ap.add_argument("--network", choices=["paper", "testnet", "mainnet"])
    ap.add_argument("--flatten", action="store_true", help="also close every position (reduce-only IOC)")
    ap.add_argument("--rearm", action="store_true", help="clear the kill flag")
    ap.add_argument("--reason", default="")
    a = ap.parse_args(argv)
    network = a.network
    if network is None:
        from desk.settings import active_network

        network = active_network()
    if a.rearm:
        result = kill.rearm(network, "cli")
    else:
        result = kill.engage(network, "cli", flatten=a.flatten, reason=a.reason)
    print(json.dumps(result, indent=2, default=str))
    return 1 if result.get("errors") else 0


if __name__ == "__main__":
    raise SystemExit(main())
