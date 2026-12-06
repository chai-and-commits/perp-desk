"""Persistence + events for pipeline runs (runs, agent_steps, intents) (C2)."""
from __future__ import annotations

import json
import threading
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import text

from desk.db import execute, fetch_one, tx
from desk.log import get_logger

log = get_logger(__name__)
_usage_lock = threading.Lock()


def _j(v: Any) -> str:
    return json.dumps(v, default=str)


_listeners: list = []   # sync callbacks (CLI printer, tests): fn(type, run_id, data)


def add_listener(fn) -> None:
    _listeners.append(fn)


def remove_listener(fn) -> None:
    if fn in _listeners:
        _listeners.remove(fn)


def publish(type_: str, network: str, run_id: UUID | None, data: dict | None = None) -> None:
    for fn in list(_listeners):
        try:
            fn(type_, run_id, data or {})
        except Exception:
            pass
    try:
        from desk.events import publish as _pub
        from desk.types import DeskEvent

        _pub(DeskEvent(type=type_, network=network, run_id=run_id, data=data or {}))
    except Exception as e:  # events must never break a run
        log.warning("event.publish_failed", type=type_, error=str(e))


def create_run(symbol: str, as_of: datetime, network: str, model_profile: str, trigger: str,
               budget_usd: float | None, budget_tokens: int | None, run_id: UUID | None = None) -> UUID:
    run_id = run_id or uuid4()
    execute(
        "INSERT INTO runs (id, network, symbol, as_of, model_profile, status, trigger, budget_usd, budget_tokens) "
        "VALUES (:id, :n, :s, :a, :p, 'running', :t, :bu, :bt)",
        {"id": run_id, "n": network, "s": symbol, "a": as_of, "p": model_profile, "t": trigger,
         "bu": budget_usd, "bt": budget_tokens},
    )
    try:
        from desk.audit import audit

        audit(network, "agent:pipeline", "run.created",
              {"symbol": symbol, "as_of": as_of, "trigger": trigger, "profile": model_profile}, run_id=run_id)
    except Exception as e:
        log.warning("audit_failed", error=str(e))
    return run_id


def get_run(run_id: UUID) -> dict | None:
    return fetch_one("SELECT * FROM runs WHERE id = :id", {"id": run_id})


def set_chop(run_id: UUID, chop: dict) -> None:
    execute("UPDATE runs SET chop_score = CAST(:c AS JSONB) WHERE id = :id", {"id": run_id, "c": _j(chop)})


def add_usage(run_id: UUID, tokens_in: int, tokens_out: int, cost_usd: float) -> None:
    with _usage_lock:
        execute(
            "UPDATE runs SET tokens_in = tokens_in + :ti, tokens_out = tokens_out + :to, "
            "cost_usd = cost_usd + :c WHERE id = :id",
            {"id": run_id, "ti": tokens_in, "to": tokens_out, "c": cost_usd},
        )


def finish_run(run_id: UUID, status: str, outcome: str | None = None, error: str | None = None) -> None:
    execute(
        "UPDATE runs SET status = :st, outcome = :o, error = :e, finished_at = now() WHERE id = :id",
        {"id": run_id, "st": status, "o": outcome, "e": error},
    )


def start_step(run_id: UUID, stage: str, agent: str, round_: int = 0, model: str | None = None,
               provider: str | None = None) -> int:
    # fetch_one uses a non-committing connection; INSERT ... RETURNING must run inside tx().
    with tx() as c:
        row = c.execute(text(
            "INSERT INTO agent_steps (run_id, stage, agent, round, status, model, provider) "
            "VALUES (:r, :st, :a, :rd, 'running', :m, :p) RETURNING id"),
            {"r": run_id, "st": stage, "a": agent, "rd": round_, "m": model, "p": provider}).first()
    return int(row[0])


def finish_step(step_id: int, status: str, output: Any = None, result=None, error: str | None = None,
                attempts: int | None = None) -> None:
    execute(
        "UPDATE agent_steps SET status = :st, output = CAST(:o AS JSONB), raw_text = :rt, "
        "tokens_in = :ti, tokens_out = :to, cost_usd = :c, latency_ms = :l, attempts = :at, "
        "model = COALESCE(:m, model), provider = COALESCE(:p, provider), error = :e, finished_at = now() "
        "WHERE id = :id",
        {"id": step_id, "st": status, "o": _j(output) if output is not None else None,
         "rt": (getattr(result, "text", None) or None),
         "ti": getattr(result, "tokens_in", 0) or 0, "to": getattr(result, "tokens_out", 0) or 0,
         "c": getattr(result, "cost_usd", 0.0) or 0.0, "l": getattr(result, "latency_ms", None),
         "at": attempts or getattr(result, "attempts", 1) or 1,
         "m": getattr(result, "model", None) or None, "p": getattr(result, "provider", None) or None,
         "e": error},
    )


def insert_intent(run_id: UUID, network: str, intent, evidence: list[dict], pm_decision: str | None,
                  pm_notional: float | None, pm_reason: str | None, status: str) -> UUID:
    iid = uuid4()
    execute(
        "INSERT INTO intents (id, run_id, network, origin, symbol, side, notional_usd, order_type, limit_px, "
        "leverage, stop_loss, take_profit, reduce_only, tif, thesis, invalidation, evidence, pm_decision, "
        "pm_notional, pm_reason, status) VALUES (:id, :r, :n, 'pipeline', :s, :side, :no, :ot, :lp, :lev, "
        ":sl, :tp, :ro, :tif, :th, :inv, CAST(:ev AS JSONB), :pd, :pn, :pr, :st)",
        {"id": iid, "r": run_id, "n": network, "s": intent.symbol, "side": intent.side.value,
         "no": intent.notional_usd, "ot": intent.order_type.value, "lp": intent.limit_price,
         "lev": intent.leverage, "sl": intent.stop_loss, "tp": intent.take_profit, "ro": intent.reduce_only,
         "tif": intent.time_in_force.value, "th": intent.thesis, "inv": intent.invalidation,
         "ev": _j(evidence), "pd": pm_decision, "pn": pm_notional, "pr": pm_reason, "st": status},
    )
    try:
        from desk.audit import audit

        audit(network, "agent:trader", "intent.created",
              {"intent_id": str(iid), "symbol": intent.symbol, "side": intent.side.value,
               "notional_usd": intent.notional_usd, "pm_decision": pm_decision, "pm_notional": pm_notional},
              run_id=run_id)
    except Exception as e:
        log.warning("audit_failed", error=str(e))
    return iid
