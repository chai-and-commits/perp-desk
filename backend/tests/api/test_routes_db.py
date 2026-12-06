import sys
import types
import uuid

import pytest

from tests.api.conftest import USER

pytestmark = pytest.mark.db


def _seed_run(net="paper", status="completed"):
    from desk.db import execute

    run_id = uuid.uuid4()
    execute("INSERT INTO runs (id, network, symbol, as_of, model_profile, status, outcome, tokens_in, tokens_out, "
            "cost_usd, chop_score, finished_at) VALUES (:id, :n, 'BTC', now(), 'free', :st, 'intent', 1200, 300, "
            "0.0125, CAST(:chop AS JSONB), now())",
            {"id": run_id, "n": net, "st": status, "chop": '{"score": 0.4}'})
    for agent, stage in [("market_analyst", "analysts"), ("bull", "debate")]:
        execute("INSERT INTO agent_steps (run_id, stage, agent, status, output, tokens_in, cost_usd) "
                "VALUES (:r, :s, :a, 'done', CAST(:o AS JSONB), 100, 0.001)",
                {"r": run_id, "s": stage, "a": agent, "o": '{"summary": "x"}'})
    return run_id


def _seed_intent(run_id, net="paper", status="pending_approval"):
    from desk.db import execute

    intent_id = uuid.uuid4()
    execute("INSERT INTO intents (id, run_id, network, symbol, side, notional_usd, order_type, limit_px, leverage, "
            "stop_loss, tif, thesis, invalidation, status, evidence) VALUES (:id, :r, :n, 'BTC', 'buy', 500, "
            "'limit', 60000, 2, 58000, 'Gtc', 't', 'i', :st, CAST(:ev AS JSONB))",
            {"id": intent_id, "r": run_id, "n": net, "st": status,
             "ev": '[{"label": "mark", "value": 60000, "source": {"table": "market_snapshots", "id": "1"}}]'})
    execute("INSERT INTO gate_decisions (network, intent_id, passed, checks, reason) VALUES (:n, :i, true, "
            "CAST(:c AS JSONB), 'all checks passed')",
            {"n": net, "i": intent_id,
             "c": '[{"name": "max_order_notional", "passed": true, "detail": "ok", "limit": 1000, "value": 500}]'})
    return intent_id


def test_health_is_public(db, client):
    body = client.get("/api/health").json()
    assert body["db"] is True and set(body) == {"ok", "db", "llm_provider_ok"}


def test_status_shape(db, authed, net):
    body = authed.get("/api/status").json()
    assert set(body) >= {"network", "model_profile", "kill_engaged", "trading_unlocked", "mode",
                         "mainnet_locked", "feeds", "open_gaps", "symbols"}
    assert body["network"] == "paper"
    assert body["mode"] in ("approval", "auto")
    assert body["symbols"] == ["BTC", "ETH", "SOL"]
    assert isinstance(body["feeds"], list) and isinstance(body["open_gaps"], int)


def test_runs_list_and_detail(db, authed, net):
    run_id = _seed_run()
    intent_id = _seed_intent(run_id)
    other = _seed_run(net="testnet")
    runs = authed.get("/api/runs?limit=500").json()
    ids = {r["id"] for r in runs}
    assert str(run_id) in ids and str(other) not in ids  # network filter
    row = next(r for r in runs if r["id"] == str(run_id))
    assert set(row) == {"id", "symbol", "network", "status", "outcome", "model_profile", "cost_usd", "tokens_in",
                        "tokens_out", "started_at", "finished_at", "as_of"}
    assert row["cost_usd"] == 0.0125 and isinstance(row["cost_usd"], float)

    d = authed.get(f"/api/runs/{run_id}").json()
    assert d["run"]["id"] == str(run_id)
    assert [s["agent"] for s in d["steps"]] == ["market_analyst", "bull"]
    assert d["intent"]["id"] == str(intent_id)
    assert d["gate"]["passed"] is True
    assert d["chop_score"] == {"score": 0.4}
    assert authed.get(f"/api/runs/{other}").status_code == 404
    assert authed.get(f"/api/runs/{uuid.uuid4()}").status_code == 404


def test_approvals_list(db, authed, net):
    intent_id = _seed_intent(_seed_run())
    items = authed.get("/api/approvals").json()
    item = next(i for i in items if i["intent"]["id"] == str(intent_id))
    assert item["gate"]["passed"] is True and item["gate"]["checks"][0]["name"] == "max_order_notional"
    assert item["evidence"][0]["label"] == "mark"


