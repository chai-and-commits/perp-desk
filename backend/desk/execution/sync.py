"""Venue -> local sync: fills, order state advances, account snapshots (C4).

sync_loop_once(network) is idempotent: fills are keyed (network, venue_fill_id).
run_startup(network) = reconcile then sync; API/worker call it on boot.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from desk.audit import audit
from desk.db import execute, fetch_all, fetch_one, tx
from desk.events import publish
from desk.log import get_logger
from desk.types import ALLOWED_TRANSITIONS, DeskEvent, IllegalTransition, OrderState

log = get_logger(__name__)

SNAPSHOT_EVERY_S = 15
EPS = 1e-9
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_ORDER_COLS = {"venue_order_id", "filled_size", "avg_fill_px", "acked_at", "submitted_at", "error"}


def _alert(kind: str, message: str, network: str, **fields: Any) -> None:
    try:
        from desk.alerts import send

        send(kind, message, network, **fields)
    except Exception:  # alerts must never break trading
        pass


def advance_order(order_id, to_state: str, network: str, payload: dict | None = None, **fields: Any) -> None:
    """Persisted transition via desk.execution.orders.transition; minimal local fallback if unavailable."""
    payload = payload or {}
    try:
        from desk.execution.orders import transition
    except Exception:
        transition = None
    if transition is not None:
        try:
            transition(order_id, to_state, payload=payload, **fields)
            return
        except TypeError:
            transition(order_id, to_state, **fields)
            execute(
                "INSERT INTO order_events (order_id, network, from_state, to_state, payload) "
                "VALUES (:o, :n, :s, :s, CAST(:p AS JSONB))",
                {"o": order_id, "n": network, "s": to_state, "p": json.dumps(payload, default=str)},
            )
            return
    with tx() as c:
        row = fetch_one("SELECT state FROM orders WHERE id = :i FOR UPDATE", {"i": order_id}, conn=c)
        if row is None:
            return
        src, dst = OrderState(row["state"]), OrderState(to_state)
        if dst not in ALLOWED_TRANSITIONS.get(src, set()):
            raise IllegalTransition(f"{src.value} -> {dst.value}")
        cols = {k: v for k, v in fields.items() if k in _ORDER_COLS}
        sets = "".join(f", {k} = :{k}" for k in cols)
        execute(f"UPDATE orders SET state = :st, updated_at = now(){sets} WHERE id = :i",
                {"st": to_state, "i": order_id, **cols}, conn=c)
        execute(
            "INSERT INTO order_events (order_id, network, from_state, to_state, payload) "
            "VALUES (:o, :n, :f, :t, CAST(:p AS JSONB))",
            {"o": order_id, "n": network, "f": src.value, "t": to_state,
             "p": json.dumps(payload, default=str)}, conn=c)


def ingest_fills(network: str, fills: list) -> list[dict]:
    """Insert venue fills for this network only; returns the newly inserted ones (with order_id if linked)."""
    new: list[dict] = []
    for f in fills:
        order = None
        if f.client_order_id:
            order = fetch_one("SELECT id FROM orders WHERE network = :n AND client_order_id = :c",
                              {"n": network, "c": f.client_order_id})
        n = execute(
            "INSERT INTO fills (network, order_id, venue_fill_id, symbol, side, px, size, fee_usd, closed_pnl, ts) "
            "VALUES (:n, :o, :v, :s, :sd, :px, :sz, :fee, :pnl, :ts) "
            "ON CONFLICT (network, venue_fill_id) DO NOTHING",
            {"n": network, "o": order["id"] if order else None, "v": f.venue_fill_id, "s": f.symbol,
             "sd": f.side, "px": f.px, "sz": f.size, "fee": f.fee_usd, "pnl": f.closed_pnl, "ts": f.ts},
        )
        if n:
            new.append({"order_id": order["id"] if order else None, "venue_fill_id": f.venue_fill_id,
                        "symbol": f.symbol, "side": f.side, "px": f.px, "size": f.size})
    return new


def _cancel_siblings(network: str, order_id, venue) -> None:
    """One-cancels-other: when a stop or take-profit fills, cancel the other protective order of the same entry
    so it cannot close (or open against) a later position."""
    o = fetch_one("SELECT kind, parent_order_id, symbol FROM orders WHERE id = :i", {"i": order_id})
    if o is None or o["kind"] not in ("stop", "take_profit") or o["parent_order_id"] is None:
        return
    sibs = fetch_all("SELECT id, client_order_id FROM orders WHERE network = :n AND parent_order_id = :p "
                     "AND id <> :i AND kind IN ('stop', 'take_profit') "
                     "AND state IN ('submitted', 'acknowledged', 'partially_filled')",
                     {"n": network, "p": o["parent_order_id"], "i": order_id})
    for s in sibs:
        try:
            ok = venue.cancel(o["symbol"], s["client_order_id"]) if venue is not None else False
            if ok:
                advance_order(s["id"], "cancelled", network, payload={"source": "oco", "filled": str(order_id)})
            else:
                _alert("oco_cancel_failed", f"{o['symbol']} sibling {o['kind']} filled; could not cancel "
                       f"order {s['id']}", network, severity="critical")
        except Exception as e:  # noqa: BLE001
            _alert("oco_cancel_failed", f"{o['symbol']} OCO cancel of {s['id']} failed: {e}", network,
                   severity="critical")


def _attach_protective(network: str, order_id, venue) -> None:
    """A resting entry filled (fully or partly): make sure its stop covers the filled size."""
    try:
        from desk.execution.oms import attach_protective

        attach_protective(order_id, venue=venue)
    except Exception as e:  # noqa: BLE001
        log.error("sync.attach_protective_failed", network=network, order_id=str(order_id), error=str(e))
        _alert("stop_failed", f"could not attach stop after entry {order_id} filled: {e}", network,
               severity="critical")


def _advance_from_fills(network: str, order_ids: set, source: str, venue=None) -> None:
    for oid in order_ids:
        o = fetch_one("SELECT id, state, size, kind FROM orders WHERE id = :i AND network = :n",
                      {"i": oid, "n": network})
        if o is None or o["state"] not in ("submitted", "acknowledged", "partially_filled"):
            continue
        agg = fetch_one("SELECT COALESCE(SUM(size),0) AS sz, COALESCE(SUM(size*px),0) AS notl "
                        "FROM fills WHERE order_id = :i AND network = :n", {"i": oid, "n": network})
        sz = float(agg["sz"])
        if sz <= 0:
            continue
        avg = float(agg["notl"]) / sz
        target = "filled" if sz >= float(o["size"]) - EPS else "partially_filled"
        advance_order(oid, target, network, payload={"source": source, "filled_size": sz, "avg_px": avg},
                      filled_size=sz, avg_fill_px=avg)
        publish(DeskEvent(type="order.update", network=network, order_id=oid,
                          data={"state": target, "filled_size": sz, "avg_fill_px": avg}))
        if target == "filled":
            _cancel_siblings(network, oid, venue)
        if o["kind"] == "entry":
            _attach_protective(network, oid, venue)


def sync_loop_once(network: str, venue=None) -> dict:
    if venue is None:
        from desk.execution.venue import get_venue

        venue = get_venue(network)
    last = fetch_one("SELECT max(ts) AS ts FROM fills WHERE network = :n", {"n": network})
    since = (last["ts"] - timedelta(seconds=1)) if last and last["ts"] else _EPOCH
    new = ingest_fills(network, venue.fills_since(since))
    for f in new:
        publish(DeskEvent(type="fill", network=network, order_id=f["order_id"], data=f))
        _alert("fill", f"{f['side']} {f['size']} {f['symbol']} @ {f['px']}", network, symbol=f["symbol"])
    _advance_from_fills(network, {f["order_id"] for f in new if f["order_id"]}, "sync", venue)

    snap = False
    recent = fetch_one("SELECT 1 AS x FROM account_snapshots WHERE network = :n "
                       "AND ts > now() - make_interval(secs => :s)", {"n": network, "s": SNAPSHOT_EVERY_S})
    if recent is None:
        acct = venue.account()
        positions = [{"symbol": p.symbol, "size": p.size, "entry_px": p.entry_px, "mark_px": p.mark_px,
                      "liq_px": p.liquidation_px, "upnl": p.unrealized_pnl, "funding_paid": p.funding_paid,
                      "leverage": p.leverage} for p in acct.positions]
        execute("INSERT INTO account_snapshots (network, equity_usd, margin_used, positions, funding_paid) "
                "VALUES (:n, :e, :m, CAST(:p AS JSONB), :f)",
                {"n": network, "e": acct.equity_usd, "m": acct.margin_used,
                 "p": json.dumps(positions), "f": sum(p.funding_paid for p in acct.positions)})
        snap = True
    return {"network": network, "new_fills": len(new), "snapshot": snap}


def run_startup(network: str, venue=None) -> dict:
    from desk.execution.reconcile import reconcile

    diffs = reconcile(network, venue=venue)
    synced = sync_loop_once(network, venue=venue)
    audit(network, "system", "startup_sync", {"differences": len(diffs), **synced})
    return {"differences": diffs, "sync": synced}
