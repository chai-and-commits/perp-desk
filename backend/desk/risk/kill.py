"""Kill switch (C3). Plain code: NO LLM imports, must work when the LLM provider is down.

engage() sets the DB flag FIRST so nothing new can pass the gate, then cancels and optionally
flattens. Partial failures are collected in the summary and never raised after the flag is set.
"""
from __future__ import annotations

import uuid
from typing import Any

from desk.audit import audit
from desk.db import execute, fetch_all, fetch_one, tx
from desk.log import get_logger
from desk.types import DeskEvent

log = get_logger("risk.kill")

TERMINAL = ("filled", "cancelled", "rejected", "expired")


def _set_flag(network: str, engaged: bool, actor: str) -> None:
    execute(
        "INSERT INTO desk_state (network, kill_engaged, updated_by) VALUES (:n, :k, :a) "
        "ON CONFLICT (network) DO UPDATE SET kill_engaged = :k, updated_by = :a, updated_at = now()",
        {"n": network, "k": engaged, "a": actor},
    )


def is_engaged(network: str) -> bool:
    row = fetch_one("SELECT kill_engaged FROM desk_state WHERE network = :n", {"n": network})
    return bool(row and row["kill_engaged"])


def _notify(network: str, kind: str, message: str, data: dict[str, Any]) -> None:
    try:
        from desk.events import publish

        publish(DeskEvent(type="kill_switch", network=network, data=data))
    except Exception as e:  # noqa: BLE001
        log.warning("kill_event_failed", network=network, error=str(e))
    try:
        from desk import alerts

        alerts.send(kind, message, network)
    except Exception as e:  # noqa: BLE001
        log.warning("kill_alert_failed", network=network, error=str(e))


def _cancel_local(network: str, errors: list[str]) -> int:
    try:
        n = 0
        with tx() as c:
            rows = fetch_all(
                "SELECT id, state FROM orders WHERE network = :n AND state <> ALL(:t) FOR UPDATE",
                {"n": network, "t": list(TERMINAL)}, conn=c)
            for r in rows:
                execute("UPDATE orders SET state = 'cancelled', updated_at = now() WHERE id = :i",
                        {"i": r["id"]}, conn=c)
                execute(
                    "INSERT INTO order_events (order_id, network, from_state, to_state, payload) "
                    "VALUES (:i, :n, :f, 'cancelled', CAST(:p AS JSONB))",
                    {"i": r["id"], "n": network, "f": r["state"], "p": '{"source": "kill_switch"}'}, conn=c)
                n += 1
        return n
    except Exception as e:  # noqa: BLE001
        errors.append(f"local_cancel: {e}")
        return 0


def _round_size(venue: Any, symbol: str, size: float) -> float:
    try:
        decimals = venue.asset_rules(symbol).sz_decimals
    except Exception:  # noqa: BLE001
        decimals = 5
    try:
        from desk.execution import rounding

        fn = getattr(rounding, "round_size", None)
        if fn:
            return float(fn(size, decimals))
    except Exception:  # noqa: BLE001
        pass
    return round(size, decimals)


def _flatten(network: str, venue: Any, errors: list[str]) -> list[dict]:
    out: list[dict] = []
    try:
        positions = venue.account().positions
    except Exception as e:  # noqa: BLE001
        errors.append(f"account: {e}")
        return out
    from desk.execution.venue import VenueOrderRequest

    for p in positions:
        if not p.size:
            continue
        side = "sell" if p.size > 0 else "buy"
        try:
            size = _round_size(venue, p.symbol, abs(p.size))
            if size <= 0:
                continue
            cloid = "0x" + uuid.uuid4().hex
            oid = uuid.uuid4()
            execute(
                "INSERT INTO orders (id, client_order_id, network, kind, symbol, side, size, order_type, "
                "reduce_only, tif, state, submitted_at) VALUES (:i, :c, :n, 'flatten', :s, :sd, :sz, 'market', "
                "true, 'Ioc', 'submitted', now())",
                {"i": oid, "c": cloid, "n": network, "s": p.symbol, "sd": side, "sz": size})
            req = VenueOrderRequest(client_order_id=cloid, symbol=p.symbol, side=side, size=size,
                                    order_type="market", reduce_only=True, tif="Ioc")
            ack = venue.place_order(req)
            state = {"filled": "filled", "partially_filled": "partially_filled",
                     "rejected": "rejected"}.get(ack.status, "acknowledged")
            execute("UPDATE orders SET state = :st, venue_order_id = :v, filled_size = :f, avg_fill_px = :px, "
                    "error = :e, updated_at = now() WHERE id = :i",
                    {"st": state, "v": ack.venue_order_id, "f": ack.filled_size, "px": ack.avg_px,
                     "e": ack.error, "i": oid})
            execute("INSERT INTO order_events (order_id, network, from_state, to_state, payload) "
                    "VALUES (:i, :n, 'submitted', :st, CAST(:p AS JSONB))",
                    {"i": oid, "n": network, "st": state, "p": '{"source": "kill_switch"}'})
            out.append({"symbol": p.symbol, "side": side, "size": size, "status": ack.status,
                        "error": ack.error, "order_id": str(oid)})
            if ack.status == "rejected":
                errors.append(f"flatten {p.symbol}: {ack.error}")
        except Exception as e:  # noqa: BLE001
            errors.append(f"flatten {p.symbol}: {e}")
    return out


def engage(network: str, actor: str, flatten: bool = False, reason: str = "") -> dict:
    _set_flag(network, True, actor)  # FIRST: nothing new can pass from here on
    log.warning("kill_engaged", network=network, actor=actor, flatten=flatten, reason=reason)
    errors: list[str] = []
    cancelled = 0
    flattened: list[dict] = []
    venue = None
    try:
        from desk.execution.venue import get_venue

        venue = get_venue(network)  # type: ignore[arg-type]
    except Exception as e:  # noqa: BLE001
        errors.append(f"venue: {e}")
    if venue is not None:
        try:
            cancelled = int(venue.cancel_all() or 0)
        except Exception as e:  # noqa: BLE001
            errors.append(f"cancel_all: {e}")
    local = _cancel_local(network, errors)
    if flatten and venue is not None:
        flattened = _flatten(network, venue, errors)
    summary = {"network": network, "cancelled": max(cancelled, local), "venue_cancelled": cancelled,
               "local_cancelled": local, "flattened": flattened, "errors": errors}
    try:
        audit(network, actor, "kill_switch.engage",
              {"flatten": flatten, "reason": reason, "cancelled": summary["cancelled"],
               "flattened": flattened, "errors": errors})
    except Exception as e:  # noqa: BLE001
        errors.append(f"audit: {e}")
    _notify(network, "kill_switch", f"KILL SWITCH engaged by {actor} (flatten={flatten}) {reason}".strip(),
            {"engaged": True, "actor": actor, "flatten": flatten, "reason": reason,
             "cancelled": summary["cancelled"], "errors": errors})
    return summary


def rearm(network: str, actor: str) -> dict:
    _set_flag(network, False, actor)
    audit(network, actor, "kill_switch.rearm", {})
    _notify(network, "kill_switch", f"Kill switch re-armed by {actor}", {"engaged": False, "actor": actor})
    return {"network": network, "engaged": False}
