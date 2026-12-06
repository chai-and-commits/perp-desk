"""Pre-flight check for a Hyperliquid network before the desk trades on it.

    python -m desk.cli.venue_check --network testnet              # read-only checks
    python -m desk.cli.venue_check --network testnet --order-test # + place and cancel one resting order

Checks, in order: keys for ONLY this network load; the agent key is not the main wallet; the agent wallet
is approved for the account on the venue; prices and size rules load; the account reads. --order-test
places a post-only BTC buy far below the market (it cannot fill), finds it by client order id, cancels it
and prints both ids for docs/TESTNET_EVIDENCE.md. Mainnet --order-test is refused. Keys are never printed.
"""
from __future__ import annotations

import argparse
import sys

OK, BAD, WARN = "  ok  ", "  FAIL", "  warn"


def _agent_address(network: str) -> str | None:
    from eth_account import Account

    from desk.settings import load_venue_keys

    keys = load_venue_keys(network)
    return Account.from_key(keys.agent_private_key.get_secret_value()).address if keys else None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--network", choices=["testnet", "mainnet"], default="testnet")
    ap.add_argument("--address", help="read-only check of a public address when no keys are set")
    ap.add_argument("--order-test", action="store_true", help="place and cancel one far-from-market order")
    args = ap.parse_args(argv)

    from desk.execution.hyperliquid import HyperliquidVenue
    from desk.execution.venue import VenueOrderRequest
    from desk.settings import load_venue_keys, symbols

    net = args.network
    failed = False
    print(f"Hyperliquid {net} pre-flight")

    keys = load_venue_keys(net)
    agent = None
    if keys:
        agent = _agent_address(net)
        print(f"{OK} keys loaded for {net} only: account {keys.account_address}, agent wallet {agent}")
        if agent.lower() == keys.account_address.lower():
            print(f"{BAD} the private key is the MAIN wallet's. Create an API wallet and use its key instead.")
            return 1
    elif args.address:
        print(f"{WARN} no HL_{net.upper()}_* keys: read-only check of {args.address}")
    else:
        print(f"{BAD} no HL_{net.upper()}_ACCOUNT_ADDRESS / HL_{net.upper()}_AGENT_PRIVATE_KEY in .env "
              f"(or pass --address for a read-only check)")
        failed = True

    venue = HyperliquidVenue(net, address=args.address)
    try:
        for s in symbols():
            r = venue.asset_rules(s)
            mark, ts = venue.mark_price(s)
            print(f"{OK} {s}: mark {mark} at {ts:%H:%M:%SZ}, szDecimals {r.sz_decimals}, max leverage {r.max_leverage}")
    except Exception as e:
        print(f"{BAD} market data from {venue.base_url}: {e}")
        return 1

    if keys and agent:
        try:
            agents = venue.info.post("/info", {"type": "extraAgents", "user": keys.account_address}) or []
            names = {a.get("address", "").lower(): a for a in agents}
            if agent.lower() in names:
                a = names[agent.lower()]
                print(f"{OK} agent wallet approved on {net} (name {a.get('name')!r}, valid until {a.get('validUntil')})")
            else:
                print(f"{BAD} agent wallet {agent} is not approved for {keys.account_address} on {net}. "
                      f"Approve it on the API page of the {net} app.")
                failed = True
        except Exception as e:
            print(f"{WARN} could not list approved agents: {e}")

    if venue.address:
        try:
            acct = venue.account()
            print(f"{OK} account: equity ${acct.equity_usd:,.2f}, margin used ${acct.margin_used:,.2f}, "
                  f"{len(acct.positions)} positions, {len(venue.open_orders())} open orders")
            if acct.equity_usd <= 0:
                print(f"{WARN} equity is 0: claim test USDC from the faucet before trading")
        except Exception as e:
            print(f"{BAD} account read: {e}")
            failed = True

    if args.order_test:
        if net == "mainnet":
            print(f"{BAD} --order-test is refused on mainnet")
            return 1
        if failed or not keys:
            print(f"{BAD} fix the failures above before --order-test")
            return 1
        from desk.execution.cloid import new_cloid
        from desk.execution.rounding import round_price, round_size

        r = venue.asset_rules("BTC")
        mark, _ = venue.mark_price("BTC")
        px = round_price(mark * 0.7, r.sz_decimals, "buy")
        size = round_size(max(12.0 / px, 10 ** -r.sz_decimals), r.sz_decimals)  # ~$12, above the $10 minimum
        cloid = new_cloid()
        req = VenueOrderRequest(symbol="BTC", side="buy", size=size, order_type="limit", limit_px=px,
                                reduce_only=False, tif="Alo", client_order_id=cloid)
        ack = venue.place_order(req)
        print(f"{OK if ack.status == 'acknowledged' else BAD} placed post-only BTC buy {size} @ {px}: "
              f"status {ack.status}, venue order id {ack.venue_order_id}, cloid {cloid}"
              + (f", error {ack.error}" if ack.error else ""))
        if ack.status != "acknowledged":
            return 1
        found = venue.get_order_by_cloid(cloid)
        print(f"{OK if found else BAD} found by cloid: {found and found.get('status')}")
        print(f"{OK if venue.cancel('BTC', cloid) else BAD} cancelled")

    print("result:", "FAIL" if failed else "ready")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
