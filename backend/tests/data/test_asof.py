"""As-of guarantee: no data tool ever returns anything stamped after as_of."""
from datetime import datetime, timedelta, timezone

import pytest

from desk.data import tools as T
from desk.db import execute

pytestmark = pytest.mark.db
SYM = "TSTA"
AS_OF = (datetime.now(timezone.utc) - timedelta(days=1)).replace(hour=12, minute=0, second=0, microsecond=0)
H = timedelta(hours=1)


@pytest.fixture
def seeded(db):
    for t in ("candles", "funding", "market_snapshots", "book_snapshots"):
        execute(f"DELETE FROM {t} WHERE symbol=:s", {"s": SYM})
    execute("DELETE FROM news WHERE guid LIKE 'asof-%'")
    # candles open every hour from -30h to +10h; the candle opened at as_of-1h closes exactly at as_of
    for i in range(-30, 10):
        o = AS_OF + i * H
        execute("""INSERT INTO candles (symbol,interval,open_time,close_time,open,high,low,close,volume)
                   VALUES (:s,'1h',:o,:c,:px,:px,:px,:px,1)""",
                {"s": SYM, "o": o, "c": o + H, "px": 100 + i})
    for i in range(-200, 20):
        execute("INSERT INTO funding (symbol,time,rate) VALUES (:s,:t,:r)",
                {"s": SYM, "t": AS_OF + i * H, "r": 0.0001 + i * 1e-8})
    for i in range(-60, 5):
        t = AS_OF + i * H - timedelta(minutes=5)
        execute("INSERT INTO market_snapshots (symbol,ts,mark_px,open_interest) VALUES (:s,:t,:p,:oi)",
                {"s": SYM, "t": t, "p": 100 + i, "oi": 1000 + i * 10})
        execute("""INSERT INTO book_snapshots (symbol,ts,bids,asks)
                   VALUES (:s,:t,CAST(:b AS jsonb),CAST(:a AS jsonb))""",
                {"s": SYM, "t": t, "b": f"[[{99+i},1],[{98+i},2]]", "a": f"[[{101+i},1],[{102+i},2]]"})
    for i, d in enumerate([-5, -1, 0, 1, 5]):
        execute("""INSERT INTO news (source,guid,title,symbols,published_at)
                   VALUES ('t',:g,:ti,ARRAY[CAST(:s AS TEXT)],:p)""",
                {"g": f"asof-{i}", "ti": f"n{d}", "s": SYM, "p": AS_OF + d * H})


def test_naive_rejected():
    naive = datetime(2024, 1, 1)
    for fn in (lambda: T.get_candles(SYM, naive), lambda: T.get_funding_history(SYM, naive),
               lambda: T.get_snapshot(SYM, naive), lambda: T.get_book(SYM, naive),
               lambda: T.get_open_interest_series(SYM, naive), lambda: T.get_news(naive),
               lambda: T.realized_vol(SYM, naive), lambda: T.returns(SYM, naive),
               lambda: T.funding_stats(SYM, naive), lambda: T.oi_change(SYM, naive)):
        with pytest.raises(ValueError):
            fn()


def test_candles_only_closed(seeded):
    c = T.get_candles(SYM, AS_OF)
    assert c and all(x["close_time"] <= AS_OF for x in c)
    assert c[-1]["close_time"] == AS_OF  # closes exactly at as_of: included
    assert [x["close_time"] for x in c] == sorted(x["close_time"] for x in c)
    assert len(c) == 30
    # one minute earlier the candle closing at as_of has NOT closed yet
    c2 = T.get_candles(SYM, AS_OF - timedelta(minutes=1))
    assert c2[-1]["close_time"] == AS_OF - H
    assert isinstance(c[-1]["close"], float) and c[-1]["source"]["table"] == "candles"


def test_funding(seeded):
    f = T.get_funding_history(SYM, AS_OF)
    assert f and max(x["time"] for x in f) == AS_OF
    assert all(AS_OF - timedelta(hours=168) < x["time"] <= AS_OF for x in f)


