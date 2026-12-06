"""Order management (C3/C4): intent -> risk gate -> (human approval) -> venue, with a resting stop.

Flow
  process_intent(id)   load intent, run the gate, record gate_decisions, then pending_approval or submit.
  approve_intent(...)  re-runs the gate with the (possibly edited) notional; the gate has the last word.
  submit_intent(...)   entry order, then a reduce-only stop_market trigger resting ON THE VENUE (and TP).
  attach_protective(...) called by the fill sync: places a deferred stop once a resting entry fills, and
                       resizes stop/TP when more of the entry fills.
  reduce_position(...) operator/chat-confirmed reduce-only market order, gated, submitted directly.
  cancel_all_orders / flatten_all  used by the kill switch.

Decisions
  * Mainnet is always approval mode, regardless of desk_state.mode.
  * Operator- or chat-initiated reductions submit right after the gate: the human already confirmed
    them (UI button / single-use chat confirmation), and they only ever shrink risk.
  * If the protective stop cannot be placed, the entry is not left naked: any resting remainder is
    cancelled and any filled quantity is closed with a reduce-only market order, and a loud alert fires.
  * flatten_all bypasses the gate on purpose: it is the kill switch's emergency exit and the gate
    would (correctly) refuse everything while the kill switch is engaged. Orders are still reduce-only.
  * Idempotent retry: on VenueTimeout we look the cloid up on the venue and adopt it if present;
    otherwise we retry with the SAME cloid. The orders row is created once (UNIQUE network+cloid).
"""
from __future__ import annotations

import json
import math
import time
import types
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from desk.db import execute, fetch_one, tx
from desk.execution import orders
from desk.log import get_logger
from desk.types import (
    TERMINAL_STATES,
    DeskEvent,
    GateCheck,
    GateResult,
    IllegalTransition,
    OrderIntent,
    OrderState,
    OrderType,
    Side,
    TimeInForce,
)

log = get_logger(__name__)

MAX_PLACE_ATTEMPTS = 3
BACKOFF_SECONDS = 0.5
_sleep = time.sleep  # tests patch this


class OMSError(Exception):
    pass


class OMSRefused(OMSError):
    """Kill switch engaged or network locked."""


class _FallbackVenueTimeout(Exception):
    pass


# ---------------------------------------------------------------- lazy dependency lookups
def _venue(network: str):
    from desk.execution.venue import get_venue

    return get_venue(network)  # type: ignore[arg-type]


def _gate():
    """Returns (build_context, check)."""
    from desk.risk.gate import build_context, check

    return build_context, check


def _rounding():
    try:
        from desk.execution import rounding

        return rounding
    except ImportError:  # module built in parallel; minimal equivalent so the OMS stays importable
        def round_size(size, sz_decimals):
            q = Decimal(1).scaleb(-int(sz_decimals))
            return float(Decimal(str(size)).quantize(q, rounding="ROUND_DOWN"))

        def round_price(px, sz_decimals, side=None):
            decimals = max(0, 6 - int(sz_decimals))
            return float(f"{float(f'{px:.5g}'):.{decimals}f}")

        def notional_to_size(notional_usd, px, sz_decimals):
            return round_size(notional_usd / px, sz_decimals)

        return types.SimpleNamespace(round_size=round_size, round_price=round_price,
                                     notional_to_size=notional_to_size)


def _cloid_for(intent_id: UUID, kind: str) -> str:
    try:
        from desk.execution.cloid import cloid_for

        return cloid_for(intent_id, kind)
    except ImportError:
        import hashlib

        return "0x" + hashlib.sha256(f"{intent_id}:{kind}".encode()).hexdigest()[:32]


def _new_cloid() -> str:
    try:
        from desk.execution.cloid import new_cloid

        return new_cloid()
    except ImportError:
        return "0x" + uuid4().hex


def _venue_types():
    from desk.execution.venue import VenueOrderAck, VenueOrderRequest

    return VenueOrderRequest, VenueOrderAck


def _is_timeout(exc: BaseException) -> bool:
    return isinstance(exc, (TimeoutError, _FallbackVenueTimeout)) or any(
        c.__name__ == "VenueTimeout" for c in type(exc).__mro__)


def _alert(kind: str, message: str, network: str, **fields: Any) -> None:
    try:
        from desk.alerts import send

        send(kind, message, network, **fields)
    except ImportError:
        log.warning("alert.unavailable", kind=kind, network=network, message=message)
    except Exception as e:  # alerts must never break trading
        log.warning("alert.failed", kind=kind, network=network, error=str(e))


