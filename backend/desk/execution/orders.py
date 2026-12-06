"""Persisted order state machine (C4).

Every order row moves only along desk.types.ALLOWED_TRANSITIONS. Each transition runs inside one
transaction that row-locks the order (SELECT ... FOR UPDATE), validates, updates the row and appends an
order_events row; after commit a DeskEvent('order.update') is published. Illegal transitions are logged
and raised (desk.types.IllegalTransition) and leave the row untouched.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from desk.db import fetch_one, tx
from desk.log import get_logger
from desk.types import DeskEvent, IllegalTransition, OrderState, check_transition

log = get_logger(__name__)

# Columns a transition may set alongside the state change.
_UPDATABLE = {
    "venue_order_id", "filled_size", "avg_fill_px", "submitted_at", "acked_at", "latency_ms",
    "error", "md_ts", "size", "limit_px", "trigger_px",
}


def now() -> datetime:
    return datetime.now(UTC)


def create_order(*, network: str, client_order_id: str, kind: str, symbol: str, side: str, size: float,
                 order_type: str, intent_id: UUID | None = None, parent_order_id: UUID | None = None,
                 limit_px: float | None = None, trigger_px: float | None = None, reduce_only: bool = False,
                 tif: str | None = None, md_ts: datetime | None = None, actor: str = "system") -> UUID:
    """Insert an order in state 'intent'. Idempotent on (network, client_order_id): a second call with the
    same cloid returns the existing order id instead of creating a duplicate."""
    oid = uuid4()
    with tx() as c:
        row = fetch_one(
            "INSERT INTO orders (id, client_order_id, network, intent_id, parent_order_id, kind, symbol, side,"
            " size, limit_px, trigger_px, order_type, reduce_only, tif, state, md_ts)"
            " VALUES (:id, :cloid, :n, :iid, :pid, :kind, :sym, :side, :size, :lpx, :tpx, :ot, :ro, :tif,"
            " 'intent', :md) ON CONFLICT (network, client_order_id) DO NOTHING RETURNING id",
            {"id": oid, "cloid": client_order_id, "n": network, "iid": intent_id, "pid": parent_order_id,
             "kind": kind, "sym": symbol, "side": side, "size": size, "lpx": limit_px, "tpx": trigger_px,
             "ot": order_type, "ro": reduce_only, "tif": tif, "md": md_ts},
            conn=c,
        )
        if row is None:
            existing = fetch_one("SELECT id FROM orders WHERE network = :n AND client_order_id = :c",
                                 {"n": network, "c": client_order_id}, conn=c)
            log.info("order.exists", order_id=str(existing["id"]), network=network, cloid=client_order_id)
            return existing["id"]
        _insert_event(c, oid, network, None, OrderState.intent.value,
                      {"kind": kind, "symbol": symbol, "side": side, "size": size, "actor": actor})
    log.info("order.created", order_id=str(oid), network=network, kind=kind, symbol=symbol, side=side,
             size=size, cloid=client_order_id)
    _publish(network, oid, OrderState.intent.value, None, {"kind": kind, "symbol": symbol})
    return oid


def get_order(order_id: UUID) -> dict | None:
    return fetch_one("SELECT * FROM orders WHERE id = :id", {"id": order_id})


def get_order_by_cloid(network: str, client_order_id: str) -> dict | None:
    return fetch_one("SELECT * FROM orders WHERE network = :n AND client_order_id = :c",
                     {"n": network, "c": client_order_id})


def order_events(order_id: UUID) -> list[dict]:
    from desk.db import fetch_all

    return fetch_all("SELECT * FROM order_events WHERE order_id = :id ORDER BY id", {"id": order_id})


def transition(order_id: UUID, to_state: OrderState | str, payload: dict | None = None, **fields: Any) -> dict:
    """Move an order to `to_state`, setting optional columns in `fields`. Returns the updated row.

    `payload` is extra context (e.g. {"source": "reconcile"}) recorded on the order_events row only."""
    dst = OrderState(to_state)
    bad = set(fields) - _UPDATABLE
    if bad:
        raise ValueError(f"cannot set {sorted(bad)} in a transition")
    with tx() as c:
        row = fetch_one("SELECT * FROM orders WHERE id = :id FOR UPDATE", {"id": order_id}, conn=c)
        if row is None:
            raise LookupError(f"order {order_id} not found")
        network = row["network"]
        src = OrderState(row["state"])
        try:
            check_transition(src, dst)
        except IllegalTransition:
            log.error("order.illegal_transition", order_id=str(order_id), network=network,
                      from_state=src.value, to_state=dst.value)
            raise
        sets = ["state = :state", "updated_at = now()"] + [f"{k} = :{k}" for k in fields]
        params = {"id": order_id, "state": dst.value, **fields}
        updated = fetch_one(f"UPDATE orders SET {', '.join(sets)} WHERE id = :id RETURNING *", params, conn=c)
        _insert_event(c, order_id, network, src.value, dst.value, {**fields, **(payload or {})})
    log.info("order.transition", order_id=str(order_id), network=network, from_state=src.value,
             to_state=dst.value, **{k: str(v) for k, v in fields.items()})
    _publish(network, order_id, dst.value, src.value, fields)
    return updated


def correct_from_venue(order_id: UUID, to_state: OrderState | str, reason: str, **fields: Any) -> dict:
    """Overwrite local state with what the venue reported when the normal transition is illegal (e.g. the
    kill switch marked an order cancelled while its placement was in flight and the venue then filled it).
    The venue is the truth for its own orders; the override is recorded as an order_events row."""
    dst = OrderState(to_state)
    bad = set(fields) - _UPDATABLE
    if bad:
        raise ValueError(f"cannot set {sorted(bad)} in a correction")
    with tx() as c:
        row = fetch_one("SELECT * FROM orders WHERE id = :id FOR UPDATE", {"id": order_id}, conn=c)
        if row is None:
            raise LookupError(f"order {order_id} not found")
        sets = ["state = :state", "updated_at = now()"] + [f"{k} = :{k}" for k in fields]
        updated = fetch_one(f"UPDATE orders SET {', '.join(sets)} WHERE id = :id RETURNING *",
                            {"id": order_id, "state": dst.value, **fields}, conn=c)
        _insert_event(c, order_id, row["network"], row["state"], dst.value,
                      {**fields, "source": "venue_correction", "reason": reason})
    log.warning("order.venue_correction", order_id=str(order_id), network=row["network"],
                from_state=row["state"], to_state=dst.value, reason=reason)
    _publish(row["network"], order_id, dst.value, row["state"], fields)
    return updated


def _insert_event(c, order_id: UUID, network: str, src: str | None, dst: str, payload: dict) -> None:
    from sqlalchemy import text

    c.execute(text("INSERT INTO order_events (order_id, network, from_state, to_state, payload)"
                   " VALUES (:o, :n, :f, :t, CAST(:p AS JSONB))"),
              {"o": order_id, "n": network, "f": src, "t": dst, "p": json.dumps(payload, default=str)})


def _publish(network: str, order_id: UUID, state: str, prev: str | None, fields: dict) -> None:
    try:
        from desk.events import publish

        publish(DeskEvent(type="order.update", network=network, order_id=order_id,
                          data={"state": state, "from_state": prev,
                                **{k: (v if isinstance(v, (int, float, str, type(None))) else str(v))
                                   for k, v in fields.items()}}))
    except Exception as e:  # publishing must never break order handling
        log.warning("order.publish_failed", order_id=str(order_id), network=network, error=str(e))
