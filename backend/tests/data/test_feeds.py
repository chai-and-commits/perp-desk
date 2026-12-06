"""Feed tests: no network. DB tests need Postgres (marked db)."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest

from desk.data import news as news_mod
from desk.data.health import _missing_ranges
from desk.data.ws_feed import WsFeed, build_subscriptions, parse_asset_ctx, parse_candle, parse_l2book

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)


class MemSink:
    def __init__(self):
        self.snaps, self.books, self.candles, self.status = [], [], [], {}

    def insert_snapshot(self, row): self.snaps.append(row)
    def insert_book(self, row): self.books.append(row)
    def upsert_candle(self, row): self.candles.append(row)

    def set_status(self, feed, symbol, status, last_msg_at, detail=None):
        self.status[(feed, symbol)] = (status, last_msg_at, detail)


def ctx_msg(coin="BTC", mark="100.5"):
    return json.dumps({"channel": "activeAssetCtx", "data": {"coin": coin, "ctx": {
        "markPx": mark, "oraclePx": "100.4", "midPx": "100.6", "openInterest": "5", "funding": "0.0000125",
        "dayNtlVlm": "1000"}}})


def book_msg(coin="BTC", n=25):
    lv = lambda p: [{"px": str(p + i), "sz": "1", "n": 1} for i in range(n)]
    return json.dumps({"channel": "l2Book", "data": {"coin": coin, "time": 1, "levels": [lv(90), lv(110)]}})


def candle_msg(coin="BTC", close="101"):
    return json.dumps({"channel": "candle", "data": {"t": 1767225600000, "T": 1767229199999, "s": coin, "i": "1h",
                                                     "o": "100", "c": close, "h": "102", "l": "99", "v": "12.5", "n": 3}})


def make_feed(sink, clock):
    return WsFeed(["BTC"], url="ws://x", sink=sink, clock=lambda: clock[0], now=lambda: T0 + timedelta(seconds=clock[0]))


def test_parse():
    r = parse_asset_ctx(json.loads(ctx_msg())["data"], T0)
    assert r["mark_px"] == 100.5 and r["oracle_px"] == 100.4 and r["open_interest"] == 5 and r["funding_rate"] == 0.0000125
    b = parse_l2book(json.loads(book_msg())["data"], T0)
    assert len(b["bids"]) == 20 and b["bids"][0] == ["90", "1"] and len(b["asks"]) == 20
    c = parse_candle(json.loads(candle_msg())["data"])
    assert c["symbol"] == "BTC" and c["open_time"] == T0 and c["volume"] == 12.5
    assert parse_candle({"s": "BTC"}) is None
    assert len(build_subscriptions(["BTC", "ETH", "SOL"])) == 9


def test_throttling_and_status():
    sink, clock = MemSink(), [0.0]
    f = make_feed(sink, clock)
    for t in (0, 1, 4.9, 5.0, 9, 10):
        clock[0] = t
        f.handle_message(ctx_msg())
        f.handle_message(book_msg())
    assert len(sink.snaps) == 3  # t=0, 5, 10
    assert len(sink.books) == 2  # t=0, 10
    f.handle_message(candle_msg())
    f.handle_message(candle_msg(close="102"))
    assert len(sink.candles) == 2  # candles never throttled (upsert)
    assert sink.status[("ws:activeAssetCtx", "BTC")][0] == "ok"
    assert sink.status[("ws:l2Book", "BTC")][1] is not None
    f.handle_message("not json")
    f.handle_message(json.dumps({"channel": "pong"}))
    f.handle_message(json.dumps({"channel": "activeAssetCtx", "data": {"coin": "BTC", "ctx": {}}}))
    assert len(sink.snaps) == 3


class FakeWs:
    def __init__(self, msgs, fail_after=True):
        self.msgs, self.sent, self.closed, self.fail_after = list(msgs), [], False, fail_after

    async def send(self, s): self.sent.append(json.loads(s))

    async def recv(self):
        if self.msgs:
            return self.msgs.pop(0)
        if self.fail_after:
            raise ConnectionError("dropped")
        await asyncio.sleep(3600)

    async def close(self): self.closed = True


async def test_reconnect_and_resubscribe():
    sink = MemSink()
    sockets = [FakeWs([ctx_msg()]), FakeWs([ctx_msg("BTC", "200")], fail_after=False)]
    sleeps: list[float] = []

    async def connect(url):
        return sockets[len(sleeps) if len(sleeps) < 2 else 1]

    async def sleep(d):
        sleeps.append(d)

    f = WsFeed(["BTC", "ETH"], url="ws://x", sink=sink, connect=connect, sleep=sleep,
               backoff_base=2.0, ping_interval=0.05)

    async def stopper():
        for _ in range(200):
            if len(sink.snaps) >= 2:
                break
            await asyncio.sleep(0.01)
        f.stop()

    await asyncio.wait_for(asyncio.gather(f.run(), stopper()), timeout=10)
    assert f.connects == 2
    assert len(sleeps) == 1 and 1.0 <= sleeps[0] <= 2.0  # jittered backoff after first drop
    for ws in sockets:
        subs = [m["subscription"] for m in ws.sent if m.get("method") == "subscribe"]
        assert subs == build_subscriptions(["BTC", "ETH"])  # all resubscribed
        assert ws.closed
    assert any(m == {"method": "ping"} for m in sockets[1].sent)
    assert sink.status[("ws:activeAssetCtx", "BTC")][0] == "disconnected"  # final shutdown state


async def test_no_message_timeout_triggers_reconnect():
    sink, clock = MemSink(), [0.0]
    sockets = [FakeWs([], fail_after=False), FakeWs([], fail_after=False)]
    n = [0]

    async def connect(url):
        n[0] += 1
        return sockets[min(n[0] - 1, 1)]

    async def sleep(d):
        f.stop()

    class W(WsFeed):
        pass

    f = WsFeed(["BTC"], url="ws://x", sink=sink, connect=connect, sleep=sleep, clock=lambda: clock[0],
               ping_interval=0.01, no_msg_timeout=60)

    async def tick():
        while not f.stop_event.is_set():
            clock[0] += 100
            await asyncio.sleep(0.01)

    await asyncio.wait_for(asyncio.gather(f.run(), tick()), timeout=10)
    assert n[0] == 1 and sink.status[("ws:l2Book", "BTC")][0] == "disconnected"


def test_missing_ranges():
    h = timedelta(hours=1)
    present = {T0, T0 + h, T0 + 4 * h}
    assert _missing_ranges(present, T0, T0 + 6 * h, h) == [(T0 + 2 * h, T0 + 4 * h), (T0 + 5 * h, T0 + 6 * h)]
    assert _missing_ranges(present, T0, T0 + 2 * h, h) == []


# ---------------- RSS ----------------
RSS = """<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>
<item><title>Bitcoin jumps as Ether lags</title><link>https://x/1</link><guid>g1</guid>
<pubDate>Mon, 05 Jan 2026 10:00:00 +0000</pubDate><description>BTC up</description></item>
<item><title>Solana outage</title><link>https://x/2</link><guid>g2</guid><pubDate>Mon, 05 Jan 2026 11:00:00 GMT</pubDate></item>
<item><title>No date item</title><link>https://x/3</link><guid>g3</guid></item>
<item><title>Dogecoin news</title><link>https://x/4</link><guid>g4</guid><pubDate>Mon, 05 Jan 2026 12:00:00 GMT</pubDate></item>
</channel></rss>"""


def test_rss_parse():
    rows = news_mod.parse_feed("coindesk", RSS)
    assert [r["guid"] for r in rows] == ["coindesk:g1", "coindesk:g2", "coindesk:g4"]  # undated skipped
    assert rows[0]["symbols"] == ["BTC", "ETH"] and rows[1]["symbols"] == ["SOL"] and rows[2]["symbols"] == []
    assert rows[0]["published_at"] == datetime(2026, 1, 5, 10, tzinfo=timezone.utc)
    assert news_mod.tag_symbols("Ethereum ETF; SOLID news") == ["ETH"]


# ---------------- DB ----------------
@pytest.mark.db
def test_news_dedupe(db):
    from desk.db import execute, fetch_one
    execute("DELETE FROM news WHERE source='coindesk_t'")
    rows = news_mod.parse_feed("coindesk_t", RSS)
    assert news_mod.store_news(rows) == 3
    assert news_mod.store_news(rows) == 0
    assert fetch_one("SELECT count(*) AS n FROM news WHERE source='coindesk_t'")["n"] == 3
    execute("DELETE FROM news WHERE source='coindesk_t'")


@pytest.mark.db
def test_db_sink_rows_and_upsert(db):
    from desk.data.ws_feed import DbSink
    from desk.db import execute, fetch_one
    sym = "TSTFEED"
    for t in ("market_snapshots", "book_snapshots"):
        execute(f"DELETE FROM {t} WHERE symbol=:s", {"s": sym})
    execute("DELETE FROM candles WHERE symbol=:s", {"s": sym})
    s = DbSink()
    s.insert_snapshot(parse_asset_ctx(json.loads(ctx_msg(sym))["data"], T0))
    s.insert_book(parse_l2book(json.loads(book_msg(sym))["data"], T0))
    c = parse_candle(json.loads(candle_msg(sym))["data"])
    s.upsert_candle(c)
    s.upsert_candle({**c, "close": 150.0, "high": 160.0})
    assert fetch_one("SELECT mark_px FROM market_snapshots WHERE symbol=:s", {"s": sym})["mark_px"] == 100.5
    assert len(fetch_one("SELECT bids FROM book_snapshots WHERE symbol=:s", {"s": sym})["bids"]) == 20
    r = fetch_one("SELECT count(*) OVER () AS n, close, high FROM candles WHERE symbol=:s", {"s": sym})
    assert r["n"] == 1 and r["close"] == 150 and r["high"] == 160
    for t in ("market_snapshots", "book_snapshots", "candles"):
        execute(f"DELETE FROM {t} WHERE symbol=:s", {"s": sym})


@pytest.mark.db
def test_stale_detection_and_health(db):
    from desk.data.health import feed_health, refresh_feed_health
    from desk.data.ws_feed import DbSink
    from desk.db import execute, fetch_one
    execute("DELETE FROM feed_status WHERE symbol IN ('T1','T2')")
    now = datetime.now(timezone.utc)
    s = DbSink()
    s.set_status("ws:activeAssetCtx", "T1", "ok", now - timedelta(seconds=120))
    s.set_status("ws:activeAssetCtx", "T2", "ok", now)
    s.set_status("rss:testsrc", "T1", "ok", now - timedelta(seconds=120))  # rss tolerates 15 min
    refresh_feed_health(stale_after_s=30)
    st = lambda f, sy: fetch_one("SELECT status FROM feed_status WHERE feed=:f AND symbol=:s", {"f": f, "s": sy})["status"]
    assert st("ws:activeAssetCtx", "T1") == "stale"
    assert st("ws:activeAssetCtx", "T2") == "ok"
    assert st("rss:testsrc", "T1") == "ok"
    s.set_status("ws:activeAssetCtx", "T1", "ok", now)
    h = feed_health()
    t1 = [f for f in h["feeds"] if f["symbol"] == "T1" and f["feed"] == "ws:activeAssetCtx"][0]
    assert t1["age_s"] is not None and t1["age_s"] < 5
    execute("DELETE FROM feed_status WHERE symbol IN ('T1','T2')")


@pytest.mark.db
def test_candle_gap_detection_and_resolution(db):
    from desk.data.health import detect_candle_gaps, feed_health
    from desk.data.ws_feed import DbSink
    from desk.db import execute, fetch_all
    sym = "GAPT"
    execute("DELETE FROM candles WHERE symbol=:s", {"s": sym})
    execute("DELETE FROM data_gaps WHERE symbol=:s", {"s": sym})
    h = timedelta(hours=1)
    sink = DbSink()

    def put(i):
        t = T0 + i * h
        sink.upsert_candle({"symbol": sym, "interval": "1h", "open_time": t, "close_time": t + h, "open": 1.0,
                            "high": 1.0, "low": 1.0, "close": 1.0, "volume": 1.0})

    for i in (0, 1, 4, 5):
        put(i)
    until = T0 + 6 * h
    assert detect_candle_gaps(sym, "1h", T0, until) == [(T0 + 2 * h, T0 + 4 * h)]
    detect_candle_gaps(sym, "1h", T0, until)  # idempotent (ON CONFLICT DO NOTHING)
    gaps = fetch_all("SELECT * FROM data_gaps WHERE symbol=:s", {"s": sym})
    assert len(gaps) == 1 and gaps[0]["resolved_at"] is None and gaps[0]["dataset"] == "candles:1h"
    put(2); put(3)
    assert detect_candle_gaps(sym, "1h", T0, until) == []
    gaps = fetch_all("SELECT * FROM data_gaps WHERE symbol=:s", {"s": sym})
    assert gaps[0]["resolved_at"] is not None
    assert not [g for g in feed_health()["gaps"] if g["symbol"] == sym]
    execute("DELETE FROM candles WHERE symbol=:s", {"s": sym})
    execute("DELETE FROM data_gaps WHERE symbol=:s", {"s": sym})


@pytest.mark.db
def test_funding_gap_detection(db):
    from desk.data.health import detect_funding_gaps
    from desk.db import execute
    sym, h = "FGAPT", timedelta(hours=1)
    execute("DELETE FROM funding WHERE symbol=:s", {"s": sym})
    execute("DELETE FROM data_gaps WHERE symbol=:s", {"s": sym})
    for i in (0, 2, 3):
        execute("INSERT INTO funding (symbol, time, rate) VALUES (:s,:t,0.0001)",
                {"s": sym, "t": T0 + i * h + timedelta(milliseconds=7)})
    assert detect_funding_gaps(sym, T0, T0 + 4 * h) == [(T0 + h, T0 + 2 * h)]
    execute("DELETE FROM funding WHERE symbol=:s", {"s": sym})
    execute("DELETE FROM data_gaps WHERE symbol=:s", {"s": sym})
