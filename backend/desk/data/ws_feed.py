"""Hyperliquid WebSocket market-data feed (mainnet public).

Subscribes activeAssetCtx + l2Book + candle(1h) per coin, writes throttled rows, keeps feed_status
fresh, and reconnects with exponential backoff + jitter, resubscribing everything.
Limits respected: 3 coins x 3 subs << 1000 subscriptions; one ping / 30s << 2000 msgs/min.
"""
from __future__ import annotations

import asyncio
import json
import random
import time
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Protocol

from desk.log import get_logger

log = get_logger(__name__)

SNAPSHOT_MIN_INTERVAL_S = 5.0
BOOK_MIN_INTERVAL_S = 10.0
BOOK_DEPTH = 20
PING_INTERVAL_S = 30.0
NO_MSG_TIMEOUT_S = 60.0
MAX_SUBSCRIPTIONS = 1000
CANDLE_INTERVAL = "1h"


def _dt(ms: int | float) -> datetime:
    return datetime.fromtimestamp(float(ms) / 1000.0, tz=timezone.utc)


def _f(v: Any) -> float | None:
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


# ---------------- parsing (pure) ----------------

def build_subscriptions(coins: list[str], interval: str = CANDLE_INTERVAL) -> list[dict]:
    subs: list[dict] = []
    for c in coins:
        subs.append({"type": "activeAssetCtx", "coin": c})
        subs.append({"type": "l2Book", "coin": c})
        subs.append({"type": "candle", "coin": c, "interval": interval})
    if len(subs) > MAX_SUBSCRIPTIONS:
        raise ValueError("too many subscriptions for Hyperliquid WS")
    return subs


def parse_asset_ctx(data: dict, ts: datetime) -> dict | None:
    ctx = data.get("ctx") or {}
    mark = _f(ctx.get("markPx"))
    if not data.get("coin") or mark is None:
        return None
    return {"symbol": data["coin"], "ts": ts, "mark_px": mark, "oracle_px": _f(ctx.get("oraclePx")),
            "mid_px": _f(ctx.get("midPx")), "open_interest": _f(ctx.get("openInterest")),
            "funding_rate": _f(ctx.get("funding")), "day_volume": _f(ctx.get("dayNtlVlm"))}


def parse_l2book(data: dict, ts: datetime, depth: int = BOOK_DEPTH) -> dict | None:
    levels = data.get("levels")
    if not data.get("coin") or not levels or len(levels) != 2:
        return None
    bids = [[l["px"], l["sz"]] for l in levels[0][:depth]]
    asks = [[l["px"], l["sz"]] for l in levels[1][:depth]]
    return {"symbol": data["coin"], "ts": ts, "bids": bids, "asks": asks}


def parse_candle(data: dict) -> dict | None:
    try:
        return {"symbol": data["s"], "interval": data["i"], "open_time": _dt(data["t"]),
                "close_time": _dt(data["T"]), "open": float(data["o"]), "high": float(data["h"]),
                "low": float(data["l"]), "close": float(data["c"]), "volume": float(data["v"])}
    except (KeyError, TypeError, ValueError):
        return None


# ---------------- sinks ----------------

class Sink(Protocol):
    def insert_snapshot(self, row: dict) -> None: ...
    def insert_book(self, row: dict) -> None: ...
    def upsert_candle(self, row: dict) -> None: ...
    def set_status(self, feed: str, symbol: str, status: str, last_msg_at: datetime | None,
                   detail: str | None = None) -> None: ...


class DbSink:
    def insert_snapshot(self, row: dict) -> None:
        from desk.db import execute
        execute(
            "INSERT INTO market_snapshots (symbol, ts, mark_px, oracle_px, mid_px, open_interest, funding_rate, day_volume) "
            "VALUES (:symbol,:ts,:mark_px,:oracle_px,:mid_px,:open_interest,:funding_rate,:day_volume) "
            "ON CONFLICT (symbol, ts) DO NOTHING", row)

    def insert_book(self, row: dict) -> None:
        from desk.db import execute
        execute(
            "INSERT INTO book_snapshots (symbol, ts, bids, asks) "
            "VALUES (:symbol,:ts,CAST(:bids AS JSONB),CAST(:asks AS JSONB)) ON CONFLICT (symbol, ts) DO NOTHING",
            {**row, "bids": json.dumps(row["bids"]), "asks": json.dumps(row["asks"])})

    def upsert_candle(self, row: dict) -> None:
        from desk.db import execute
        execute(
            "INSERT INTO candles (symbol, interval, open_time, close_time, open, high, low, close, volume) "
            "VALUES (:symbol,:interval,:open_time,:close_time,:open,:high,:low,:close,:volume) "
            "ON CONFLICT (symbol, interval, open_time) DO UPDATE SET close_time=EXCLUDED.close_time, "
            "open=EXCLUDED.open, high=EXCLUDED.high, low=EXCLUDED.low, close=EXCLUDED.close, "
            "volume=EXCLUDED.volume, ingested_at=now()", row)

    def set_status(self, feed: str, symbol: str, status: str, last_msg_at: datetime | None,
                   detail: str | None = None) -> None:
        from desk.db import execute
        execute(
            "INSERT INTO feed_status (feed, symbol, last_msg_at, status, detail, updated_at) "
            "VALUES (:f,:s,:t,:st,:d,now()) ON CONFLICT (feed, symbol) DO UPDATE SET "
            "last_msg_at=COALESCE(EXCLUDED.last_msg_at, feed_status.last_msg_at), "
            "status=EXCLUDED.status, detail=EXCLUDED.detail, updated_at=now()",
            {"f": feed, "s": symbol, "t": last_msg_at, "st": status, "d": detail})