def _publish(type_: str, network: str, data: dict, run_id=None, order_id=None) -> None:
    try:
        from desk.events import publish

        publish(DeskEvent(type=type_, network=network, run_id=run_id, order_id=order_id, data=data))
    except Exception as e:
        log.warning("event.publish_failed", type=type_, network=network, error=str(e))


def _audit(network: str, actor: str, action: str, payload: dict | None = None, run_id=None,
           order_id=None) -> None:
    from desk.audit import audit

    audit(network, actor, action, payload, run_id=run_id, order_id=order_id)


def _now() -> datetime:
    return datetime.now(UTC)


# ---------------------------------------------------------------- desk state
def _desk_state(network: str) -> dict:
    return fetch_one("SELECT * FROM desk_state WHERE network = :n", {"n": network}) or {
        "kill_engaged": False, "trading_unlocked": network != "mainnet", "mode": "approval"}


def _kill_engaged(network: str) -> bool:
    try:
        from desk.risk.kill import is_engaged

        if is_engaged(network):  # type: ignore[arg-type]
            return True
    except ImportError:
        pass
    return bool(_desk_state(network)["kill_engaged"])


def refusal_reason(network: str) -> str | None:
    """Why this network refuses new orders right now (None = accepting)."""
    if _kill_engaged(network):
        return "kill switch engaged"
    if not _desk_state(network)["trading_unlocked"]:
        return f"{network} trading is locked"
    return None


def _requires_approval(network: str) -> bool:
    if network == "mainnet":
        return True
    try:
        from desk.settings import network_config

        if network_config(network).force_approval_mode:  # type: ignore[arg-type]
            return True
    except Exception:
        pass
    return _desk_state(network)["mode"] != "auto"


# ---------------------------------------------------------------- intents + gate
def _load_intent(intent_id: UUID) -> dict:
    row = fetch_one("SELECT * FROM intents WHERE id = :id", {"id": intent_id})
    if row is None:
        raise OMSError(f"intent {intent_id} not found")
    return row


def _update_returning(sql: str, params: dict) -> dict | None:
    with tx() as c:  # fetch_one without a conn never commits
        return fetch_one(sql, params, conn=c)


def _f(v) -> float | None:
    return None if v is None else float(v)


def _effective_notional(row: dict) -> float:
    if row.get("pm_decision") == "resize" and row.get("pm_notional") is not None:
        return float(row["pm_notional"])
    return float(row["notional_usd"])


def _intent_from_row(row: dict, notional_usd: float | None = None) -> OrderIntent:
    return OrderIntent(
        symbol=row["symbol"], side=Side(row["side"]),
        notional_usd=notional_usd if notional_usd is not None else _effective_notional(row),
        order_type=OrderType(row["order_type"]), limit_price=_f(row["limit_px"]),
        leverage=float(row["leverage"]), stop_loss=_f(row["stop_loss"]), take_profit=_f(row["take_profit"]),
        reduce_only=bool(row["reduce_only"]), time_in_force=TimeInForce(row["tif"]),
        thesis=row["thesis"], invalidation=row["invalidation"],
    )


def _set_status(intent_id: UUID, status: str, **cols: Any) -> None:
    sets = ", ".join(["status = :status"] + [f"{k} = :{k}" for k in cols])
    execute(f"UPDATE intents SET {sets} WHERE id = :id", {"id": intent_id, "status": status, **cols})


def _run_gate(row: dict, notional_usd: float | None = None) -> GateResult:
    """Build the OrderIntent, run the plain-code gate, add the OMS double-check, never raise."""
    network = row["network"]
    try:
        intent = _intent_from_row(row, notional_usd)
    except Exception as e:
        return GateResult(passed=False, network=network, checks=[
            GateCheck(name="intent_validation", passed=False, detail=str(e))])
    try:
        build_context, check = _gate()
        result = check(intent, build_context(network, row["symbol"]))
    except Exception as e:
        log.error("gate.error", network=network, intent_id=str(row["id"]), error=str(e))
        return GateResult(passed=False, network=network, checks=[
            GateCheck(name="gate_error", passed=False, detail=f"gate unavailable: {e}")])
    refused = refusal_reason(network)
    if refused:
        name = "kill_switch" if "kill" in refused else "mainnet_lock"
        result = GateResult(passed=False, network=network, md_ts=result.md_ts, checks=[
            *result.checks, GateCheck(name=name, passed=False, detail=f"OMS double-check: {refused}")])
    return result


