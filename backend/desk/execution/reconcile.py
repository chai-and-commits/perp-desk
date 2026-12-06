"""Startup reconciliation (C4): local orders/positions vs the venue.

Differences are reported, never silently overwritten. Only evidence-based state advances are applied
(venue says filled/cancelled/rejected for a cloid we hold), each recorded with source=reconcile.
Unknown venue orders and position mismatches are reported only.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from desk.audit import audit
from desk.db import execute, fetch_all
from desk.events import publish
from desk.execution.sync import EPS, _alert, advance_order, ingest_fills
from desk.log import get_logger
from desk.types import DeskEvent

log = get_logger(__name__)

NON_TERMINAL = ("intent", "checked", "submitted", "acknowledged", "partially_filled")
_STATUS_MAP = {"filled": "filled", "cancelled": "cancelled", "canceled": "cancelled",
               "rejected": "rejected", "expired": "expired"}


def _num(d: dict, *keys: str, default=None):
    for k in keys:
        if d.get(k) is not None:
            return float(d[k])
    return default


def _venue_state(info: dict) -> str:
    return str(info.get("status") or info.get("state") or "").lower()


def _reconcile_orders(network: str, venue, diffs: list[dict]) -> None:
    venue_open = venue.open_orders()
    open_by_cloid = {o.client_order_id: o for o in venue_open if o.client_order_id}
    local = fetch_all("SELECT * FROM orders WHERE network = :n AND state = ANY(:s)",
                      {"n": network, "s": list(NON_TERMINAL)})
    all_local = fetch_all("SELECT id, client_order_id, state, symbol FROM orders WHERE network = :n",
                          {"n": network})
    local_cloids = {r["client_order_id"] for r in all_local}
    terminal_local = {r["client_order_id"]: r for r in all_local if r["state"] not in NON_TERMINAL}
    adopted: set[str] = set()

    for o in local:
        cloid, state = o["client_order_id"], o["state"]
        base = {"symbol": o["symbol"], "order_id": str(o["id"]), "client_order_id": cloid,
                "local": {"state": state, "size": float(o["size"]), "filled_size": float(o["filled_size"])}}
        if cloid in open_by_cloid:
            vo = open_by_cloid[cloid]
            vinfo = {"state": "open", "venue_order_id": vo.venue_order_id}
            if state == "submitted":
                advance_order(o["id"], "acknowledged", network,
                              payload={"source": "reconcile", "reason": "venue has open order"},
                              venue_order_id=vo.venue_order_id)
                diffs.append({**base, "kind": "submitted_never_acked", "venue": vinfo,
                              "action": "advanced to acknowledged"})
            elif state in ("intent", "checked"):
                diffs.append({**base, "kind": "local_not_submitted_venue_open", "venue": vinfo,
                              "action": "reported only"})
            continue
        if state in ("intent", "checked"):
            continue  # never sent; nothing expected on the venue
        info = venue.get_order_by_cloid(cloid)
        never_acked = state == "submitted"
        if info is None:
            diffs.append({**base, "kind": "submitted_never_acked" if never_acked else "local_open_venue_missing",
                          "venue": None, "action": "reported only"})
            continue
        vstate = _venue_state(info)
        if vstate == "open":
            if never_acked:
                advance_order(o["id"], "acknowledged", network, payload={"source": "reconcile", "venue": info},
                              venue_order_id=info.get("venue_order_id"))
                diffs.append({**base, "kind": "submitted_never_acked", "venue": info,
                              "action": "advanced to acknowledged"})
            continue
        target = _STATUS_MAP.get(vstate)
        if target is None:
            diffs.append({**base, "kind": "local_open_venue_unknown", "venue": info, "action": "reported only"})
            continue
        fields: dict[str, Any] = {}
        if info.get("venue_order_id"):
            fields["venue_order_id"] = str(info["venue_order_id"])
        if target == "filled":
            fields["filled_size"] = _num(info, "filled_size", "filledSz", default=float(o["size"]))
            px = _num(info, "avg_px", "avg_fill_px", "avgPx")
            if px is not None:
                fields["avg_fill_px"] = px
        advance_order(o["id"], target, network,
                      payload={"source": "reconcile", "venue": info, "from_state": state}, **fields)
        adopted.add(cloid)
        diffs.append({**base, "kind": "submitted_never_acked" if never_acked else f"local_open_venue_{target}",
                      "venue": info, "action": f"advanced to {target}"})

    if adopted:  # ingest the fills behind adopted orders so local positions agree with the venue
        epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
        ingest_fills(network, [f for f in venue.fills_since(epoch) if f.client_order_id in adopted])

    for vo in venue_open:
        if vo.client_order_id is None or vo.client_order_id not in local_cloids:
            diffs.append({"kind": "venue_open_local_missing", "symbol": vo.symbol,
                          "client_order_id": vo.client_order_id, "local": None, "action": "reported only",
                          "venue": {"venue_order_id": vo.venue_order_id, "side": vo.side, "size": vo.size,
                                    "limit_px": vo.limit_px, "order_type": vo.order_type}})
        elif vo.client_order_id in terminal_local:
            # live on the venue but closed locally (e.g. a cancel that never reached the venue)
            r = terminal_local[vo.client_order_id]
            diffs.append({"kind": "venue_open_local_terminal", "symbol": vo.symbol, "order_id": str(r["id"]),
                          "client_order_id": vo.client_order_id, "local": {"state": r["state"]},
                          "action": "reported only",
                          "venue": {"venue_order_id": vo.venue_order_id, "side": vo.side, "size": vo.size,
                                    "limit_px": vo.limit_px, "order_type": vo.order_type}})


def _reconcile_positions(network: str, venue, diffs: list[dict]) -> None:
    rows = fetch_all(
        "SELECT symbol, SUM(CASE WHEN side = 'buy' THEN size ELSE -size END) AS net "
        "FROM fills WHERE network = :n GROUP BY symbol", {"n": network})
    local = {r["symbol"]: float(r["net"]) for r in rows}
    remote = {p.symbol: float(p.size) for p in venue.account().positions}
    for sym in sorted(set(local) | set(remote)):
        lo, ve = local.get(sym, 0.0), remote.get(sym, 0.0)
        if abs(lo - ve) > max(EPS, 1e-8 * max(abs(lo), abs(ve))):
            diffs.append({"kind": "position_size_mismatch", "symbol": sym, "local": lo, "venue": ve,
                          "action": "reported only"})


def reconcile(network: str, venue=None) -> list[dict]:
    if venue is None:
        from desk.execution.venue import get_venue

        venue = get_venue(network)
    diffs: list[dict] = []
    _reconcile_orders(network, venue, diffs)
    _reconcile_positions(network, venue, diffs)
    if diffs:
        execute("INSERT INTO reconciliations (network, differences) VALUES (:n, CAST(:d AS JSONB))",
                {"n": network, "d": json.dumps(diffs, default=str)})
    audit(network, "system", "reconcile", {"count": len(diffs), "kinds": [d["kind"] for d in diffs]})
    if diffs:
        publish(DeskEvent(type="reconcile", network=network, data={"differences": diffs}))
        _alert("reconcile", f"{len(diffs)} reconciliation difference(s): "
               + ", ".join(sorted({d["kind"] for d in diffs})), network)
    log.info("reconcile.done", network=network, differences=len(diffs))
    return diffs
