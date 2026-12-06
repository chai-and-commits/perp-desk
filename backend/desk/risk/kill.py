"""Kill switch (C3). Plain code: NO LLM imports, must work when the LLM provider is down.

engage() sets the DB flag FIRST so nothing new can pass the gate, then cancels resting entries and optionally
flattens. Reduce-only stops / take-profits are only cancelled once a flatten succeeded, so positions are never
left without their stop. Partial failures are collected in the summary and never raised after the flag is set.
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


PROTECTIVE_KINDS = ("stop", "take_profit")


def _cancel_venue(venue: Any, keep_protective: bool, errors: list[str]) -> tuple[int, bool]:
    """Cancel resting venue orders. With keep_protective, reduce-only orders (stops / take-profits) stay on
    the book so open positions keep their protection. Returns (cancelled, ok)."""
    list_fn, cancel_fn = getattr(venue, "open_orders", None), getattr(venue, "cancel", None)
    if keep_protective and list_fn and cancel_fn:
        try:
            resting = list_fn()
        except Exception as e:  # noqa: BLE001
            errors.append(f"open_orders: {e}")
            return 0, False
        n, ok = 0, True
        for o in resting:
            if o.reduce_only:
                continue
            if not o.client_order_id:
                errors.append(f"cancel {o.symbol} oid={o.venue_order_id}: no cloid")
                ok = False
                continue
            try:
                if cancel_fn(o.symbol, o.client_order_id):
                    n += 1
                else:
                    ok = False
                    errors.append(f"cancel {o.symbol} {o.client_order_id}: venue refused")
            except Exception as e:  # noqa: BLE001
                ok = False
                errors.append(f"cancel {o.symbol} {o.client_order_id}: {e}")
        return n, ok
    try:
        return int(venue.cancel_all() or 0), True
    except Exception as e:  # noqa: BLE001
        errors.append(f"cancel_all: {e}")
        return 0, False


def _still_open(venue: Any) -> set[str] | None:
    """Client order ids still resting on the venue, or None if the venue cannot be read."""
    fn = getattr(venue, "open_orders", None) if venue is not None else None
    if fn is None:
        return None
    try:
        return {o.client_order_id for o in fn() if o.client_order_id}
    except Exception:  # noqa: BLE001
        return None


def _cancel_local(network: str, errors: list[str], *, venue_ok: bool, still_open: set[str] | None,
                  keep_protective: bool) -> int:
    """Mark local open orders cancelled, but never one that may still be live on the venue: if the venue
    cancel failed and the venue cannot be re-read, leave local state alone so reconcile can see it."""
    if not venue_ok and still_open is None:
        errors.append("local_cancel: skipped, venue state unknown (run reconcile)")
        return 0
    try:
        n = 0
        with tx() as c:
            rows = fetch_all(
                "SELECT id, state, kind, client_order_id FROM orders "
                "WHERE network = :n AND state <> ALL(:t) FOR UPDATE",
                {"n": network, "t": list(TERMINAL)}, conn=c)
            for r in rows:
                if keep_protective and r["kind"] in PROTECTIVE_KINDS:
                    continue
                if still_open is not None and r["client_order_id"] in still_open:
                    continue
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
            elif ack.status != "filled" or (ack.filled_size or 0) < size - 1e-12:
                errors.append(f"flatten {p.symbol}: only {ack.filled_size or 0} of {size} filled ({ack.status})")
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
    venue_ok = False
    if venue is not None:
        # Entries are cancelled first; stops / take-profits stay until positions are actually flat, so a
        # kill without flatten (or a failed flatten) never leaves an open position without its stop.
        cancelled, venue_ok = _cancel_venue(venue, keep_protective=True, errors=errors)
    if flatten and venue is not None:
        flattened = _flatten(network, venue, errors)
        flat_ok = not any(e.startswith(("flatten", "account")) for e in errors)
        if flat_ok:
            extra, ok2 = _cancel_venue(venue, keep_protective=False, errors=errors)
            cancelled += extra
            venue_ok = venue_ok and ok2
    keep_protective = not (flatten and venue is not None and not any(
        e.startswith(("flatten", "account")) for e in errors))
    local = _cancel_local(network, errors, venue_ok=venue_ok, still_open=_still_open(venue),
                          keep_protective=keep_protective)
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
