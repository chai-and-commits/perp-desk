from datetime import datetime, timezone
from uuid import uuid4

import pytest

from desk.db import execute, fetch_all, fetch_one
from desk.execution.reconcile import reconcile
from desk.execution.sync import sync_loop_once
from desk.execution.venue import VenueAccount, VenueFill, VenueOpenOrder, VenuePosition

pytestmark = pytest.mark.db


class FakeVenue:
    def __init__(self, network, open_orders=None, by_cloid=None, fills=None, positions=None):
        self.network = network
        self._open = open_orders or []
        self._by = by_cloid or {}
        self._fills = fills or []
        self._pos = positions or []

    def open_orders(self):
        return self._open

    def get_order_by_cloid(self, c):
        return self._by.get(c)

    def fills_since(self, since):
        return [f for f in self._fills if f.ts >= since]

    def account(self):
        return VenueAccount(network=self.network, address=None, equity_usd=1000.0, margin_used=0.0,
                            withdrawable=1000.0, positions=self._pos)


@pytest.fixture
def net(db):
    n = "testnet"
    for t in ("fills", "order_events", "orders", "reconciliations", "account_snapshots"):
        execute(f"DELETE FROM {t} WHERE network = :n", {"n": n})
    return n


def mk_order(net, state="submitted", size=1.0, symbol="BTC", side="buy"):
    oid, cloid = uuid4(), "0x" + uuid4().hex
    execute("INSERT INTO orders (id, client_order_id, network, kind, symbol, side, size, order_type, state) "
            "VALUES (:i, :c, :n, 'entry', :s, :sd, :z, 'limit', :st)",
            {"i": oid, "c": cloid, "n": net, "s": symbol, "sd": side, "z": size, "st": state})
    return oid, cloid


def mk_fill(cloid, fid, size=1.0, px=100.0, symbol="BTC", side="buy"):
    return VenueFill(venue_fill_id=fid, client_order_id=cloid, venue_order_id="v1", symbol=symbol, side=side,
                     px=px, size=size, fee_usd=0.1, closed_pnl=None, ts=datetime.now(timezone.utc))


def pos(symbol, size):
    return VenuePosition(symbol=symbol, size=size, entry_px=100, mark_px=100, liquidation_px=None,
                         unrealized_pnl=0, leverage=1)


def test_submitted_never_acked_adopts_filled(net):
    oid, cloid = mk_order(net)
    v = FakeVenue(net, by_cloid={cloid: {"status": "filled", "filled_size": 1.0, "avg_px": 100.0,
                                         "venue_order_id": "v1"}},
                  fills=[mk_fill(cloid, f"f-{cloid}")], positions=[pos("BTC", 1.0)])
    diffs = reconcile(net, venue=v)
    assert [d["kind"] for d in diffs] == ["submitted_never_acked"]
    o = fetch_one("SELECT state, filled_size FROM orders WHERE id = :i", {"i": oid})
    assert o["state"] == "filled" and float(o["filled_size"]) == 1.0
    ev = fetch_all("SELECT payload FROM order_events WHERE order_id = :i", {"i": oid})
    assert any((e["payload"] or {}).get("source") == "reconcile" for e in ev)
    assert fetch_one("SELECT count(*) AS c FROM reconciliations WHERE network = :n", {"n": net})["c"] == 1
    assert fetch_one("SELECT count(*) AS c FROM fills WHERE network = :n", {"n": net})["c"] == 1


def test_unknown_venue_order_reported_not_inserted(net):
    vo = VenueOpenOrder(client_order_id="0xdead", venue_order_id="9", symbol="ETH", side="buy", size=1,
                        limit_px=10, trigger_px=None, reduce_only=False, order_type="limit")
    diffs = reconcile(net, venue=FakeVenue(net, open_orders=[vo]))
    assert diffs[0]["kind"] == "venue_open_local_missing"
    assert fetch_one("SELECT count(*) AS c FROM orders WHERE network = :n", {"n": net})["c"] == 0