def _record_gate(row: dict, result: GateResult, actor: str, notional_usd: float | None = None) -> None:
    network = row["network"]
    checks = [c.model_dump() for c in result.checks]
    execute(
        "INSERT INTO gate_decisions (network, intent_id, passed, checks, reason, md_ts)"
        " VALUES (:n, :i, :p, CAST(:c AS JSONB), :r, :md)",
        {"n": network, "i": row["id"], "p": result.passed, "c": json.dumps(checks, default=str),
         "r": result.reason, "md": result.md_ts},
    )
    _audit(network, actor, "gate.decision",
           {"intent_id": str(row["id"]), "passed": result.passed, "reason": result.reason,
            "notional_usd": notional_usd if notional_usd is not None else _effective_notional(row)},
           run_id=row.get("run_id"))
    _publish("gate.result", network, {"intent_id": str(row["id"]), "passed": result.passed,
                                      "reason": result.reason, "checks": checks}, run_id=row.get("run_id"))
    log.info("gate.result", network=network, intent_id=str(row["id"]), passed=result.passed,
             reason=result.reason)


def _gate_rejected(row: dict, result: GateResult) -> dict:
    _set_status(row["id"], "gate_rejected")
    _alert("gate_rejected", f"{row['symbol']} {row['side']} rejected by risk gate: {result.reason}",
           row["network"], intent_id=str(row["id"]), symbol=row["symbol"])
    return {"intent_id": row["id"], "status": "gate_rejected", "gate": result, "order_id": None}


# ---------------------------------------------------------------- public API
def process_intent(intent_id: UUID, actor: str = "system") -> dict:
    """Gate a freshly proposed intent. Returns {intent_id, status, gate, order_id}."""
    row = _load_intent(intent_id)
    network = row["network"]
    if row["status"] != "proposed":
        log.info("intent.already_processed", network=network, intent_id=str(intent_id), status=row["status"])
        return {"intent_id": intent_id, "status": row["status"], "gate": None, "order_id": None}
    if row.get("pm_decision") == "reject":
        _set_status(intent_id, "pm_rejected")
        _audit(network, actor, "intent.pm_rejected", {"intent_id": str(intent_id), "reason": row.get("pm_reason")},
               run_id=row.get("run_id"))
        return {"intent_id": intent_id, "status": "pm_rejected", "gate": None, "order_id": None}

    result = _run_gate(row)
    _record_gate(row, result, actor)
    if not result.passed:
        return _gate_rejected(row, result)
    if _requires_approval(network):
        _set_status(intent_id, "pending_approval")
        _audit(network, actor, "intent.pending_approval", {"intent_id": str(intent_id)}, run_id=row.get("run_id"))
        _alert("approval_needed", f"{row['symbol']} {row['side']} ${_effective_notional(row):.2f} awaits approval",
               network, intent_id=str(intent_id))
        return {"intent_id": intent_id, "status": "pending_approval", "gate": result, "order_id": None}
    return submit_intent(intent_id, result, actor=actor)


def approve_intent(intent_id: UUID, actor: str, notional_override: float | None = None) -> dict:
    """Human approval. Re-runs the gate with the (possibly edited) notional before anything is sent."""
    if notional_override is not None and notional_override <= 0:
        raise OMSError("notional_override must be > 0")
    # Claim the intent atomically so a double click cannot submit twice.
    claimed = _update_returning(
        "UPDATE intents SET status = 'approved', approved_by = :a, approved_at = now()"
        " WHERE id = :id AND status = 'pending_approval' RETURNING *", {"id": intent_id, "a": actor})
    if claimed is None:
        row = _load_intent(intent_id)
        raise OMSError(f"intent {intent_id} is {row['status']}, not pending_approval")
    network = claimed["network"]
    _audit(network, actor, "intent.approve", {"intent_id": str(intent_id), "notional_override": notional_override},
           run_id=claimed.get("run_id"))
    result = _run_gate(claimed, notional_override)
    _record_gate(claimed, result, actor, notional_override)
    if not result.passed:
        return _gate_rejected(claimed, result)
    return submit_intent(intent_id, result, notional_usd=notional_override, actor=actor)


def reject_intent(intent_id: UUID, actor: str, reason: str) -> dict:
    row = _update_returning("UPDATE intents SET status = 'rejected_by_human', approved_by = :a, approved_at = now()"
                    " WHERE id = :id AND status = 'pending_approval' RETURNING *", {"id": intent_id, "a": actor})
    if row is None:
        cur = _load_intent(intent_id)
        raise OMSError(f"intent {intent_id} is {cur['status']}, not pending_approval")
    _audit(row["network"], actor, "intent.reject", {"intent_id": str(intent_id), "reason": reason},
           run_id=row.get("run_id"))
    log.info("intent.rejected_by_human", network=row["network"], intent_id=str(intent_id), reason=reason)
    return {"intent_id": intent_id, "status": "rejected_by_human"}


