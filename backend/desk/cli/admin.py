"""python -m desk.cli.admin status|unlock-mainnet|lock-mainnet|set-network <net>|set-mode <mode>|set-profile <p>"""
from __future__ import annotations

import argparse
import json
import sys

from desk.risk import control

ACTOR = "cli"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="desk.cli.admin")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("unlock-mainnet")
    sub.add_parser("lock-mainnet")
    sub.add_parser("set-network").add_argument("network", choices=list(control.NETWORKS))
    sub.add_parser("set-mode").add_argument("mode", choices=list(control.MODES))
    sub.add_parser("set-profile").add_argument("profile")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "status":
            from desk.settings import active_network

            out = control.get_state(active_network())
        elif a.cmd == "unlock-mainnet":
            out = control.unlock_mainnet(ACTOR, input(f'Type "{control.UNLOCK_TEXT}" to confirm: ').strip())
        elif a.cmd == "lock-mainnet":
            out = control.lock_mainnet(ACTOR)
        elif a.cmd == "set-network":
            out = control.set_network(a.network, ACTOR,
                                      input(f"Type the network name ({a.network}) to confirm: ").strip())
        elif a.cmd == "set-mode":
            from desk.settings import active_network

            out = control.set_mode(active_network(), a.mode, ACTOR)
        else:
            out = control.set_model_profile(a.profile, ACTOR)
    except control.ControlError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    print(json.dumps(out, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