def test_position_mismatch_reported(net):
    diffs = reconcile(net, venue=FakeVenue(net, positions=[pos("SOL", 3.0)]))
    assert diffs[0]["kind"] == "position_size_mismatch" and diffs[0]["venue"] == 3.0 and diffs[0]["local"] == 0.0


def test_fills_ingestion_idempotent_and_advances(net):
    oid, cloid = mk_order(net, state="acknowledged", size=2.0)
    v = FakeVenue(net, fills=[mk_fill(cloid, "a" + cloid, size=1.0), mk_fill(cloid, "b" + cloid, size=1.0, px=110)])
    sync_loop_once(net, venue=v)
    sync_loop_once(net, venue=v)
    assert fetch_one("SELECT count(*) AS c FROM fills WHERE network = :n", {"n": net})["c"] == 2
    o = fetch_one("SELECT state, filled_size, avg_fill_px FROM orders WHERE id = :i", {"i": oid})
    assert o["state"] == "filled" and float(o["avg_fill_px"]) == 105.0
    assert fetch_one("SELECT count(*) AS c FROM account_snapshots WHERE network = :n", {"n": net})["c"] == 1


def test_network_isolation(net):
    execute("DELETE FROM fills WHERE network IN ('paper','mainnet')")
    sync_loop_once(net, venue=FakeVenue(net, fills=[mk_fill(None, "iso-" + uuid4().hex)]))
    rows = fetch_all("SELECT network FROM fills WHERE venue_fill_id LIKE 'iso-%'")
    assert {r["network"] for r in rows} == {net}
    assert fetch_one("SELECT count(*) AS c FROM fills WHERE network IN ('paper','mainnet')")["c"] == 0


def test_venue_open_but_local_terminal_reported(net):
    oid, cloid = mk_order(net, state="cancelled")
    vo = VenueOpenOrder(client_order_id=cloid, venue_order_id="9", symbol="BTC", side="buy", size=1,
                        limit_px=10, trigger_px=None, reduce_only=False, order_type="limit")
    diffs = reconcile(net, venue=FakeVenue(net, open_orders=[vo]))
    assert [d["kind"] for d in diffs] == ["venue_open_local_terminal"]
    assert diffs[0]["order_id"] == str(oid)


def test_stop_fill_cancels_take_profit_sibling(net):
    parent, _ = mk_order(net, state="filled")
    ids = {}
    for kind in ("stop", "take_profit"):
        oid, cloid = uuid4(), "0x" + uuid4().hex
        execute("INSERT INTO orders (id, client_order_id, network, kind, symbol, side, size, order_type, state,"
                " parent_order_id, reduce_only) VALUES (:i, :c, :n, :k, 'BTC', 'sell', 1, 'stop_market',"
                " 'acknowledged', :p, true)", {"i": oid, "c": cloid, "n": net, "k": kind, "p": parent})
        ids[kind] = (oid, cloid)

    class V(FakeVenue):
        cancelled: list = []

        def cancel(self, symbol, cloid):
            self.cancelled.append(cloid)
            return True

    v = V(net, fills=[mk_fill(ids["stop"][1], "s" + ids["stop"][1], side="sell")])
    sync_loop_once(net, venue=v)
    assert v.cancelled == [ids["take_profit"][1]]
    st = fetch_one("SELECT state FROM orders WHERE id = :i", {"i": ids["take_profit"][0]})["state"]
    assert st == "cancelled"


def test_entry_fill_triggers_protective_attach(net, monkeypatch):
    from desk.execution import oms

    calls = []
    monkeypatch.setattr(oms, "attach_protective", lambda oid, venue=None, actor="system": calls.append(oid))
    oid, cloid = mk_order(net, state="acknowledged", size=1.0)
    sync_loop_once(net, venue=FakeVenue(net, fills=[mk_fill(cloid, "e" + cloid)]))
    assert calls == [oid]