def submit_intent(intent_id: UUID, gate_result: GateResult, notional_usd: float | None = None,
                  actor: str = "system", size: float | None = None) -> dict:
    """Send the entry order, then attach the resting stop (and TP). Only called with a passing gate."""
    row = _load_intent(intent_id)
    network = row["network"]
    if not gate_result.passed:
        raise OMSError("submit_intent requires a passing gate result")
    refused = refusal_reason(network)
    if refused:
        raise OMSRefused(refused)
    intent = _intent_from_row(row, notional_usd)
    venue = _venue(network)
    rnd = _rounding()
    rules = venue.asset_rules(intent.symbol)
    szd = rules.sz_decimals
    mark, _mark_ts = venue.mark_price(intent.symbol)
    ref_px = intent.limit_price or mark
    if size is None:
        size = rnd.notional_to_size(intent.notional_usd, ref_px, szd)
    size = rnd.round_size(size, szd)
    if size <= 0:
        raise OMSError(f"notional {intent.notional_usd} rounds to zero size at {ref_px}")
    limit_px = rnd.round_price(intent.limit_price, szd, intent.side.value) if intent.limit_price else None
    md_ts = gate_result.md_ts
    if not intent.reduce_only and hasattr(venue, "set_leverage"):
        try:  # Hyperliquid applies it before the next entry; paper ignores leverage
            venue.set_leverage(intent.symbol, intent.leverage)
        except Exception as e:
            log.warning("oms.set_leverage_failed", network=network, symbol=intent.symbol, error=str(e))

    entry_id = orders.create_order(
        network=network, client_order_id=_cloid_for(intent_id, "entry"),
        kind="close" if intent.reduce_only else "entry", symbol=intent.symbol, side=intent.side.value,
        size=size, order_type=intent.order_type.value, intent_id=intent_id, limit_px=limit_px,
        reduce_only=intent.reduce_only, tif=intent.time_in_force.value, md_ts=md_ts, actor=actor)
    _set_status(intent_id, "submitted")
    _audit(network, actor, "order.submit", {"intent_id": str(intent_id), "size": size, "limit_px": limit_px},
           run_id=row.get("run_id"), order_id=entry_id)
    entry = _send(entry_id, venue, md_ts)
    out = {"intent_id": intent_id, "status": "submitted", "gate": gate_result, "order_id": entry_id,
           "state": entry["state"], "stop_order_id": None, "tp_order_id": None}
    if entry["state"] in ("rejected", "expired", "cancelled"):
        _alert("order_rejected", f"{intent.symbol} entry {entry['state']}: {entry.get('error')}", network,
               order_id=str(entry_id))
        return out
    if intent.reduce_only:
        return out

    # Protective orders: sized to what filled, or the full size if the entry is still resting.
    filled = float(entry["filled_size"] or 0)
    prot_size = rnd.round_size(filled if filled > 0 else size, szd)
    exit_side = "sell" if intent.side == Side.buy else "buy"
    stop_state, stop_id = None, None
    if intent.stop_loss is None:
        log.error("order.no_stop", network=network, order_id=str(entry_id))
    else:
        try:
            stop_id = orders.create_order(
                network=network, client_order_id=_cloid_for(intent_id, "stop"), kind="stop",
                symbol=intent.symbol, side=exit_side, size=prot_size, order_type="stop_market",
                intent_id=intent_id, parent_order_id=entry_id,
                trigger_px=rnd.round_price(intent.stop_loss, szd, None), reduce_only=True, md_ts=md_ts,
                actor=actor)
            stop_state = _send(stop_id, venue, md_ts)["state"]
        except Exception as e:
            log.error("order.stop_error", network=network, order_id=str(entry_id), error=str(e))
            stop_state = "error"
    out["stop_order_id"] = stop_id
    if stop_state not in ("acknowledged", "filled", "partially_filled"):
        if _entry_resting_unfilled(entry_id):
            # Some venues (the paper venue, possibly Hyperliquid) refuse a reduce-only trigger while there is
            # no position yet. Nothing is filled, so nothing is unprotected: the fill sync attaches the stop
            # (and TP) as soon as the entry fills. See attach_protective.
            log.warning("order.stop_deferred", network=network, order_id=str(entry_id))
            _audit(network, actor, "order.stop_deferred", {"entry_id": str(entry_id)}, run_id=row.get("run_id"),
                   order_id=entry_id)
            out.update(status="stop_deferred")
            return out
        _unwind_naked_entry(row, entry_id, venue, rnd, szd, exit_side, actor)
        out.update(status="stop_failed", state=orders.get_order(entry_id)["state"])
        return out

    if intent.take_profit is not None:
        try:
            tp_id = orders.create_order(
                network=network, client_order_id=_cloid_for(intent_id, "take_profit"), kind="take_profit",
                symbol=intent.symbol, side=exit_side, size=prot_size, order_type="take_profit_market",
                intent_id=intent_id, parent_order_id=entry_id,
                trigger_px=rnd.round_price(intent.take_profit, szd, None), reduce_only=True, md_ts=md_ts,
                actor=actor)
            out["tp_order_id"] = tp_id
            if _send(tp_id, venue, md_ts)["state"] == "rejected":
                _alert("take_profit_failed", f"{intent.symbol} take-profit rejected (stop is resting)", network,
                       order_id=str(entry_id))
        except Exception as e:  # stop protects the position; TP failure is not fatal
            _alert("take_profit_failed", f"{intent.symbol} take-profit failed: {e}", network,
                   order_id=str(entry_id))
    if entry["state"] == "filled":
        _alert("fill", f"{intent.symbol} {intent.side.value} {filled} @ {entry.get('avg_fill_px')}", network,
               order_id=str(entry_id))
    return out


