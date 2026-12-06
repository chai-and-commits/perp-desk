import sys
import uuid

import pytest

from desk.db import execute, fetch_all
from desk.execution.venue import AssetRules, VenueAccount, VenueOrderAck, VenuePosition

pytestmark = pytest.mark.db
NET = "testnet"


class FakeVenue:
    network = NET

    def __init__(self, positions=(), cancel_raises=False):
        self.placed = []
        self.cancel_calls = 0
        self.cancel_raises = cancel_raises
        self.positions = list(positions)

    def asset_rules(self, symbol):
        return AssetRules(symbol=symbol, sz_decimals=3, max_leverage=10)

    def cancel_all(self):
        self.cancel_calls += 1
        if self.cancel_raises:
            raise RuntimeError("venue down")
        return 2

    def account(self):
        return VenueAccount(network=NET, address=None, equity_usd=1000, margin_used=0, withdrawable=0,
                            positions=self.positions)

    def place_order(self, req):
        self.placed.append(req)
        return VenueOrderAck(client_order_id=req.client_order_id, status="filled", venue_order_id="v1",
                             filled_size=req.size, avg_px=100.0)


def pos(sym, size):
    return VenuePosition(symbol=sym, size=size, entry_px=100, mark_px=100, liquidation_px=None,
                         unrealized_pnl=0, leverage=1)


@pytest.fixture(autouse=True)
def clean(db, monkeypatch):
    execute("DELETE FROM fills WHERE network = :n", {"n": NET})
    execute("DELETE FROM order_events WHERE network = :n", {"n": NET})
    execute("DELETE FROM orders WHERE network = :n", {"n": NET})
    execute("UPDATE desk_state SET kill_engaged = false WHERE network = :n", {"n": NET})
    import desk.alerts as alerts

    monkeypatch.setattr(alerts, "send", lambda *a, **k: None, raising=False)
    yield
    execute("UPDATE desk_state SET kill_engaged = false WHERE network = :n", {"n": NET})


def use(monkeypatch, venue):
    import desk.execution.venue as v

    monkeypatch.setattr(v, "get_venue", lambda network: venue)


def add_order(state="acknowledged"):
    oid = uuid.uuid4()
    execute("INSERT INTO orders (id, client_order_id, network, kind, symbol, side, size, order_type, state) "
            "VALUES (:i, :c, :n, 'entry', 'BTC', 'buy', 1, 'limit', :s)",
            {"i": oid, "c": "0x" + uuid.uuid4().hex, "n": NET, "s": state})
    return oid


def test_engage_cancels_and_blocks(monkeypatch):
    from desk.risk import kill

    venue = FakeVenue()
    use(monkeypatch, venue)
    live, done = add_order("acknowledged"), add_order("filled")
    s = kill.engage(NET, "operator:admin", reason="test")
    assert kill.is_engaged(NET)
    assert venue.cancel_calls == 1 and s["errors"] == [] and s["cancelled"] >= 1
    states = {r["id"]: r["state"] for r in fetch_all("SELECT id, state FROM orders WHERE network = :n", {"n": NET})}
    assert states[live] == "cancelled" and states[done] == "filled"
    ev = fetch_all("SELECT payload FROM order_events WHERE order_id = :i", {"i": live})
    assert ev[0]["payload"]["source"] == "kill_switch"
    a = fetch_all("SELECT actor FROM audit_log WHERE network = :n AND action = 'kill_switch.engage' "
                  "ORDER BY id DESC LIMIT 1", {"n": NET})
    assert a[0]["actor"] == "operator:admin"


def test_flag_set_even_if_cancel_all_raises(monkeypatch):
    from desk.risk import kill

    use(monkeypatch, FakeVenue(cancel_raises=True))
    s = kill.engage(NET, "cli")
    assert kill.is_engaged(NET)
    assert any("cancel_all" in e for e in s["errors"])


def test_flag_set_even_if_venue_unavailable(monkeypatch):
    import desk.execution.venue as v
    from desk.risk import kill

    def boom(network):
        raise RuntimeError("no keys")

    monkeypatch.setattr(v, "get_venue", boom)
    s = kill.engage(NET, "cli")
    assert kill.is_engaged(NET) and s["errors"]


def test_flatten_sends_reduce_only_orders(monkeypatch):
    from desk.risk import kill

    venue = FakeVenue([pos("BTC", 0.12345), pos("ETH", -2.0), pos("SOL", 0)])
    use(monkeypatch, venue)
    s = kill.engage(NET, "cli", flatten=True)
    assert {(r.symbol, r.side) for r in venue.placed} == {("BTC", "sell"), ("ETH", "buy")}
    assert all(r.reduce_only and r.tif == "Ioc" and r.order_type == "market" for r in venue.placed)
    assert [r.size for r in venue.placed if r.symbol == "BTC"] == [0.123]
    assert len(s["flattened"]) == 2
    rows = fetch_all("SELECT reduce_only, state FROM orders WHERE network = :n AND kind = 'flatten'", {"n": NET})
    assert len(rows) == 2 and all(r["reduce_only"] and r["state"] == "filled" for r in rows)


