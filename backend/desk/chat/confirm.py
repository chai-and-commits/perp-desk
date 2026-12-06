"""Chat write confirmations (C6).

The chat engine can only *propose* a write: it calls `create()` which stores a server-issued,
single-use, network-bound token with a 5-minute expiry. The action runs only when the UI confirm
card POSTs that token to /api/chat/confirm -> `redeem()`. A typed "yes" in chat never reaches here.
"""
from __future__ import annotations

import json
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import text

from desk.audit import audit
from desk.db import execute, fetch_one, tx
from desk.log import get_logger

log = get_logger("desk.chat.confirm")

TTL_SECONDS = 300
ACTOR = "chat:operator"
ACTIONS = ("run_analysis", "reduce_position", "kill_switch")


class ConfirmError(Exception):
    """Token cannot be redeemed. `code` is one of: not_found, used, cancelled, expired, network_mismatch."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def _active_network() -> str:
    from desk.settings import active_network

    return active_network()


def create(action: str, params: dict[str, Any], network: str, summary: str = "",
           ttl_seconds: int = TTL_SECONDS) -> dict[str, Any]:
    if action not in ACTIONS:
        raise ValueError(f"unknown chat action {action!r}")
    token = secrets.token_urlsafe(24)
    expires = datetime.now(timezone.utc) + timedelta(seconds=ttl_seconds)
    execute(
        "INSERT INTO chat_confirmations (token, network, action, params, expires_at, summary) "
        "VALUES (:t, :n, :a, CAST(:p AS JSONB), :e, :s)",
        {"t": token, "n": network, "a": action, "p": json.dumps(params, default=str), "e": expires,
         "s": summary},
    )
    audit(network, "chat", "chat.confirm_proposed", {"action": action, "params": params})
    log.info("chat.confirm_proposed", action=action, network=network)
    return {"token": token, "action": action, "params": params, "network": network,
            "expires_at": expires.isoformat(), "summary": summary}


def _claim(token: str, network: str, actor: str) -> dict:
    """Atomically mark the token used. Diagnoses why when it cannot be claimed."""
    with tx() as c:
        r = c.execute(text(
            "UPDATE chat_confirmations SET used_at = now(), used_by = :u "
            "WHERE token = :t AND used_at IS NULL AND cancelled_at IS NULL "
            "AND expires_at > now() AND network = :n "
            "RETURNING token, network, action, params"), {"t": token, "n": network, "u": actor}).first()
        row = dict(r._mapping) if r else None
    if row:
        return row
    cur = fetch_one("SELECT network, used_at, cancelled_at, expires_at FROM chat_confirmations "
                    "WHERE token = :t", {"t": token})
    if cur is None:
        raise ConfirmError("not_found")
    if cur["cancelled_at"] is not None:
        raise ConfirmError("cancelled")
    if cur["used_at"] is not None:
        raise ConfirmError("used", "token already redeemed")
    if cur["network"] != network:
        raise ConfirmError("network_mismatch",
                           f"token issued on {cur['network']}, active network is {network}")
    raise ConfirmError("expired")


# ---- executors (lazy imports; real modules are built by other areas) ----
def _exec_run_analysis(params: dict, network: str, actor: str) -> dict:
    from desk.agents.pipeline import start_run

    run_id = start_run(params["symbol"], as_of=None, trigger="chat")
    return {"run_id": str(run_id), "href": f"/runs/{run_id}"}


def _exec_reduce_position(params: dict, network: str, actor: str) -> dict:
    from desk.execution.oms import reduce_position

    # Same gate as every other order: reduce_position routes through desk.risk.gate.
    res = reduce_position(network, params["symbol"], float(params["fraction"]), actor, origin="chat")
    res = dict(res or {})
    gate = res.get("gate")
    if hasattr(gate, "model_dump"):
        res["gate"] = gate.model_dump(mode="json")
    if res.get("order_id"):
        res["order_id"] = str(res["order_id"])
        res["href"] = f"/history?tab=orders&id={res['order_id']}"
    return res


def _exec_kill_switch(params: dict, network: str, actor: str) -> dict:
    from desk.risk import kill

    out = kill.engage(network, actor, flatten=bool(params.get("flatten")),
                      reason=params.get("reason") or "chat confirm card")
    return {"engaged": True, "flatten": bool(params.get("flatten")),
            "detail": out if isinstance(out, (dict, str, int, float, bool, type(None))) else str(out)}


EXECUTORS = {
    "run_analysis": _exec_run_analysis,
    "reduce_position": _exec_reduce_position,
    "kill_switch": _exec_kill_switch,
}


def redeem(token: str, actor: str = ACTOR) -> dict[str, Any]:
    """Validate (unused, unexpired, active network) and execute the real action exactly once."""
    network = _active_network()
    row = _claim(token, network, actor)
    action, params = row["action"], row["params"] or {}
    if isinstance(params, str):
        params = json.loads(params)
    try:
        result = EXECUTORS[action](params, network, actor)
        ok = True
    except Exception as e:  # token stays used: a failed write is not silently retryable
        log.error("chat.confirm_failed", action=action, error=str(e))
        result, ok = {"error": str(e)}, False
    execute("UPDATE chat_confirmations SET result = CAST(:r AS JSONB) WHERE token = :t",
            {"r": json.dumps(result, default=str), "t": token})
    audit(network, actor, f"chat.confirm.{action}", {"params": params, "ok": ok, "result": result})
    log.info("chat.confirm_executed", action=action, ok=ok)
    return {"ok": ok, "action": action, "result": result}


def cancel(token: str, actor: str = ACTOR) -> dict[str, Any]:
    network = _active_network()
    n = execute("UPDATE chat_confirmations SET cancelled_at = now(), used_by = :u "
                "WHERE token = :t AND used_at IS NULL AND cancelled_at IS NULL",
                {"t": token, "u": actor})
    if n:
        audit(network, actor, "chat.confirm_cancelled", {})
    return {"ok": bool(n)}
