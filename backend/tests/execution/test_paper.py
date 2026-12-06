from datetime import datetime, timedelta, timezone

import pytest

from desk.db import execute
from desk.execution.paper import PaperVenue
from desk.execution.venue import VenueOrderRequest

pytestmark = pytest.mark.db


class Marks:
    def __init__(self, **px):
        self.px = px

    def __call__(self, sym):
        return self.px[sym], datetime.now(timezone.utc)


@pytest.fixture
def marks(db):
    for t in ("paper_fills", "paper_orders", "paper_positions", "paper_account"):
        execute(f"DELETE FROM {t}")
    return Marks(BTC=100000.0, ETH=3000.0, SOL=150.0)


def req(i, side="buy", size=0.01, typ="market", **kw):
    return VenueOrderRequest(client_order_id=f"0x{i:032x}", symbol=kw.pop("symbol", "BTC"), side=side,
                             size=size, order_type=typ, **kw)


EPOCH = datetime(2000, 1, 1, tzinfo=timezone.utc)


def test_market_fill_and_fee(marks):
    v = PaperVenue(marks)
    ack = v.place_order(req(1))
    assert ack.status == "filled" and ack.filled_size == 0.01
    assert ack.avg_px == pytest.approx(100000 * 1.0002)
    acct = v.account()
    assert acct.positions[0].size == 0.01
    fee = 0.01 * ack.avg_px * 0.00045
    # mark unchanged: equity = start - fee - slippage cost
    assert acct.equity_usd == pytest.approx(10000 - fee - 0.01 * (ack.avg_px - 100000))
    assert v.fills_since(EPOCH)[0].fee_usd == pytest.approx(fee)


def test_cloid_idempotent(marks):
    v = PaperVenue(marks)
    a = v.place_order(req(2))
    b = v.place_order(req(2))
    assert a.venue_order_id == b.venue_order_id and b.status == "filled"
    assert len(v.fills_since(EPOCH)) == 1
    assert v.get_order_by_cloid(f"0x{2:032x}")["status"] == "filled"


def test_resting_limit_fills_when_crossed(marks):
    v = PaperVenue(marks)
    ack = v.place_order(req(3, typ="limit", limit_px=99000.0))
    assert ack.status == "acknowledged"
    assert len(v.open_orders()) == 1
    marks.px["BTC"] = 98900.0
    assert v.open_orders() == []
    assert v.account().positions[0].entry_px == 99000.0


def test_stop_triggers_and_closes(marks):
    v = PaperVenue(marks)
    v.place_order(req(4))
    stop = v.place_order(req(5, side="sell", typ="stop_market", trigger_px=99000.0, size=0.01))
    assert stop.status == "acknowledged"
    assert v.open_orders()[0].reduce_only
    marks.px["BTC"] = 99500.0
    assert len(v.open_orders()) == 1
    marks.px["BTC"] = 98900.0
    assert v.open_orders() == []
    acct = v.account()
    assert acct.positions == []
    assert acct.equity_usd < 10000


def test_partial_close_reduce_only(marks):
    v = PaperVenue(marks)
    v.place_order(req(6, size=0.02))
    ack = v.place_order(req(7, side="sell", size=0.005, reduce_only=True))
    assert ack.status == "filled"
    assert v.account().positions[0].size == pytest.approx(0.015)
    bad = v.place_order(req(8, side="buy", size=0.01, reduce_only=True))
    assert bad.status == "rejected"
    big = v.place_order(req(9, side="sell", size=1.0, reduce_only=True))
    assert big.filled_size == pytest.approx(0.015)
    assert v.account().positions == []


def test_cancel_all(marks):
    v = PaperVenue(marks)
    v.place_order(req(10, typ="limit", limit_px=90000.0))
    v.place_order(req(11, typ="limit", limit_px=80000.0))
    assert v.cancel("BTC", f"0x{10:032x}")
    assert v.cancel_all() == 1
    assert v.open_orders() == []


def test_restart_sees_state(marks):
    PaperVenue(marks).place_order(req(12))
    PaperVenue(marks).place_order(req(13, typ="limit", limit_px=90000.0))
    v2 = PaperVenue(marks)
    assert v2.account().positions[0].size == 0.01
    assert len(v2.open_orders()) == 1


def test_min_notional_rejected(marks):
    v = PaperVenue(marks)
    ack = v.place_order(req(14, size=0.00005))
    assert ack.status == "rejected" and "notional" in ack.error
    assert v.account().positions == []


def test_funding_accrues_hourly(marks):
    t = [datetime.now(timezone.utc)]
    v = PaperVenue(marks, funding_provider=lambda s: 0.0001, now=lambda: t[0])
    v.place_order(req(15))
    t[0] += timedelta(hours=2, minutes=5)
    pos = v.account().positions[0]
    assert pos.funding_paid == pytest.approx(0.01 * 100000 * 0.0001 * 2)