def _entry_resting_unfilled(entry_id: UUID) -> bool:
    e = orders.get_order(entry_id)
    return (e["state"] == "acknowledged" and float(e["filled_size"] or 0) == 0
            and (e["tif"] or "Gtc") != "Ioc")


_LIVE = ("submitted", "acknowledged", "partially_filled")


def attach_protective(entry_id: UUID, venue=None, actor: str = "system") -> dict:
    """Make sure a filled (or part-filled) entry has a resting reduce-only stop (and TP) covering what has
    filled. Called by the fill sync. Places them when they were deferred, and replaces them when more of the
    entry filled since they were placed. If the stop cannot be placed, the entry is unwound."""
    from desk.db import fetch_all

    entry = orders.get_order(entry_id)
    if entry is None or entry["kind"] != "entry" or entry["intent_id"] is None:
        return {"action": "none"}
    filled = float(entry["filled_size"] or 0)
    if filled <= 0:
        return {"action": "none"}
    row = _load_intent(entry["intent_id"])
    if row["stop_loss"] is None:
        return {"action": "none"}
    network = row["network"]
    venue = venue or _venue(network)
    rnd = _rounding()
    szd = venue.asset_rules(entry["symbol"]).sz_decimals
    size = rnd.round_size(filled, szd)
    if size <= 0:
        return {"action": "none"}
    exit_side = "sell" if entry["side"] == "buy" else "buy"
    prot = fetch_all("SELECT * FROM orders WHERE parent_order_id = :p AND kind IN ('stop', 'take_profit')",
                     {"p": entry_id})
    result: dict = {"action": "none", "size": size}
    specs = [("stop", "stop_market", row["stop_loss"])]
    if row.get("take_profit") is not None:
        specs.append(("take_profit", "take_profit_market", row["take_profit"]))
    for kind, otype, px in specs:
        mine = [p for p in prot if p["kind"] == kind]
        live = [p for p in mine if p["state"] in _LIVE]
        if any(p["state"] == "filled" for p in mine):
            continue  # protection already triggered; the position is closed
        if live and all(float(p["size"]) >= size - 1e-12 for p in live):
            continue  # already covers everything that filled
        for p in live:  # smaller than the filled size: replace it
            try:
                venue.cancel(entry["symbol"], p["client_order_id"])
                orders.transition(p["id"], "cancelled", error="replaced: entry filled further")
            except Exception as e:
                log.warning("order.protective_replace_cancel_failed", network=network, order_id=str(p["id"]),
                            error=str(e))
        oid = orders.create_order(
            network=network, client_order_id=_cloid_for(row["id"], f"{kind}:{len(mine) + 1}"), kind=kind,
            symbol=entry["symbol"], side=exit_side, size=size, order_type=otype, intent_id=row["id"],
            parent_order_id=entry_id, trigger_px=rnd.round_price(float(px), szd, None), reduce_only=True,
            actor=actor)
        state = _send(oid, venue, None)["state"]
        result[kind] = state
        result["action"] = "placed"
        if state not in _LIVE + ("filled",):
            if kind == "stop":
                _unwind_naked_entry(row, entry_id, venue, rnd, szd, exit_side, actor)
                result["action"] = "unwound"
                return result
            _alert("take_profit_failed", f"{entry['symbol']} take-profit rejected (stop is resting)", network,
                   order_id=str(entry_id))
    if result["action"] == "placed":
        _audit(network, actor, "order.protective_attached", {"entry_id": str(entry_id), "size": size,
                                                              **{k: v for k, v in result.items() if k != "action"}},
               order_id=entry_id)
    return result


