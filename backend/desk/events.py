"""Pub/sub for DeskEvents, local and across processes. API SSE endpoints subscribe; pipeline/OMS/worker publish.

Local: publish() hands the event to every subscriber queue in this process. Thread-safe: publish() may be
called from worker threads; subscribers are asyncio queues.

Cross-process: publish() also queues the event for a background sender thread, which sends it with
`pg_notify('desk_events', ...)`. The API process runs `listen()` (started in its lifespan), which re-publishes
notifications locally. Each process stamps its notifications with a random ORIGIN id and the listener drops
its own, so an event published in the API process is delivered once, not twice. Payloads over the NOTIFY
limit are parked in `event_overflow` and the notification carries only the row id.

Delivery is best effort, like the local bus: events published while the listener is reconnecting are lost.
Set DESK_EVENTS_PG=0 to keep the bus in-process only.
"""
from __future__ import annotations

import asyncio
import atexit
import json
import os
import queue
import threading
import time
import uuid
from typing import AsyncIterator

from desk.log import get_logger
from desk.types import DeskEvent

log = get_logger("desk.events")

CHANNEL = "desk_events"
ORIGIN = uuid.uuid4().hex
MAX_PAYLOAD = 7900  # Postgres rejects NOTIFY payloads of 8000 bytes or more; keep a margin
OVERFLOW_TTL_S = 3600
_BATCH = 200

_subs: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = set()
_lock = threading.Lock()

_outbox: queue.Queue[DeskEvent] = queue.Queue(maxsize=10_000)
_sender: threading.Thread | None = None
_sender_lock = threading.Lock()


def _remote_enabled() -> bool:
    return os.environ.get("DESK_EVENTS_PG", "1") != "0"


def _deliver(event: DeskEvent) -> None:
    with _lock:
        subs = list(_subs)
    for loop, q in subs:
        try:
            loop.call_soon_threadsafe(_put, q, event)
        except RuntimeError:
            pass  # loop closed


def _put(q: asyncio.Queue, event: DeskEvent) -> None:
    try:
        q.put_nowait(event)
    except asyncio.QueueFull:
        pass  # slow subscriber: drop rather than block the publisher


def publish(event: DeskEvent) -> None:
    """Deliver to local subscribers now and send to other processes via Postgres in the background."""
    _deliver(event)
    if not _remote_enabled():
        return
    _ensure_sender()
    try:
        _outbox.put_nowait(event)
    except queue.Full:
        log.warning("events.outbox_full", type=event.type)


async def subscribe() -> AsyncIterator[DeskEvent]:
    loop = asyncio.get_running_loop()
    q: asyncio.Queue = asyncio.Queue(maxsize=1000)
    entry = (loop, q)
    with _lock:
        _subs.add(entry)
    try:
        while True:
            yield await q.get()
    finally:
        with _lock:
            _subs.discard(entry)


# ---------------- sender (any process) ----------------
def _ensure_sender() -> None:
    global _sender
    if _sender is not None and _sender.is_alive():
        return
    with _sender_lock:
        if _sender is None or not _sender.is_alive():
            _sender = threading.Thread(target=_send_loop, name="desk-events-notify", daemon=True)
            _sender.start()


def _send_loop() -> None:
    while True:
        batch = [_outbox.get()]
        while len(batch) < _BATCH:
            try:
                batch.append(_outbox.get_nowait())
            except queue.Empty:
                break
        try:
            _send(batch)
        except Exception as e:  # DB down etc.: drop the batch, keep the thread alive
            log.warning("events.notify_failed", count=len(batch), error=str(e))
        finally:
            for _ in batch:
                _outbox.task_done()


def _send(batch: list[DeskEvent]) -> None:
    from sqlalchemy import text

    from desk.db import tx

    overflowed = False
    with tx() as c:
        for ev in batch:
            body = ev.model_dump_json()
            payload = json.dumps({"o": ORIGIN, "e": body})
            if len(payload.encode()) > MAX_PAYLOAD:
                row_id = c.execute(text("INSERT INTO event_overflow (payload) VALUES (:p) RETURNING id"),
                                   {"p": body}).scalar_one()
                payload = json.dumps({"o": ORIGIN, "id": row_id})
                overflowed = True
            c.execute(text("SELECT pg_notify(:ch, :p)"), {"ch": CHANNEL, "p": payload})
        if overflowed:
            c.execute(text("DELETE FROM event_overflow WHERE created_at < now() - make_interval(secs => :s)"),
                      {"s": OVERFLOW_TTL_S})


def flush(timeout: float = 5.0) -> bool:
    """Wait until every queued event has been sent (or dropped). True if the outbox drained in time."""
    deadline = time.monotonic() + timeout
    while _outbox.unfinished_tasks:
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.01)
    return True


atexit.register(flush, 2.0)  # short-lived processes (CLI, scripts) still get their last events out


# ---------------- listener (API process) ----------------
def _dsn() -> str:
    from sqlalchemy.engine import make_url

    from desk.settings import env

    return make_url(env().database_url).set(drivername="postgresql").render_as_string(hide_password=False)


def _load_overflow(row_id: int) -> str | None:
    from desk.db import fetch_one

    row = fetch_one("SELECT payload FROM event_overflow WHERE id = :i", {"i": row_id})
    return row["payload"] if row else None


async def _handle(payload: str) -> None:
    msg = json.loads(payload)
    if msg.get("o") == ORIGIN:
        return  # published in this process: already delivered locally
    body = msg.get("e")
    if body is None and "id" in msg:
        body = await asyncio.to_thread(_load_overflow, int(msg["id"]))
        if body is None:
            log.warning("events.overflow_missing", id=msg["id"])
            return
    _deliver(DeskEvent.model_validate_json(body))


async def listen(ready: asyncio.Event | None = None, retry_s: float = 2.0) -> None:
    """LISTEN on the events channel and re-publish locally until cancelled. Reconnects on errors.
    `ready` is set once LISTEN is active (each reconnect sets it again)."""
    import psycopg

    while True:
        try:
            async with await psycopg.AsyncConnection.connect(_dsn(), autocommit=True) as conn:
                await conn.execute(f"LISTEN {CHANNEL}")
                log.info("events.listening", channel=CHANNEL)
                if ready is not None:
                    ready.set()
                async for n in conn.notifies():
                    try:
                        await _handle(n.payload)
                    except Exception as e:  # one bad payload must not kill the listener
                        log.warning("events.bad_notification", error=str(e))
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("events.listen_failed", error=str(e), retry_s=retry_s)
        if ready is not None:
            ready.clear()
        await asyncio.sleep(retry_s)
