import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from desk.agents.chop import chop_score
from desk.db import tx

pytestmark = pytest.mark.db
T = datetime(2026, 1, 10, 12, tzinfo=timezone.utc)


def _sym() -> str:
    return "T" + uuid.uuid4().hex[:8]


def seed(sym, last_rate, oi_now, oi_24, zigzag=True, funding=True, oi=True, candles=True):
    with tx() as c:
        if funding:
            for h in range(168):
                rate = last_rate if h == 0 else (0.00001 if h % 2 else 0.00002)
                c.execute(text("INSERT INTO funding (symbol,time,rate) VALUES (:s,:t,:r)"),
                          {"s": sym, "t": T - timedelta(hours=h), "r": rate})
        if oi:
            for ts, v in ((T, oi_now), (T - timedelta(hours=24), oi_24), (T - timedelta(hours=4), oi_now)):
                c.execute(text("INSERT INTO market_snapshots (symbol,ts,mark_px,open_interest) VALUES (:s,:t,100,:o)"),
                          {"s": sym, "t": ts, "o": v})
        if candles:
            for h in range(24):
                close_t = T - timedelta(hours=h)
                px = (100 + (h % 2)) if zigzag else 100 + (23 - h)
                c.execute(text("INSERT INTO candles VALUES (:s,'1h',:o,:c,:p,:p,:p,:p,1)"),
                          {"s": sym, "o": close_t - timedelta(hours=1), "c": close_t, "p": px})


def test_both_extreme_and_climbing_is_high(db):
    s = _sym()
    seed(s, 0.0003, 120, 100)
    r = chop_score(s, T)
    assert r["score"] > 66 and r["label"] == "extreme"
    assert r["direction_of_crowding"] == "long"
    assert r["components"]["oi_change_24h_pct"] == pytest.approx(20)
    assert r["sources"]


def test_extreme_funding_oi_falling_is_calm(db):
    s = _sym()
    seed(s, 0.0003, 80, 100)
    assert chop_score(s, T)["label"] == "calm"


def test_normal_funding_oi_climbing_is_calm(db):
    s = _sym()
    seed(s, 0.000015, 120, 100)
    assert chop_score(s, T)["score"] < 33


def test_neither_is_zero_and_short_crowding(db):
    s = _sym()
    seed(s, -0.000015, 100, 100)
    assert chop_score(s, T)["score"] == 0
    s2 = _sym()
    seed(s2, -0.0003, 120, 100)
    assert chop_score(s2, T)["direction_of_crowding"] == "short"


def test_trending_market_lowers_score(db):
    a, b = _sym(), _sym()
    seed(a, 0.0003, 120, 100, zigzag=True)
    seed(b, 0.0003, 120, 100, zigzag=False)
    assert chop_score(b, T)["score"] < chop_score(a, T)["score"]


@pytest.mark.parametrize("missing", ["funding", "oi", "candles"])
def test_missing_data_returns_none(db, missing):
    s = _sym()
    seed(s, 0.0003, 120, 100, **{missing: False})
    r = chop_score(s, T)
    assert r["score"] is None and r["reason"]


def test_as_of_ignores_future_data(db):
    s = _sym()
    seed(s, 0.0003, 120, 100)
    assert chop_score(s, T - timedelta(days=30))["score"] is None
