import asyncio
import json
import uuid

import pytest

from desk.events import publish
from desk.types import DeskEvent


async def test_global_stream_yields_published_event():
    from desk.api.routes_runs import global_stream

    gen = global_stream()
    nxt = asyncio.ensure_future(gen.__anext__())
    await asyncio.sleep(0.01)  # subscriber registered
    publish(DeskEvent(type="kill_switch", network="paper", data={"engaged": True}))
    msg = await asyncio.wait_for(nxt, 2)
    assert json.loads(msg["data"])["type"] == "kill_switch"
    payload = json.loads(msg["data"])
    assert payload["network"] == "paper" and payload["data"] == {"engaged": True} and "ts" in payload
    await gen.aclose()


async def test_desk_events_filters_by_run():
    from desk.api.routes_runs import desk_events

    rid = uuid.uuid4()
    gen = desk_events(rid)
    nxt = asyncio.ensure_future(gen.__anext__())
    await asyncio.sleep(0.01)
    publish(DeskEvent(type="agent.token", network="paper", run_id=uuid.uuid4(), data={"text": "other"}))
    publish(DeskEvent(type="agent.token", network="paper", run_id=rid, data={"text": "mine"}))
    ev = await asyncio.wait_for(nxt, 2)
    assert ev["run_id"] == str(rid) and ev["data"]["text"] == "mine"
    await gen.aclose()


@pytest.mark.db
async def test_run_stream_replays_history_then_live_until_terminal(db, monkeypatch):
    from desk import settings
    from desk.api.routes_runs import run_stream
    from tests.api.test_routes_db import _seed_run

    monkeypatch.setattr(settings, "active_network", lambda: "paper")
    rid = _seed_run(status="running")
    gen = run_stream(rid)
    got = [await asyncio.wait_for(gen.__anext__(), 5) for _ in range(2)]
    assert [json.loads(m["data"])["data"]["agent"] for m in got] == ["market_analyst", "bull"]
    assert all(json.loads(m["data"])["data"]["replay"] for m in got)

    publish(DeskEvent(type="agent.done", network="paper", run_id=rid, data={"agent": "trader"}))
    publish(DeskEvent(type="run.completed", network="paper", run_id=rid, data={}))
    live = [m async for m in gen]
    assert [json.loads(m["data"])["type"] for m in live] == ["agent.done", "run.completed"]


@pytest.mark.db
async def test_run_stream_for_finished_run_ends_after_history(db):
    from desk.api.routes_runs import run_stream
    from tests.api.test_routes_db import _seed_run

    rid = _seed_run(status="completed")
    msgs = [m async for m in run_stream(rid)]
    assert [json.loads(m["data"])["type"] for m in msgs] == ["agent.done", "agent.done", "run.completed"]


@pytest.mark.db
def test_run_stream_endpoint_over_http(db, authed, net):
    from tests.api.test_routes_db import _seed_run

    rid = _seed_run(status="no_trade")
    with authed.stream("GET", f"/api/runs/{rid}/stream") as r:
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
        text = "".join(r.iter_text())
    assert text.count('"type": "agent.done"') == 2 and '"type": "run.no_trade"' in text