def test_no_flatten_by_default(monkeypatch):
    from desk.risk import kill

    venue = FakeVenue([pos("BTC", 1)])
    use(monkeypatch, venue)
    kill.engage(NET, "cli")
    assert venue.placed == []


def test_rearm_clears(monkeypatch):
    from desk.risk import kill

    use(monkeypatch, FakeVenue())
    kill.engage(NET, "cli")
    kill.rearm(NET, "operator:admin")
    assert not kill.is_engaged(NET)
    acts = [r["action"] for r in fetch_all("SELECT action FROM audit_log WHERE network = :n", {"n": NET})]
    assert "kill_switch.rearm" in acts


def test_works_without_llm(monkeypatch):
    from desk.risk import kill

    for k in ("GROQ_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setitem(sys.modules, "desk.llm", None)  # import desk.llm now raises ImportError
    use(monkeypatch, FakeVenue([pos("BTC", 1)]))
    s = kill.engage(NET, "cli", flatten=True)
    assert kill.is_engaged(NET) and s["errors"] == []


class BookVenue(FakeVenue):
    """Venue with a real book: open_orders + cancel by cloid."""

    def __init__(self, book, positions=(), fill_ratio=1.0):
        super().__init__(positions)
        self.book = list(book)
        self.fill_ratio = fill_ratio

    def open_orders(self):
        return list(self.book)

    def cancel(self, symbol, cloid):
        self.book = [o for o in self.book if o.client_order_id != cloid]
        return True

    def cancel_all(self):
        self.cancel_calls += 1
        n, self.book = len(self.book), []
        return n

    def place_order(self, req):
        self.placed.append(req)
        filled = round(req.size * self.fill_ratio, 3)
        return VenueOrderAck(client_order_id=req.client_order_id,
                             status="filled" if self.fill_ratio == 1 else "partially_filled",
                             venue_order_id="v1", filled_size=filled, avg_px=100.0)


def add_kind(kind, state="acknowledged"):
    oid, cloid = uuid.uuid4(), "0x" + uuid.uuid4().hex
    execute("INSERT INTO orders (id, client_order_id, network, kind, symbol, side, size, order_type, state, "
            "reduce_only) VALUES (:i, :c, :n, :k, 'BTC', 'sell', 1, 'stop_market', :s, :ro)",
            {"i": oid, "c": cloid, "n": NET, "k": kind, "s": state, "ro": kind != "entry"})
    return oid, cloid


def resting(cloid, reduce_only):
    from desk.execution.venue import VenueOpenOrder

    return VenueOpenOrder(client_order_id=cloid, venue_order_id="1", symbol="BTC", side="sell", size=1,
                          limit_px=None, trigger_px=90, reduce_only=reduce_only, order_type="Stop Market")


def test_kill_without_flatten_keeps_stops(monkeypatch):
    from desk.risk import kill

    entry, ecl = add_kind("entry")
    stop, scl = add_kind("stop")
    venue = BookVenue([resting(ecl, False), resting(scl, True)], positions=[pos("BTC", 1)])
    use(monkeypatch, venue)
    s = kill.engage(NET, "cli")
    assert s["errors"] == [] and venue.cancel_calls == 0
    assert [o.client_order_id for o in venue.book] == [scl]
    states = {r["id"]: r["state"] for r in fetch_all("SELECT id, state FROM orders WHERE network = :n", {"n": NET})}
    assert states[entry] == "cancelled" and states[stop] == "acknowledged"


def test_kill_with_flatten_removes_stops_after_close(monkeypatch):
    from desk.risk import kill

    _, scl = add_kind("stop")
    venue = BookVenue([resting(scl, True)], positions=[pos("BTC", 1)])
    use(monkeypatch, venue)
    s = kill.engage(NET, "cli", flatten=True)
    assert s["errors"] == [] and venue.book == []


def test_partial_flatten_is_an_error_and_keeps_stops(monkeypatch):
    from desk.risk import kill

    _, scl = add_kind("stop")
    venue = BookVenue([resting(scl, True)], positions=[pos("BTC", 1)], fill_ratio=0.5)
    use(monkeypatch, venue)
    s = kill.engage(NET, "cli", flatten=True)
    assert any("only 0.5 of 1" in e for e in s["errors"])
    assert [o.client_order_id for o in venue.book] == [scl]


def test_failed_venue_cancel_leaves_local_orders_open(monkeypatch):
    from desk.risk import kill

    live = add_order("acknowledged")
    use(monkeypatch, FakeVenue(cancel_raises=True))
    kill.engage(NET, "cli")
    st = fetch_all("SELECT state FROM orders WHERE id = :i", {"i": live})[0]["state"]
    assert st == "acknowledged"