def _unwind_naked_entry(row: dict, entry_id: UUID, venue, rnd, szd: int, exit_side: str, actor: str) -> None:
    """Stop placement failed: cancel any resting entry and close any filled quantity."""
    network = row["network"]
    _alert("stop_failed", f"STOP PLACEMENT FAILED for {row['symbol']} entry {entry_id}; unwinding entry",
           network, order_id=str(entry_id), severity="critical")
    entry = orders.get_order(entry_id)
    venue_filled = 0.0
    if OrderState(entry["state"]) not in TERMINAL_STATES:
        cancelled = False
        try:
            cancelled = bool(venue.cancel(row["symbol"], entry["client_order_id"]))
        except Exception as e:
            log.error("order.cancel_failed", network=network, order_id=str(entry_id), error=str(e))
        # The entry may have filled after its ack: read the venue's own record before deciding what to close.
        found = _lookup(venue, entry["client_order_id"], log.bind(network=network, order_id=str(entry_id)))
        if found is not None:
            venue_filled = _ack_from_venue(entry["client_order_id"], found).filled_size or 0.0
        if not cancelled:
            _alert("cancel_failed", f"{row['symbol']} entry {entry_id} cancel not confirmed after stop failure",
                   network, order_id=str(entry_id), severity="critical")
        try:
            orders.transition(entry_id, "cancelled", error="stop placement failed",
                              filled_size=max(float(entry["filled_size"] or 0), venue_filled))
        except Exception as e:
            log.error("order.cancel_transition_failed", network=network, order_id=str(entry_id), error=str(e))
    filled = rnd.round_size(max(float(orders.get_order(entry_id)["filled_size"] or 0), venue_filled), szd)
    if filled > 0:
        close_id = orders.create_order(
            network=network, client_order_id=_cloid_for(row["id"], "close"), kind="close",
            symbol=row["symbol"], side=exit_side, size=filled, order_type="market", intent_id=row["id"],
            parent_order_id=entry_id, reduce_only=True, tif="Ioc", actor=actor)
        state = _send(close_id, venue, None)["state"]
        if state not in ("filled", "partially_filled", "acknowledged"):
            _alert("flatten_failed", f"{row['symbol']} unprotected position could not be closed", network,
                   order_id=str(close_id), severity="critical")
    _audit(network, actor, "order.unwind_after_stop_failure", {"entry_id": str(entry_id), "closed": filled},
           order_id=entry_id)


# ---------------------------------------------------------------- venue I/O
def _send(order_id: UUID, venue, md_ts: datetime | None) -> dict:
    """intent -> checked -> submitted -> venue -> ack state. Returns the final orders row."""
    row = orders.get_order(order_id)
    if row["state"] == "intent":
        orders.transition(order_id, "checked")
    row = orders.transition(order_id, "submitted", submitted_at=_now())
    VenueOrderRequest, _ = _venue_types()
    req = VenueOrderRequest(
        client_order_id=row["client_order_id"], symbol=row["symbol"], side=row["side"], size=float(row["size"]),
        order_type=row["order_type"], limit_px=_f(row["limit_px"]), trigger_px=_f(row["trigger_px"]),
        reduce_only=bool(row["reduce_only"]), tif=row["tif"] or "Gtc")
    try:
        ack = place_idempotent(venue, req, network=row["network"], order_id=order_id)
    except Exception as e:
        log.error("order.place_failed", network=row["network"], order_id=str(order_id), error=str(e))
        _alert("order_failed", f"{row['symbol']} {row['kind']} order failed: {e}", row["network"],
               order_id=str(order_id))
        return orders.transition(order_id, "rejected", error=str(e)[:500])
    return _apply_ack(order_id, ack, md_ts)


def place_idempotent(venue, req, network: str, order_id: UUID | None = None):
    """place_order with timeout-safe retries. Never creates a second venue order for one cloid."""
    blog = log.bind(network=network, order_id=str(order_id), cloid=req.client_order_id)
    last: BaseException | None = None
    for attempt in range(1, MAX_PLACE_ATTEMPTS + 1):
        try:
            return venue.place_order(req)
        except Exception as e:
            if not _is_timeout(e):
                raise
            last = e
            blog.warning("order.place_timeout", attempt=attempt)
            found = _lookup(venue, req.client_order_id, blog)
            if found is not None:
                blog.info("order.adopted_after_timeout", attempt=attempt)
                return _ack_from_venue(req.client_order_id, found)
            if attempt < MAX_PLACE_ATTEMPTS:
                _sleep(BACKOFF_SECONDS * 2 ** (attempt - 1))
    found = _lookup(venue, req.client_order_id, blog)
    if found is not None:
        return _ack_from_venue(req.client_order_id, found)
    raise OMSError(f"venue timeout after {MAX_PLACE_ATTEMPTS} attempts: {last}")


