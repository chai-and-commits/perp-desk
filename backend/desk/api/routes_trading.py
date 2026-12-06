"""Approvals ticket, desk view (account/positions), orders, fills, reduce position."""
from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from desk.api.auth import require_user
from desk.api.deps import actor_for, audit_api, call, jsonable, log, need_attr, network, normalize_result
from desk.api.routes_status import check_symbol
from desk.db import fetch_all, fetch_one

router = APIRouter(prefix="/api", tags=["trading"])

OPEN_STATES = ("intent", "checked", "submitted", "acknowledged", "partially_filled")


# ---------------- approvals ----------------
def _latest_gate(intent_id) -> dict | None:
    return fetch_one("SELECT * FROM gate_decisions WHERE intent_id = :i ORDER BY id DESC LIMIT 1",
                     {"i": intent_id})


def _gate_view(row: dict | None) -> dict | None:
    if not row:
        return None
    return {"passed": row["passed"], "checks": row["checks"] or [], "reason": row.get("reason"),
            "md_ts": row.get("md_ts"), "id": row["id"]}


@router.get("/approvals")
def approvals() -> list[dict]:
    rows = fetch_all("SELECT * FROM intents WHERE status = 'pending_approval' AND network = :n "
                     "ORDER BY created_at DESC", {"n": network()})
    return jsonable([{"intent": r, "evidence": r.get("evidence") or [], "gate": _gate_view(_latest_gate(r["id"])),
                      "run_id": r.get("run_id"), "network": r["network"]} for r in rows])


def _intent_or_404(intent_id: UUID) -> dict:
    row = fetch_one("SELECT * FROM intents WHERE id = :i AND network = :n", {"i": intent_id, "n": network()})
    if not row:
        raise HTTPException(status_code=404, detail="intent not found on the active network")
    return row


@router.get("/approvals/{intent_id}/preview")
def approval_preview(intent_id: UUID, notional_usd: float | None = Query(default=None, gt=0)) -> dict:
    """Extra (not in API.md): dry-run the gate with an edited size so the ticket can show it before approve."""
    from desk.types import OrderIntent

    row = _intent_or_404(intent_id)
    build_context = need_attr("desk.risk.gate", "build_context")
    check = need_attr("desk.risk.gate", "check")
    intent = call(OrderIntent, symbol=row["symbol"], side=row["side"],
                  notional_usd=float(notional_usd or row.get("pm_notional") or row["notional_usd"]),
                  order_type=row["order_type"], limit_price=_f(row.get("limit_px")),
                  leverage=float(row["leverage"]), stop_loss=_f(row.get("stop_loss")),
                  take_profit=_f(row.get("take_profit")), reduce_only=row["reduce_only"],
                  time_in_force=row["tif"], thesis=row["thesis"], invalidation=row["invalidation"])
    ctx = call(build_context, row["network"], row["symbol"])
    return {"network": row["network"], "notional_usd": intent.notional_usd, "gate": jsonable(call(check, intent, ctx))}


def _f(v):
    return float(v) if v is not None else None


class ApproveBody(BaseModel):
    notional_usd: float | None = Field(default=None, gt=0)


class RejectBody(BaseModel):
    reason: str = Field(min_length=1, max_length=2000)


@router.post("/approvals/{intent_id}/approve")
def approve(intent_id: UUID, body: ApproveBody | None = None, user: str = Depends(require_user)) -> dict:
    body = body or ApproveBody()
    _intent_or_404(intent_id)
    fn = need_attr("desk.execution.oms", "approve_intent")
    payload = {"intent_id": intent_id, "notional_usd": body.notional_usd}
    try:
        result = call(fn, intent_id, actor_for(user), notional_override=body.notional_usd)
    except HTTPException as e:
        audit_api("approve_failed", user, {**payload, "error": e.detail})
        raise
    out = normalize_result(result, network())
    audit_api("approve", user, {**payload, "result": out})
    return out


@router.post("/approvals/{intent_id}/reject")
def reject(intent_id: UUID, body: RejectBody, user: str = Depends(require_user)) -> dict:
    _intent_or_404(intent_id)
    fn = need_attr("desk.execution.oms", "reject_intent")
    result = call(fn, intent_id, actor_for(user), body.reason)
    audit_api("reject", user, {"intent_id": intent_id, "reason": body.reason})
    out = normalize_result(result, network())
    out.setdefault("ok", True)
    return out


# ---------------- desk ----------------
def _position_view(p: dict) -> dict:
    size = float(p.get("size") or 0)
    mark = _f(p.get("mark_px"))
    return {
        "symbol": p.get("symbol"),
        "size": size,
        "side": "long" if size > 0 else "short" if size < 0 else "flat",
        "entry_px": _f(p.get("entry_px")),
        "mark_px": mark,
        "liquidation_px": _f(p.get("liquidation_px", p.get("liq_px"))),
        "unrealized_pnl": _f(p.get("unrealized_pnl", p.get("upnl"))),
        "funding_paid": _f(p.get("funding_paid")) or 0.0,
        "leverage": _f(p.get("leverage")),
        "notional_usd": abs(size) * mark if mark is not None else None,
    }


