"""Runs (list/detail/start), per-run SSE stream with history replay, and the global SSE stream."""
from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sse_starlette.sse import EventSourceResponse
from starlette.concurrency import run_in_threadpool

from desk.api.auth import require_user
from desk.api.deps import actor_for, audit_api, call, jsonable, need_attr, network
from desk.api.routes_status import check_symbol
from desk.db import fetch_all, fetch_one

router = APIRouter(prefix="/api", tags=["runs"])

PING_S = 15
RUN_TERMINAL = {"run.completed", "run.failed", "run.no_trade"}
RUN_COLUMNS = ("id, symbol, network, status, outcome, model_profile, cost_usd, tokens_in, tokens_out, "
               "started_at, finished_at, as_of")


class StartRun(BaseModel):
    symbol: str
    as_of: datetime | None = None


@router.post("/runs")
def start_run(body: StartRun, user: str = Depends(require_user)) -> dict:
    sym = check_symbol(body.symbol)
    fn = need_attr("desk.agents.pipeline", "start_run")
    as_of = body.as_of
    run_id = call(fn, sym, as_of=as_of, trigger="manual")
    audit_api("run_started", user, {"symbol": sym, "as_of": as_of, "actor": actor_for(user)},
              run_id=run_id if isinstance(run_id, UUID) else None)
    return {"run_id": str(run_id), "network": network()}


@router.get("/runs")
def list_runs(limit: int = Query(default=50, ge=1, le=500), symbol: str | None = None) -> list[dict]:
    sql = f"SELECT {RUN_COLUMNS} FROM runs WHERE network = :n"
    params: dict = {"n": network(), "lim": limit}
    if symbol:
        sql += " AND symbol = :s"
        params["s"] = symbol.upper()
    return jsonable(fetch_all(sql + " ORDER BY started_at DESC LIMIT :lim", params))


def _run_or_404(run_id: UUID) -> dict:
    run = fetch_one("SELECT * FROM runs WHERE id = :id AND network = :n", {"id": run_id, "n": network()})
    if not run:
        raise HTTPException(status_code=404, detail="run not found")
    return run


def _steps(run_id: UUID) -> list[dict]:
    return fetch_all("SELECT * FROM agent_steps WHERE run_id = :id ORDER BY id", {"id": run_id})


@router.get("/runs/{run_id}")
def get_run(run_id: UUID) -> dict:
    run = _run_or_404(run_id)
    intent = fetch_one("SELECT * FROM intents WHERE run_id = :id ORDER BY created_at DESC LIMIT 1",
                       {"id": run_id})
    gate = None
    if intent:
        gate = fetch_one("SELECT * FROM gate_decisions WHERE intent_id = :i ORDER BY id DESC LIMIT 1",
                         {"i": intent["id"]})
    return jsonable({"run": run, "steps": _steps(run_id), "intent": intent, "gate": gate,
                     "chop_score": run.get("chop_score"), "network": run["network"]})


# ---------------- SSE ----------------
async def _cancel(task: asyncio.Future) -> None:
    task.cancel()
    try:
        await task
    except BaseException:  # CancelledError / StopAsyncIteration: we are shutting the stream down
        pass


async def desk_events(run_id: UUID | None = None) -> AsyncIterator[dict]:
    """Live DeskEvents as JSON dicts, optionally filtered to one run. Subscription is registered
    before the first item is requested, so callers can replay history without missing events."""
    from desk.events import subscribe

    agen = subscribe()
    pending = asyncio.ensure_future(agen.__anext__())
    await asyncio.sleep(0)  # let the subscriber register its queue
    try:
        while True:
            ev = await pending
            pending = asyncio.ensure_future(agen.__anext__())
            if run_id is not None and ev.run_id != run_id:
                continue
            yield jsonable(ev)
    finally:
        await _cancel(pending)
        await agen.aclose()


async def _opened(gen: AsyncIterator[dict]) -> AsyncIterator[dict]:
    """Send a comment first: proxies (the Next.js rewrite) hold response headers until the first body bytes,
    and EventSource only reports 'open' once headers arrive."""
    yield {"comment": "open"}
    async for m in gen:
        yield m


def _msg(ev: dict) -> dict:
    """Unnamed SSE message: browsers' EventSource.onmessage only sees events without an `event:` name, so the
    type travels inside the JSON payload."""
    return {"data": json.dumps(ev)}


async def global_stream() -> AsyncIterator[dict]:
    async for ev in desk_events():
        yield _msg(ev)


def _step_event(step: dict, net: str) -> dict:
    etype = "agent.done" if step.get("status") in ("done", "repaired") else (
        "agent.started" if step.get("status") == "running" else "agent.failed")
    return {"type": etype, "network": net, "run_id": str(step["run_id"]), "order_id": None,
            "data": {**jsonable(step), "replay": True}, "ts": jsonable(step.get("finished_at") or step.get("started_at"))}


def _terminal_for(run: dict) -> str | None:
    return {"completed": "run.completed", "no_trade": "run.no_trade", "failed": "run.failed",
            "budget_exceeded": "run.failed"}.get(run.get("status") or "")


async def run_stream(run_id: UUID) -> AsyncIterator[dict]:
    """Replay stored agent_steps, then live events for the run; stop after a terminal run event."""
    live = desk_events(run_id)
    first = asyncio.ensure_future(live.__anext__())  # subscribe before reading history
    await asyncio.sleep(0)
    try:
        run = await run_in_threadpool(fetch_one, "SELECT * FROM runs WHERE id = :id", {"id": run_id})
        steps = await run_in_threadpool(_steps, run_id)
        net = run["network"] if run else network()
        for s in steps:
            ev = _step_event(s, net)
            yield _msg(ev)
        term = _terminal_for(run) if run else None
        if term:  # already finished: history is the whole story
            ev = {"type": term, "network": net, "run_id": str(run_id), "order_id": None,
                  "data": {"status": run["status"], "outcome": run.get("outcome"), "replay": True,
                           "error": run.get("error")}, "ts": jsonable(run.get("finished_at"))}
            yield _msg(ev)
            return
        while True:
            ev = await first
            first = asyncio.ensure_future(live.__anext__())
            yield _msg(ev)
            if ev.get("type") in RUN_TERMINAL:
                return
    finally:
        await _cancel(first)
        await live.aclose()


@router.get("/runs/{run_id}/stream")
async def stream_run(run_id: UUID):
    await run_in_threadpool(_run_or_404, run_id)  # unknown / other-network run: 404, not an endless stream
    return EventSourceResponse(_opened(run_stream(run_id)), ping=PING_S)


@router.get("/stream")
async def stream_all():
    return EventSourceResponse(_opened(global_stream()), ping=PING_S)