def _lookup(venue, cloid: str, blog) -> dict | None:
    try:
        return venue.get_order_by_cloid(cloid)
    except Exception as e:
        blog.warning("order.lookup_failed", error=str(e))
        return None


def _ack_from_venue(cloid: str, found: dict):
    """Map a venue order-status dict (shape varies by venue) into a VenueOrderAck."""
    _, VenueOrderAck = _venue_types()
    raw = str(found.get("status") or found.get("state") or "acknowledged").lower()
    filled = float(found.get("filled_size") or found.get("filled") or 0)
    if raw in ("filled",):
        status = "filled"
    elif filled > 0 and (raw in ("canceled", "cancelled", "margincanceled") or raw.endswith("canceled")):
        status = "partially_filled"  # e.g. an IOC that part-filled: the filled part still needs its stop
    elif raw in ("rejected", "canceled", "cancelled", "margincanceled") or raw.endswith("rejected"):
        status = "rejected"
    elif filled > 0 or raw == "partially_filled":
        status = "partially_filled"
    else:
        status = "acknowledged"
    oid = found.get("venue_order_id") or found.get("oid")
    return VenueOrderAck(client_order_id=cloid, status=status, venue_order_id=str(oid) if oid else None,
                         filled_size=filled, avg_px=_f(found.get("avg_px") or found.get("avg_fill_px")),
                         error=found.get("error"), acked_at=found.get("acked_at"))


def _apply_ack(order_id: UUID, ack, md_ts: datetime | None) -> dict:
    acked_at = ack.acked_at or _now()
    fields: dict[str, Any] = {"acked_at": acked_at, "venue_order_id": ack.venue_order_id,
                              "filled_size": ack.filled_size or 0, "avg_fill_px": ack.avg_px}
    if md_ts is not None:
        fields["latency_ms"] = latency_ms(md_ts, acked_at)
    if ack.error:
        fields["error"] = str(ack.error)[:500]
    status = ack.status if ack.status in ("acknowledged", "filled", "partially_filled", "rejected") else "rejected"
    try:
        return orders.transition(order_id, status, **fields)
    except IllegalTransition:
        # The row moved under us while the venue call was in flight (the kill switch marks open orders
        # cancelled). The venue's answer is the truth: record it so the stop is still placed for any fill.
        row = orders.get_order(order_id)
        _alert("order_state_race", f"{row['symbol']} {row['kind']} was {row['state']} locally but the venue "
               f"answered {status}; local state corrected", row["network"], order_id=str(order_id),
               severity="critical")
        return orders.correct_from_venue(order_id, status, f"venue ack after local {row['state']}", **fields)


def latency_ms(md_ts: datetime, acked_at: datetime) -> int:
    """Signal-to-ack latency: last market-data message the gate used -> venue ack."""
    if md_ts.tzinfo is None:
        md_ts = md_ts.replace(tzinfo=UTC)
    if acked_at.tzinfo is None:
        acked_at = acked_at.replace(tzinfo=UTC)
    return int(round((acked_at - md_ts).total_seconds() * 1000))