def test_approve_calls_oms(db, authed, net, monkeypatch):
    intent_id = _seed_intent(_seed_run())
    calls = []

    def approve_intent(iid, actor, notional_override=None):
        calls.append((iid, actor, notional_override))
        return {"order_id": uuid.UUID(int=7), "gate": {"passed": True, "checks": []}}

    fake = types.ModuleType("desk.execution.oms")
    fake.approve_intent = approve_intent
    monkeypatch.setitem(sys.modules, "desk.execution.oms", fake)
    r = authed.post(f"/api/approvals/{intent_id}/approve", json={"notional_usd": 250})
    assert r.status_code == 200, r.text
    assert r.json()["order_id"] == str(uuid.UUID(int=7)) and r.json()["network"] == "paper"
    assert calls == [(intent_id, f"operator:{USER}", 250.0)]

    from desk.db import fetch_one

    row = fetch_one("SELECT actor, payload FROM audit_log WHERE action = 'api.approve' ORDER BY id DESC LIMIT 1")
    assert row["actor"] == f"operator:{USER}" and row["payload"]["intent_id"] == str(intent_id)


def test_approve_maps_domain_errors(db, authed, net, monkeypatch):
    intent_id = _seed_intent(_seed_run())
    fake = types.ModuleType("desk.execution.oms")

    def approve_intent(*a, **k):
        raise ValueError("gate rejected: max_order_notional")

    fake.approve_intent = approve_intent
    monkeypatch.setitem(sys.modules, "desk.execution.oms", fake)
    r = authed.post(f"/api/approvals/{intent_id}/approve", json={})
    assert r.status_code == 400 and "max_order_notional" in r.json()["detail"]


def test_reduce_calls_oms(db, authed, net, monkeypatch):
    seen = {}
    fake = types.ModuleType("desk.execution.oms")

    def reduce_position(network, symbol, fraction, actor, origin="operator"):
        seen.update(network=network, symbol=symbol, fraction=fraction, actor=actor, origin=origin)
        return {"order_id": None, "gate": {"passed": False, "checks": []}}

    fake.reduce_position = reduce_position
    monkeypatch.setitem(sys.modules, "desk.execution.oms", fake)
    r = authed.post("/api/positions/eth/reduce", json={"fraction": 0.5})
    assert r.status_code == 200
    assert seen == {"network": "paper", "symbol": "ETH", "fraction": 0.5, "actor": f"operator:{USER}",
                    "origin": "operator"}


def test_kill_calls_risk(db, authed, net, monkeypatch):
    fake = types.ModuleType("desk.risk.kill")
    fake.engage = lambda network, actor, flatten=False, reason="": {"cancelled": 2, "flatten": flatten}
    monkeypatch.setitem(sys.modules, "desk.risk.kill", fake)
    body = authed.post("/api/kill", json={"flatten": True}).json()
    assert body["cancelled"] == 2 and body["flatten"] is True and body["network"] == "paper"


def test_desk_falls_back_to_snapshot(db, authed, monkeypatch):
    from desk import settings
    from desk.db import execute

    net = f"t{uuid.uuid4().hex[:8]}"
    monkeypatch.setattr(settings, "active_network", lambda: net)  # get_venue(<unknown>) fails -> fallback
    execute("INSERT INTO account_snapshots (network, equity_usd, margin_used, positions) VALUES (:n, 10000, 120, "
            "CAST(:p AS JSONB))", {"n": net, "p": '[{"symbol": "BTC", "size": -0.01, "entry_px": 60000, '
                                             '"mark_px": 61000, "liq_px": 90000, "upnl": -10, "leverage": 2}]'})
    body = authed.get("/api/desk").json()
    assert body["stale"] is True and body["equity_usd"] == 10000.0
    p = body["positions"][0]
    assert p["side"] == "short" and p["notional_usd"] == pytest.approx(610.0) and p["liquidation_px"] == 90000.0


def test_orders_fills_audit_filtered(db, authed, net):
    for path in ["/api/orders?include=events", "/api/fills", "/api/audit", "/api/metrics/costs", "/api/limits",
                 "/api/data/health"]:
        r = authed.get(path)
        assert r.status_code == 200, (path, r.text)
    costs = authed.get("/api/metrics/costs").json()
    assert set(costs) == {"network", "runs", "totals"}
    assert authed.get(f"/api/orders/{uuid.uuid4()}").status_code == 404
