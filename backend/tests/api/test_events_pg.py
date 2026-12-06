"""Cross-process event delivery: worker publishes -> pg_notify -> API listener -> SSE subscribers."""
import asyncio
import json
import os
import subprocess
import sys
import textwrap
import uuid
from pathlib import Path

import pytest

from desk import events
from desk.types import DeskEvent

BACKEND = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.db


def _publish_in_subprocess(code: str) -> None:
    """Run `code` in a fresh interpreter (own ORIGIN, own DB connection), as the worker would."""
    script = textwrap.dedent("""
        from desk.events import publish, flush
        from desk.types import DeskEvent
    """) + textwrap.dedent(code) + "\nassert flush(10)\n"
    r = subprocess.run([sys.executable, "-c", script], cwd=BACKEND, env={**os.environ},
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr


@pytest.fixture
async def listener(db):
    ready = asyncio.Event()
    task = asyncio.create_task(events.listen(ready, retry_s=0.2))
    await asyncio.wait_for(ready.wait(), 10)
    yield
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def _next(gen, timeout=10):
    return await asyncio.wait_for(gen.__anext__(), timeout)


async def test_event_from_another_process_reaches_sse_subscriber(listener):
    from desk.api.routes_runs import global_stream

    oid = uuid.uuid4()
    gen = global_stream()
    first = asyncio.ensure_future(gen.__anext__())
    await asyncio.sleep(0.01)  # subscriber registered
    await asyncio.to_thread(_publish_in_subprocess, f"""
        publish(DeskEvent(type="fill", network="paper", order_id="{oid}", data={{"px": "101.5", "sz": "0.2"}}))
        publish(DeskEvent(type="order.update", network="paper", order_id="{oid}", data={{"state": "filled"}}))
    """)
    msgs = [await asyncio.wait_for(first, 10), await _next(gen)]
    got = [json.loads(m["data"]) for m in msgs]
    assert [g["type"] for g in got] == ["fill", "order.update"]
    assert all(g["order_id"] == str(oid) and g["network"] == "paper" for g in got)
    assert got[0]["data"] == {"px": "101.5", "sz": "0.2"} and got[1]["data"] == {"state": "filled"}
    await gen.aclose()


async def test_oversized_event_travels_via_overflow_row(listener):
    from desk.api.routes_runs import global_stream

    gen = global_stream()
    first = asyncio.ensure_future(gen.__anext__())
    await asyncio.sleep(0.01)
    await asyncio.to_thread(_publish_in_subprocess, """
        publish(DeskEvent(type="alert", network="paper", data={"blob": "x" * 20000}))
    """)
    got = json.loads((await asyncio.wait_for(first, 10))["data"])
    assert got["type"] == "alert" and got["data"]["blob"] == "x" * 20000
    await gen.aclose()


async def test_same_process_publish_is_delivered_once(listener):
    agen = events.subscribe()
    first = asyncio.ensure_future(agen.__anext__())
    await asyncio.sleep(0.01)
    events.publish(DeskEvent(type="kill_switch", network="paper", data={"engaged": True}))
    ev = await asyncio.wait_for(first, 5)
    assert ev.type == "kill_switch"
    assert await asyncio.to_thread(events.flush, 10)  # the NOTIFY went out and came back to our listener
    second = asyncio.ensure_future(agen.__anext__())
    done, _ = await asyncio.wait({second}, timeout=1.0)
    assert not done, "event was delivered twice (local + own NOTIFY)"
    second.cancel()
    await asyncio.gather(second, return_exceptions=True)
    await agen.aclose()


def test_api_lifespan_runs_and_stops_listener(monkeypatch):
    from fastapi.testclient import TestClient

    from desk.api.main import app

    state = {}

    async def fake_listen():
        state["started"] = True
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            state["cancelled"] = True
            raise

    monkeypatch.setattr(events, "listen", fake_listen)
    with TestClient(app):
        pass
    assert state == {"started": True, "cancelled": True}