def _db_open_orders(net: str) -> list[dict]:
    return fetch_all("SELECT * FROM orders WHERE network = :n AND state = ANY(:states) ORDER BY created_at DESC",
                     {"n": net, "states": list(OPEN_STATES)})


@router.get("/desk")
def desk() -> dict:
    net = network()
    try:
        from desk.execution.venue import get_venue

        venue = get_venue(net)
        acct = venue.account()
        orders = venue.open_orders()
        return jsonable({
            "network": net, "equity_usd": acct.equity_usd, "margin_used": acct.margin_used,
            "positions": [_position_view(jsonable(p)) for p in acct.positions if float(p.size) != 0],
            "open_orders": orders, "stale": False, "as_of": datetime.now(timezone.utc),
        })
    except Exception as e:  # venue down / module missing: fall back to the last stored snapshot
        log.warning("api.desk_venue_failed", error=str(e), network=net)
    snap = fetch_one("SELECT * FROM account_snapshots WHERE network = :n ORDER BY ts DESC LIMIT 1", {"n": net})
    positions = (snap or {}).get("positions") or []
    return jsonable({
        "network": net,
        "equity_usd": snap["equity_usd"] if snap else None,
        "margin_used": snap.get("margin_used") if snap else None,
        "positions": [_position_view(p) for p in positions if float(p.get("size") or 0) != 0],
        "open_orders": _db_open_orders(net),
        "stale": True,
        "as_of": snap["ts"] if snap else None,
    })


# ---------------- orders / fills ----------------
@router.get("/orders")
def orders(limit: int = Query(default=100, ge=1, le=1000), state: str | None = None,
           include: str | None = None) -> list[dict]:
    sql = "SELECT * FROM orders WHERE network = :n"
    params: dict = {"n": network(), "lim": limit}
    if state:
        sql += " AND state = :st"
        params["st"] = state
    rows = fetch_all(sql + " ORDER BY created_at DESC LIMIT :lim", params)
    if include == "events" and rows:
        evs = fetch_all("SELECT * FROM order_events WHERE order_id = ANY(:ids) ORDER BY id",
                        {"ids": [r["id"] for r in rows]})
        by: dict = {}
        for e in evs:
            by.setdefault(e["order_id"], []).append(e)
        for r in rows:
            r["events"] = by.get(r["id"], [])
    return jsonable(rows)


@router.get("/orders/{order_id}")
def order_detail(order_id: UUID) -> dict:
    order = fetch_one("SELECT * FROM orders WHERE id = :id AND network = :n", {"id": order_id, "n": network()})
    if not order:
        raise HTTPException(status_code=404, detail="order not found")
    events = fetch_all("SELECT * FROM order_events WHERE order_id = :id ORDER BY id", {"id": order_id})
    fills = fetch_all("SELECT * FROM fills WHERE order_id = :id ORDER BY ts", {"id": order_id})
    gate = fetch_one("SELECT * FROM gate_decisions WHERE order_id = :id ORDER BY id DESC LIMIT 1", {"id": order_id})
    if gate is None and order.get("intent_id"):
        gate = _latest_gate(order["intent_id"])
    return jsonable({"order": order, "events": events, "fills": fills, "gate": gate, "network": order["network"]})


@router.get("/fills")
def fills(since: datetime | None = None, limit: int = Query(default=200, ge=1, le=2000)) -> list[dict]:
    sql = "SELECT * FROM fills WHERE network = :n"
    params: dict = {"n": network(), "lim": limit}
    if since:
        sql += " AND ts >= :since"
        params["since"] = since if since.tzinfo else since.replace(tzinfo=timezone.utc)
    return jsonable(fetch_all(sql + " ORDER BY ts DESC LIMIT :lim", params))


# ---------------- reduce ----------------
class ReduceBody(BaseModel):
    fraction: float = Field(gt=0, le=1)


@router.post("/positions/{symbol}/reduce")
def reduce(symbol: str, body: ReduceBody, user: str = Depends(require_user)) -> dict:
    sym = check_symbol(symbol)
    net = network()
    fn = need_attr("desk.execution.oms", "reduce_position")
    payload = {"symbol": sym, "fraction": body.fraction}
    try:
        result = call(fn, net, sym, body.fraction, actor_for(user), origin="operator")
    except HTTPException as e:
        audit_api("reduce_failed", user, {**payload, "error": e.detail}, net=net)
        raise
    out = normalize_result(result, net)
    audit_api("reduce", user, {**payload, "result": out}, net=net)
    return out