# ---------------------------------------------------------------- operator actions
def reduce_position(network: str, symbol: str, fraction: float, actor: str, origin: str = "operator") -> dict:
    """Reduce-only market order for `fraction` of the position. Gated; submitted without a second approval
    because the human already confirmed it (operator button or single-use chat confirmation)."""
    if not 0 < fraction <= 1:
        raise OMSError("fraction must be in (0, 1]")
    if origin not in ("operator", "chat"):
        raise OMSError("origin must be operator or chat")
    refused = refusal_reason(network)
    if refused:
        raise OMSRefused(refused)
    venue = _venue(network)
    pos = next((p for p in venue.account().positions if p.symbol == symbol and p.size != 0), None)
    if pos is None:
        raise OMSError(f"no open {symbol} position on {network}")
    rnd = _rounding()
    szd = venue.asset_rules(symbol).sz_decimals
    size = rnd.round_size(abs(pos.size) if fraction == 1 else abs(pos.size) * fraction, szd)
    if size <= 0:
        raise OMSError("reduction rounds to zero size")
    mark, _ = venue.mark_price(symbol)
    side = "sell" if pos.size > 0 else "buy"
    intent_id = uuid4()
    execute(
        "INSERT INTO intents (id, network, origin, symbol, side, notional_usd, order_type, leverage,"
        " reduce_only, tif, thesis, invalidation, status)"
        " VALUES (:id, :n, :o, :s, :side, :notional, 'market', 1, true, 'Ioc', :thesis, 'n/a', 'proposed')",
        {"id": intent_id, "n": network, "o": origin, "s": symbol, "side": side,
         # floor to the cent: rounding up would make a 100% close exceed the position value at the gate
         "notional": max(math.floor(size * mark * 100) / 100, 0.01),
         "thesis": f"{origin} reduce {fraction:.0%} of {symbol} by {actor}"},
    )
    _audit(network, actor, "position.reduce", {"intent_id": str(intent_id), "symbol": symbol,
                                               "fraction": fraction, "size": size, "origin": origin})
    row = _load_intent(intent_id)
    result = _run_gate(row)
    _record_gate(row, result, actor)
    if not result.passed:
        return _gate_rejected(row, result)
    _set_status(intent_id, "approved", approved_by=actor, approved_at=_now())
    out = submit_intent(intent_id, result, actor=actor, size=size)
    try:
        if not any(p.symbol == symbol and p.size for p in venue.account().positions):
            cancel_protective_orders(network, symbol, actor)
    except Exception as e:  # the close itself succeeded; a leftover reduce-only stop cannot open a position
        log.warning("oms.cancel_protective_failed", network=network, symbol=symbol, error=str(e))
    return out


def cancel_protective_orders(network: str, symbol: str, actor: str) -> int:
    """After a position is closed, cancel its resting stop / take-profit so nothing is left on the book."""
    from desk.db import fetch_all

    venue = _venue(network)
    rows = fetch_all("SELECT id, client_order_id FROM orders WHERE network = :n AND symbol = :s"
                     " AND kind IN ('stop', 'take_profit') AND state IN ('submitted', 'acknowledged')",
                     {"n": network, "s": symbol})
    for r in rows:
        try:
            venue.cancel(symbol, r["client_order_id"])
            orders.transition(r["id"], "cancelled", error=f"position closed by {actor}")
        except Exception as e:
            log.warning("order.cancel_protective_failed", network=network, order_id=str(r["id"]), error=str(e))
    if rows:
        _audit(network, actor, "orders.cancel_protective", {"symbol": symbol, "count": len(rows)})
    return len(rows)


def cancel_all_orders(network: str, actor: str) -> int:
    """Cancel every open order on the venue and mark local open orders cancelled. Not blocked by the kill
    switch (the kill switch calls it)."""
    venue = _venue(network)
    n = venue.cancel_all()
    open_rows = _open_order_rows(network)
    for r in open_rows:
        try:
            orders.transition(r["id"], "cancelled", error=f"cancel_all by {actor}")
        except Exception as e:
            log.warning("order.cancel_all_transition_failed", network=network, order_id=str(r["id"]), error=str(e))
    _audit(network, actor, "orders.cancel_all", {"venue_cancelled": n, "local_cancelled": len(open_rows)})
    log.info("orders.cancel_all", network=network, venue_cancelled=n, local_cancelled=len(open_rows))
    return n


def _open_order_rows(network: str) -> list[dict]:
    from desk.db import fetch_all

    return fetch_all("SELECT id FROM orders WHERE network = :n AND state IN"
                     " ('checked', 'submitted', 'acknowledged', 'partially_filled')", {"n": network})


def flatten_all(network: str, actor: str) -> int:
    """Kill-switch exit: cancel all orders, then close every position with a reduce-only market order.
    Bypasses the gate deliberately (see module docstring). Returns the number of close orders sent."""
    cancel_all_orders(network, actor)
    venue = _venue(network)
    rnd = _rounding()
    sent = 0
    for pos in venue.account().positions:
        if not pos.size:
            continue
        szd = venue.asset_rules(pos.symbol).sz_decimals
        size = rnd.round_size(abs(pos.size), szd)
        if size <= 0:
            continue
        oid = orders.create_order(
            network=network, client_order_id=_new_cloid(), kind="flatten", symbol=pos.symbol,
            side="sell" if pos.size > 0 else "buy", size=size, order_type="market", reduce_only=True,
            tif="Ioc", actor=actor)
        state = _send(oid, venue, None)["state"]
        if state == "rejected":
            _alert("flatten_failed", f"flatten {pos.symbol} rejected", network, order_id=str(oid),
                   severity="critical")
        else:
            sent += 1
    _audit(network, actor, "positions.flatten_all", {"orders_sent": sent})
    return sent
