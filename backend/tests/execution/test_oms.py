"""OMS (C3/C4): gate -> approval -> venue, resting stops, idempotent retry. Fake venue + fake gate."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from desk.execution.venue import AssetRules, VenueAccount, VenueOrderAck, VenuePosition
from desk.types import GateCheck, GateResult

pytestmark = pytest.mark.db


class VenueTimeout(Exception):  # matched by class name, like the HL venue's exception
    pass


class FakeVenue:
    def __init__(self, network="paper", mark=50000.0):
        self.network = network
        self.mark = mark
        self.orders: dict[str, dict] = {}       # cloid -> order actually resting/filled on the "exchange"
        self.place_calls: list = []
        self.timeouts: list[bool] = []          # per call: raise timeout; True = order DID land first
        self.reject_types: set[str] = set()
        self.ack_time: datetime | None = None
        self.positions: list[VenuePosition] = []
        self.cancelled: list[str] = []
        self.cancel_all_calls = 0

    def asset_rules(self, symbol):
        return AssetRules(symbol=symbol, sz_decimals=5 if symbol == "BTC" else 2, max_leverage=50)

    def mark_price(self, symbol):
        return self.mark, datetime.now(UTC)

    def _book(self, req):
        filled = req.size if req.order_type == "market" else 0.0
        status = "filled" if filled else "acknowledged"
        self.orders[req.client_order_id] = {"status": status, "oid": f"v{len(self.orders) + 1}",
                                            "filled": filled, "req": req}
        return VenueOrderAck(client_order_id=req.client_order_id, status=status,
                             venue_order_id=self.orders[req.client_order_id]["oid"], filled_size=filled,
                             avg_px=self.mark if filled else None, acked_at=self.ack_time)

    def place_order(self, req):
        self.place_calls.append(req)
        if self.timeouts:
            landed = self.timeouts.pop(0)
            if landed and req.client_order_id not in self.orders:
                self._book(req)
            raise VenueTimeout("timed out")
        if req.order_type in self.reject_types:
            return VenueOrderAck(client_order_id=req.client_order_id, status="rejected", error="nope")
        if req.client_order_id in self.orders:  # exchange-side cloid dedupe
            return VenueOrderAck(client_order_id=req.client_order_id, status="rejected", error="duplicate cloid")
        return self._book(req)

    def get_order_by_cloid(self, cloid):
        o = self.orders.get(cloid)
        return None if o is None else {"status": o["status"], "oid": o["oid"], "filled": o["filled"]}

    def cancel(self, symbol, cloid):
        self.cancelled.append(cloid)
        return True

    def cancel_all(self):
        self.cancel_all_calls += 1
        return 2

    def open_orders(self):
        return []

    def account(self):
        return VenueAccount(network=self.network, address=None, equity_usd=10000, margin_used=0,
                            withdrawable=10000, positions=self.positions)

    def fills_since(self, since):
        return []


class FakeGate:
    def __init__(self, passed=True, md_ts=None):
        self.passed = passed
        self.md_ts = md_ts or datetime.now(UTC) - timedelta(seconds=1)
        self.calls: list = []

    def fns(self):
        def build_context(network, symbol):
            return {"network": network, "symbol": symbol}

        def check(intent, ctx):
            self.calls.append(intent)
            passed = self.passed(intent) if callable(self.passed) else self.passed
            return GateResult(passed=passed, network=ctx["network"], md_ts=self.md_ts, checks=[
                GateCheck(name="max_order_notional", passed=passed, detail="ok" if passed else "too big",
                          limit=1000, value=intent.notional_usd)])
        return build_context, check


@pytest.fixture
def env(db, monkeypatch):
    from desk.db import execute, fetch_one
    from desk.execution import oms

    venue, gate, alerts = FakeVenue(), FakeGate(), []
    monkeypatch.setattr(oms, "_venue", lambda network: venue)
    monkeypatch.setattr(oms, "_gate", lambda: gate.fns())
    monkeypatch.setattr(oms, "_kill_engaged", lambda network: False)
    monkeypatch.setattr(oms, "_alert", lambda kind, msg, network, **f: alerts.append(kind))
    monkeypatch.setattr(oms, "_sleep", lambda s: None)
    prev = fetch_one("SELECT mode FROM desk_state WHERE network = 'paper'")["mode"]
    execute("UPDATE desk_state SET mode = 'auto' WHERE network = 'paper'")

    class E:
        pass
    e = E()
    e.venue, e.gate, e.alerts, e.oms = venue, gate, alerts, oms
    yield e
    execute("UPDATE desk_state SET mode = :m WHERE network = 'paper'", {"m": prev})


def make_intent(network="paper", **over):
    from desk.db import execute

    row = {"id": uuid4(), "network": network, "symbol": "BTC", "side": "buy", "notional_usd": 500,
           "order_type": "market", "limit_px": None, "leverage": 2, "stop_loss": 48000, "take_profit": 55000,
           "reduce_only": False, "tif": "Ioc", "thesis": "t", "invalidation": "i", "pm_decision": "approve",
           "pm_notional": None}
    row.update(over)
    execute("INSERT INTO intents (id, network, symbol, side, notional_usd, order_type, limit_px, leverage,"
            " stop_loss, take_profit, reduce_only, tif, thesis, invalidation, pm_decision, pm_notional)"
            " VALUES (:id, :network, :symbol, :side, :notional_usd, :order_type, :limit_px, :leverage,"
            " :stop_loss, :take_profit, :reduce_only, :tif, :thesis, :invalidation, :pm_decision, :pm_notional)",
            row)
    return row["id"]


def intent_row(iid):
    from desk.db import fetch_one

    return fetch_one("SELECT * FROM intents WHERE id = :i", {"i": iid})


def orders_for(iid):
    from desk.db import fetch_all

    return {r["kind"]: r for r in fetch_all("SELECT * FROM orders WHERE intent_id = :i", {"i": iid})}


def gate_rows(iid):
    from desk.db import fetch_all

    return fetch_all("SELECT * FROM gate_decisions WHERE intent_id = :i ORDER BY id", {"i": iid})


# ------------------------------------------------------------------ gate paths
def test_gate_rejection_records_decision_and_never_calls_venue(env):
    env.gate.passed = False
    iid = make_intent()
    out = env.oms.process_intent(iid)
    assert out["status"] == "gate_rejected"
    assert intent_row(iid)["status"] == "gate_rejected"
    g = gate_rows(iid)
    assert len(g) == 1 and g[0]["passed"] is False and g[0]["checks"][0]["name"] == "max_order_notional"
    assert env.venue.place_calls == [] and orders_for(iid) == {}
    assert "gate_rejected" in env.alerts


def test_pm_reject_skips_gate(env):
    iid = make_intent(pm_decision="reject")
    assert env.oms.process_intent(iid)["status"] == "pm_rejected"
    assert env.gate.calls == [] and gate_rows(iid) == []


def test_pm_resize_uses_pm_notional(env):
    iid = make_intent(pm_decision="resize", pm_notional=250)
    env.oms.process_intent(iid)
    assert env.gate.calls[0].notional_usd == 250
    assert float(orders_for(iid)["entry"]["size"]) == pytest.approx(0.005)


def test_approval_mode_leaves_intent_pending(env):
    from desk.db import execute

    execute("UPDATE desk_state SET mode = 'approval' WHERE network = 'paper'")
    iid = make_intent()
    out = env.oms.process_intent(iid)
    assert out["status"] == "pending_approval" and intent_row(iid)["status"] == "pending_approval"
    assert env.venue.place_calls == [] and len(gate_rows(iid)) == 1


def test_mainnet_always_requires_approval(env):
    assert env.oms._requires_approval("mainnet") is True


def test_kill_switch_double_check_blocks_even_if_gate_passes(env, monkeypatch):
    monkeypatch.setattr(env.oms, "_kill_engaged", lambda network: True)
    iid = make_intent()
    assert env.oms.process_intent(iid)["status"] == "gate_rejected"
    assert any(c["name"] == "kill_switch" and not c["passed"] for c in gate_rows(iid)[0]["checks"])
    assert env.venue.place_calls == []
    with pytest.raises(env.oms.OMSRefused):
        env.oms.submit_intent(iid, GateResult(passed=True, checks=[], network="paper"))


# ------------------------------------------------------------------ approval
def test_approve_with_edited_size_rechecks_gate(env):
    from desk.db import execute

    execute("UPDATE desk_state SET mode = 'approval' WHERE network = 'paper'")
    iid = make_intent()
    env.oms.process_intent(iid)
    out = env.oms.approve_intent(iid, "operator:admin", notional_override=100)
    assert [c.notional_usd for c in env.gate.calls] == [500, 100]
    assert len(gate_rows(iid)) == 2
    row = intent_row(iid)
    assert row["approved_by"] == "operator:admin" and row["approved_at"] is not None
    assert row["status"] == "submitted"
    assert float(orders_for(iid)["entry"]["size"]) == pytest.approx(0.002)
    assert out["order_id"] == orders_for(iid)["entry"]["id"]
    with pytest.raises(env.oms.OMSError):  # cannot approve twice
        env.oms.approve_intent(iid, "operator:admin")


def test_approve_gate_has_last_word(env):
    from desk.db import execute

    execute("UPDATE desk_state SET mode = 'approval' WHERE network = 'paper'")
    iid = make_intent()
    env.oms.process_intent(iid)
    env.gate.passed = lambda intent: intent.notional_usd <= 500
    out = env.oms.approve_intent(iid, "operator:admin", notional_override=5000)
    assert out["status"] == "gate_rejected" and intent_row(iid)["status"] == "gate_rejected"
    assert env.venue.place_calls == []


def test_reject_intent(env):
    from desk.db import execute

    execute("UPDATE desk_state SET mode = 'approval' WHERE network = 'paper'")
    iid = make_intent()
    env.oms.process_intent(iid)
    env.oms.reject_intent(iid, "operator:admin", "do not like it")
    assert intent_row(iid)["status"] == "rejected_by_human"
    with pytest.raises(env.oms.OMSError):
        env.oms.approve_intent(iid, "operator:admin")


# ------------------------------------------------------------------ submission + stops
def test_market_entry_gets_resting_reduce_only_stop_and_tp(env):
    iid = make_intent()
    out = env.oms.process_intent(iid)
    o = orders_for(iid)
    assert out["status"] == "submitted" and o["entry"]["state"] == "filled"
    stop, tp = o["stop"], o["take_profit"]
    for child, otype, px in ((stop, "stop_market", 48000), (tp, "take_profit_market", 55000)):
        assert child["order_type"] == otype and child["reduce_only"] is True
        assert float(child["trigger_px"]) == px and child["side"] == "sell"
        assert child["parent_order_id"] == o["entry"]["id"] and child["state"] == "acknowledged"
        assert float(child["size"]) == float(o["entry"]["filled_size"])
    venue_stop = env.venue.orders[stop["client_order_id"]]["req"]
    assert venue_stop.reduce_only and venue_stop.order_type == "stop_market" and venue_stop.trigger_px == 48000


def test_resting_limit_entry_gets_full_size_stop(env):
    iid = make_intent(order_type="limit", limit_px=49900, tif="Gtc", side="buy", take_profit=None)
    env.oms.process_intent(iid)
    o = orders_for(iid)
    assert o["entry"]["state"] == "acknowledged" and float(o["entry"]["filled_size"]) == 0
    assert float(o["stop"]["size"]) == float(o["entry"]["size"]) > 0
    assert "take_profit" not in o


def test_short_entry_stop_is_buy(env):
    iid = make_intent(side="sell", stop_loss=52000, take_profit=45000)
    env.oms.process_intent(iid)
    assert orders_for(iid)["stop"]["side"] == "buy"


def test_stop_failure_unwinds_filled_entry(env):
    env.venue.reject_types = {"stop_market"}
    iid = make_intent()
    out = env.oms.process_intent(iid)
    o = orders_for(iid)
    assert out["status"] == "stop_failed" and "stop_failed" in env.alerts
    close = o["close"]
    assert close["reduce_only"] is True and close["order_type"] == "market" and close["side"] == "sell"
    assert float(close["size"]) == float(o["entry"]["filled_size"]) and close["state"] == "filled"
    assert "take_profit" not in o


def test_latency_is_ack_minus_md_ts(env):
    md = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
    env.gate.md_ts = md
    env.venue.ack_time = md + timedelta(milliseconds=1234)
    iid = make_intent()
    env.oms.process_intent(iid)
    e = orders_for(iid)["entry"]
    assert e["latency_ms"] == 1234 and e["md_ts"] == md


# ------------------------------------------------------------------ idempotent retry
def test_timeout_then_retry_same_cloid_creates_one_order(env):
    env.venue.timeouts = [False, False]   # two timeouts where nothing landed, then success
    iid = make_intent(take_profit=None)
    env.oms.process_intent(iid)
    entry_calls = [r for r in env.venue.place_calls if r.order_type == "market"]
    assert len(entry_calls) == 3 and len({r.client_order_id for r in entry_calls}) == 1
    assert sum(1 for v in env.venue.orders.values() if v["req"].order_type == "market") == 1
    assert orders_for(iid)["entry"]["state"] == "filled"


def test_timeout_after_order_landed_adopts_it(env):
    env.venue.timeouts = [True]           # order reached the venue but the response timed out
    iid = make_intent(take_profit=None)
    env.oms.process_intent(iid)
    entry_calls = [r for r in env.venue.place_calls if r.order_type == "market"]
    assert len(entry_calls) == 1
    assert sum(1 for v in env.venue.orders.values() if v["req"].order_type == "market") == 1
    e = orders_for(iid)["entry"]
    assert e["state"] == "filled" and e["venue_order_id"] == "v1"


def test_timeouts_exhausted_marks_rejected_and_alerts(env):
    env.venue.timeouts = [False, False, False]
    iid = make_intent()
    env.oms.process_intent(iid)
    assert orders_for(iid)["entry"]["state"] == "rejected"
    assert "order_failed" in env.alerts and "stop" not in orders_for(iid)


def test_resubmitting_same_intent_does_not_duplicate_order_row(env):
    from desk.db import fetch_all

    iid = make_intent(take_profit=None)
    env.oms.process_intent(iid)
    assert env.oms.process_intent(iid)["status"] == "submitted"  # already processed: no-op
    assert len(fetch_all("SELECT id FROM orders WHERE intent_id = :i AND kind = 'entry'", {"i": iid})) == 1


# ------------------------------------------------------------------ operator actions
def test_reduce_position_is_gated_reduce_only_without_stop(env):
    env.venue.positions = [VenuePosition(symbol="BTC", size=0.02, entry_px=50000, mark_px=50000,
                                         liquidation_px=None, unrealized_pnl=0, leverage=2)]
    out = env.oms.reduce_position("paper", "BTC", 0.5, "operator:admin")
    gated = env.gate.calls[-1]
    assert gated.reduce_only and gated.side.value == "sell" and gated.stop_loss is None
    row = intent_row(out["intent_id"])
    assert row["origin"] == "operator" and row["approved_by"] == "operator:admin"
    o = orders_for(out["intent_id"])
    assert set(o) == {"close"} and o["close"]["reduce_only"] is True and float(o["close"]["size"]) == 0.01


def test_reduce_position_gate_rejection(env):
    env.venue.positions = [VenuePosition(symbol="BTC", size=-0.02, entry_px=50000, mark_px=50000,
                                         liquidation_px=None, unrealized_pnl=0, leverage=2)]
    env.gate.passed = False
    out = env.oms.reduce_position("paper", "BTC", 1.0, "chat", origin="chat")
    assert out["status"] == "gate_rejected" and env.venue.place_calls == []


def test_cancel_all_and_flatten(env):
    iid = make_intent(order_type="limit", limit_px=49900, tif="Gtc", take_profit=None)
    env.oms.process_intent(iid)
    env.venue.positions = [VenuePosition(symbol="ETH", size=-1.5, entry_px=3000, mark_px=3000,
                                         liquidation_px=None, unrealized_pnl=0, leverage=2)]
    assert env.oms.flatten_all("paper", "operator:admin") == 1
    assert env.venue.cancel_all_calls == 1
    o = orders_for(iid)
    assert o["entry"]["state"] == "cancelled" and o["stop"]["state"] == "cancelled"
    flat = env.venue.place_calls[-1]
    assert flat.symbol == "ETH" and flat.side == "buy" and flat.size == 1.5 and flat.reduce_only


def test_ack_after_kill_switch_local_cancel_is_corrected_and_stop_placed(env, monkeypatch):
    from desk.db import execute

    iid = make_intent()
    real_place = env.venue.place_order

    def place_while_killed(req):
        if req.order_type == "market":  # kill switch marks the in-flight entry cancelled
            execute("UPDATE orders SET state = 'cancelled' WHERE client_order_id = :c",
                    {"c": req.client_order_id})
        return real_place(req)

    monkeypatch.setattr(env.venue, "place_order", place_while_killed)
    env.oms.process_intent(iid)
    o = orders_for(iid)
    assert o["entry"]["state"] == "filled" and "stop" in o
    assert "order_state_race" in env.alerts


def test_reduce_position_notional_never_rounds_above_position(env):
    from desk.db import fetch_one

    env.venue.mark = 97123.456
    env.venue.positions = [VenuePosition(symbol="BTC", size=0.12345, entry_px=97000, mark_px=env.venue.mark,
                                         liquidation_px=None, unrealized_pnl=0, leverage=1)]
    out = env.oms.reduce_position("paper", "BTC", 1.0, "operator:t")
    row = fetch_one("SELECT notional_usd FROM intents WHERE id = :i", {"i": out["intent_id"]})
    assert float(row["notional_usd"]) <= 0.12345 * 97123.456


def test_rejected_stop_on_resting_entry_is_deferred_not_unwound(env):
    env.venue.reject_types = {"stop_market"}
    iid = make_intent(order_type="limit", limit_px=49900, tif="Gtc", take_profit=55000)
    out = env.oms.process_intent(iid)
    o = orders_for(iid)
    assert out["status"] == "stop_deferred"
    assert o["entry"]["state"] == "acknowledged" and env.venue.cancelled == []
    assert "close" not in o and "take_profit" not in o


def test_attach_protective_places_stop_and_tp_after_fill(env):
    from desk.execution import orders as ords

    env.venue.reject_types = {"stop_market"}
    iid = make_intent(order_type="limit", limit_px=49900, tif="Gtc", take_profit=55000)
    env.oms.process_intent(iid)
    entry = orders_for(iid)["entry"]
    env.venue.reject_types = set()
    ords.transition(entry["id"], "partially_filled", filled_size=0.004)
    r = env.oms.attach_protective(entry["id"], venue=env.venue)
    assert r["action"] == "placed" and r["stop"] == "acknowledged"
    from desk.db import fetch_all

    live = fetch_all("SELECT kind, size, state FROM orders WHERE parent_order_id = :p AND state = 'acknowledged'",
                     {"p": entry["id"]})
    assert sorted((x["kind"], float(x["size"])) for x in live) == [("stop", 0.004), ("take_profit", 0.004)]
    # more of the entry fills: protection is replaced at the new size
    ords.transition(entry["id"], "filled", filled_size=0.01)
    env.oms.attach_protective(entry["id"], venue=env.venue)
    live = fetch_all("SELECT kind, size FROM orders WHERE parent_order_id = :p AND state = 'acknowledged'",
                     {"p": entry["id"]})
    assert sorted((x["kind"], float(x["size"])) for x in live) == [("stop", 0.01), ("take_profit", 0.01)]
    assert env.oms.attach_protective(entry["id"], venue=env.venue)["action"] == "none"


def test_attach_protective_unwinds_when_stop_still_rejected(env):
    from desk.execution import orders as ords

    env.venue.reject_types = {"stop_market"}
    iid = make_intent(order_type="limit", limit_px=49900, tif="Gtc", take_profit=None)
    env.oms.process_intent(iid)
    entry = orders_for(iid)["entry"]
    ords.transition(entry["id"], "filled", filled_size=0.01)
    assert env.oms.attach_protective(entry["id"], venue=env.venue)["action"] == "unwound"
    close = orders_for(iid)["close"]
    assert close["reduce_only"] and float(close["size"]) == 0.01