# ---------------- client ----------------

class WsFeed:
    def __init__(self, coins: list[str], url: str | None = None, sink: Sink | None = None,
                 connect: Callable[[str], Awaitable[Any]] | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 ping_interval: float = PING_INTERVAL_S, no_msg_timeout: float = NO_MSG_TIMEOUT_S,
                 backoff_base: float = 1.0, backoff_max: float = 60.0,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep):
        if url is None:
            from desk.settings import market_data_urls
            url = market_data_urls()[1]
        self.coins, self.url = coins, url
        self.sink = sink or DbSink()
        self._connect = connect or self._default_connect
        self._clock, self._now, self._sleep = clock, now, sleep
        self.ping_interval, self.no_msg_timeout = ping_interval, no_msg_timeout
        self.backoff_base, self.backoff_max = backoff_base, backoff_max
        self.stop_event = asyncio.Event()
        self._last_snap: dict[str, float] = {}
        self._last_book: dict[str, float] = {}
        self.connects = 0
        self.last_msg_clock: float = 0.0
        self._got_msg = False

    @staticmethod
    async def _default_connect(url: str):
        import websockets
        return await websockets.connect(url, ping_interval=None, max_size=2**22)

    def backoff_delay(self, attempt: int) -> float:
        cap = min(self.backoff_max, self.backoff_base * (2 ** attempt))
        return random.uniform(cap / 2, cap)

    async def _subscribe_all(self, ws) -> None:
        for sub in build_subscriptions(self.coins):
            await ws.send(json.dumps({"method": "subscribe", "subscription": sub}))

    def _mark_all(self, status: str, detail: str | None = None) -> None:
        for c in self.coins:
            for feed in ("ws:activeAssetCtx", "ws:l2Book", "ws:candle"):
                try:
                    self.sink.set_status(feed, c, status, None, detail)
                except Exception as e:  # DB trouble must not kill the feed
                    log.warning("ws.status_failed", error=str(e))

    def handle_message(self, raw: str | bytes) -> None:
        """Parse one message, write throttled rows, update feed_status. Never raises on bad data."""
        try:
            msg = json.loads(raw)
        except (TypeError, ValueError):
            return
        if not isinstance(msg, dict):
            return
        channel, data = msg.get("channel"), msg.get("data")
        if channel not in ("activeAssetCtx", "l2Book", "candle") or not isinstance(data, dict):
            return  # subscriptionResponse, pong, ...
        ts, mono = self._now(), self._clock()
        symbol: str | None = None
        try:
            if channel == "activeAssetCtx":
                row = parse_asset_ctx(data, ts)
                if row:
                    symbol = row["symbol"]
                    if mono - self._last_snap.get(symbol, -1e18) >= SNAPSHOT_MIN_INTERVAL_S:
                        self._last_snap[symbol] = mono
                        self.sink.insert_snapshot(row)
            elif channel == "l2Book":
                row = parse_l2book(data, ts)
                if row:
                    symbol = row["symbol"]
                    if mono - self._last_book.get(symbol, -1e18) >= BOOK_MIN_INTERVAL_S:
                        self._last_book[symbol] = mono
                        self.sink.insert_book(row)
            else:
                row = parse_candle(data)
                if row:
                    symbol = row["symbol"]
                    self.sink.upsert_candle(row)
            if symbol:
                self.sink.set_status(f"ws:{channel}", symbol, "ok", ts)
                self.last_msg_clock = mono
                self._got_msg = True
        except Exception as e:
            log.warning("ws.handle_failed", channel=channel, error=str(e))

    async def _run_connection(self, ws) -> None:
        await self._subscribe_all(ws)
        self.last_msg_clock = self._clock()
        last_ping = self._clock()
        while not self.stop_event.is_set():
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=min(self.ping_interval, 5.0))
                self.handle_message(raw)
            except asyncio.TimeoutError:
                pass
            now = self._clock()
            if now - last_ping >= self.ping_interval:
                await ws.send(json.dumps({"method": "ping"}))
                last_ping = now
            if now - self.last_msg_clock > self.no_msg_timeout:
                raise TimeoutError(f"no message for {self.no_msg_timeout}s")

    async def run(self) -> None:
        attempt = 0
        while not self.stop_event.is_set():
            ws = None
            self._got_msg = False
            try:
                ws = await self._connect(self.url)
                self.connects += 1
                log.info("ws.connected", url=self.url, coins=self.coins)
                await self._run_connection(ws)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("ws.disconnected", error=repr(e))
                self._mark_all("disconnected", repr(e)[:200])
            finally:
                if ws is not None:
                    try:
                        await ws.close()
                    except Exception:
                        pass
            if self.stop_event.is_set():
                break
            if self._got_msg:
                attempt = 0  # healthy session before the drop: start backoff over
            await self._sleep(self.backoff_delay(attempt))
            attempt += 1
        self._mark_all("disconnected", "shutdown")

    def stop(self) -> None:
        self.stop_event.set()