def test_snapshot_book_oi(seeded):
    s = T.get_snapshot(SYM, AS_OF)
    assert s["ts"] == AS_OF - timedelta(minutes=5)
    assert s["age_s"] == 300.0
    b = T.get_book(SYM, AS_OF)
    assert b["ts"] <= AS_OF and b["spread_bps"] > 0 and b["bid_depth_usd_top5"] > 0
    assert b["best_bid"] == 99 and b["best_ask"] == 101
    series = T.get_open_interest_series(SYM, AS_OF)
    assert series and all(x["ts"] <= AS_OF for x in series)
    assert len({x["hour"] for x in series}) == len(series)
    assert series[-1]["ts"] == s["ts"]


def test_news(seeded):
    n = T.get_news(AS_OF)
    assert [x["title"] for x in n] == ["n0", "n-1", "n-5"]
    assert all(x["untrusted"] and x["published_at"] <= AS_OF for x in n)
    assert len(T.get_news(AS_OF, symbol=SYM)) == 3
    assert T.get_news(AS_OF, symbol="NOPE") == []


def test_features_ignore_future(seeded):
    r = T.returns(SYM, AS_OF, (1, 4, 24))
    # last closed candle opened at -1h, close 99; one hour earlier close 98
    assert r[1]["value"] == pytest.approx((99 / 98 - 1) * 100)
    assert r[24]["value"] == pytest.approx((99 / 75 - 1) * 100)
    assert T.realized_vol(SYM, AS_OF)["value"] > 0
    fs = T.funding_stats(SYM, AS_OF)
    assert fs["current"] == pytest.approx(0.0001) and fs["annualized"] == pytest.approx(0.0001 * 8760)
    assert fs["zscore_7d"] is not None
    oc = T.oi_change(SYM, AS_OF, (4, 24))
    # now: i=0 (as_of-5m) -> 1000; latest <= as_of-4h is i=-4 -> 960
    assert oc[4]["value"] == pytest.approx((1000 / 960 - 1) * 100)
    assert len(oc[4]["sources"]) == 2


def test_guard_raises():
    with pytest.raises(T.FutureDataError):
        T.assert_no_future([{"ts": AS_OF + H, "source": {}}], AS_OF, "ts")


def test_empty_data(db):
    t = datetime(2001, 1, 1, tzinfo=timezone.utc)
    assert T.get_candles("NONE", t) == []
    assert T.get_funding_history("NONE", t) == []
    assert T.get_snapshot("NONE", t) is None
    assert T.get_book("NONE", t) is None
    assert T.get_open_interest_series("NONE", t) == []
    assert T.get_news(t, symbol="NONE") == []
    assert T.realized_vol("NONE", t)["value"] is None
    assert all(v["value"] is None for v in T.returns("NONE", t).values())
    assert T.funding_stats("NONE", t)["current"] is None
    assert all(v["value"] is None for v in T.oi_change("NONE", t).values())


def test_stale_and_gapped_features(seeded):
    # funding prints stop well before as_of: no "current" rate from days ago
    later = AS_OF + 30 * H  # newest funding row is AS_OF+19h, 11h old
    fs = T.funding_stats(SYM, later)
    assert fs["current"] is None and fs.get("stale") is True
    # OI: snapshots stop at AS_OF+4h-5m; 4h-ago target at AS_OF+26h has no snapshot within 3h
    assert T.oi_change(SYM, later, (4,))[4]["value"] is None
    # a missing candle: the 4h return must not silently span 5h
    execute("DELETE FROM candles WHERE symbol=:s AND close_time=:c", {"s": SYM, "c": AS_OF - 4 * H})
    r = T.returns(SYM, AS_OF, (1, 4))
    assert r[1]["value"] == pytest.approx((99 / 98 - 1) * 100)
    assert r[4]["value"] is None
    rv = T.realized_vol(SYM, AS_OF, hours=6)
    assert rv["n"] == 5  # 7 candles spanning 8h with one hole -> 5 adjacent-hour pairs, not 6
