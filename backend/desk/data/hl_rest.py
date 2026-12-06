"""Hyperliquid public info REST client (POST {market_data_url}/info). No keys needed.

Rate limits (Hyperliquid docs): REST weight budget 1200/min per IP. l2Book/allMids weigh 2, most other
info requests 20; candleSnapshot adds 1 per 60 items returned, fundingHistory 1 per 20 items.
We pay the base weight before sending and debit the per-item extra after the response, from a simple
token bucket. 429, 5xx and transport timeouts are retried with exponential backoff + full jitter.
"""
from __future__ import annotations

import random
import threading
import time
from collections.abc import Callable
from typing import Any

import httpx

from desk.log import get_logger

log = get_logger(__name__)

WEIGHT_BUDGET_PER_MIN = 1200
BASE_WEIGHT = {"l2Book": 2, "allMids": 2, "clearinghouseState": 2, "orderStatus": 2}
DEFAULT_WEIGHT = 20
EXTRA_PER_ITEMS = {"candleSnapshot": 60, "fundingHistory": 20}

MAX_CANDLES_PER_CALL = 5000
FUNDING_PAGE_SIZE = 500

INTERVAL_MS = {
    "1m": 60_000, "3m": 180_000, "5m": 300_000, "15m": 900_000, "30m": 1_800_000,
    "1h": 3_600_000, "2h": 7_200_000, "4h": 14_400_000, "8h": 28_800_000, "12h": 43_200_000,
    "1d": 86_400_000,
}


class TokenBucket:
    """Weight budget: `capacity` tokens, refilled continuously at capacity/60 per second.

    acquire(w) blocks until w tokens are available. debit(w) charges extra weight after the fact and
    may push the balance negative, which makes the next acquire wait it off.
    """

    def __init__(self, capacity: float = WEIGHT_BUDGET_PER_MIN, per_seconds: float = 60.0,
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep):
        self.capacity = float(capacity)
        self.rate = self.capacity / per_seconds
        self.tokens = self.capacity
        self._clock, self._sleep = clock, sleep
        self._last = clock()
        self._lock = threading.Lock()

    def _refill(self) -> None:
        now = self._clock()
        self.tokens = min(self.capacity, self.tokens + (now - self._last) * self.rate)
        self._last = now

    def acquire(self, weight: float) -> float:
        """Take `weight` tokens, sleeping as needed. Returns total seconds slept."""
        weight = min(weight, self.capacity)
        slept = 0.0
        while True:
            with self._lock:
                self._refill()
                if self.tokens >= weight:
                    self.tokens -= weight
                    return slept
                wait = (weight - self.tokens) / self.rate
            self._sleep(wait)
            slept += wait

    def debit(self, weight: float) -> None:
        with self._lock:
            self._refill()
            self.tokens -= weight


class HLRestError(RuntimeError):
    pass


class HLRest:
    def __init__(self, base_url: str | None = None, *, client: httpx.Client | None = None,
                 limiter: TokenBucket | None = None, max_retries: int = 5, backoff_base: float = 0.5,
                 backoff_cap: float = 30.0, timeout: float = 10.0,
                 sleep: Callable[[float], None] = time.sleep, rng: random.Random | None = None):
        if base_url is None:
            from desk.settings import market_data_urls

            base_url = market_data_urls()[0]
        self.base_url = base_url.rstrip("/")
        self.client = client or httpx.Client(timeout=timeout)
        self.limiter = limiter or TokenBucket()
        self.max_retries = max_retries
        self.backoff_base, self.backoff_cap = backoff_base, backoff_cap
        self._sleep = sleep
        self._rng = rng or random.Random()

    def close(self) -> None:
        self.client.close()

    def __enter__(self) -> HLRest:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ---------------- transport ----------------
    def _backoff(self, attempt: int) -> float:
        return self._rng.uniform(0, min(self.backoff_cap, self.backoff_base * (2 ** attempt)))

    def post_info(self, body: dict[str, Any]) -> Any:
        kind = body["type"]
        self.limiter.acquire(BASE_WEIGHT.get(kind, DEFAULT_WEIGHT))
        last_err: str = ""
        for attempt in range(self.max_retries + 1):
            try:
                resp = self.client.post(f"{self.base_url}/info", json=body)
            except (httpx.TimeoutException, httpx.TransportError) as e:
                last_err = f"{type(e).__name__}"
            else:
                if resp.status_code == 429 or resp.status_code >= 500:
                    last_err = f"http {resp.status_code}"
                elif resp.status_code >= 400:
                    raise HLRestError(f"{kind}: http {resp.status_code}: {resp.text[:200]}")
                else:
                    data = resp.json()
                    per = EXTRA_PER_ITEMS.get(kind)
                    if per and isinstance(data, list):
                        self.limiter.debit(len(data) // per)
                    return data
            if attempt == self.max_retries:
                break
            delay = self._backoff(attempt)
            log.warning("hl_rest.retry", kind=kind, attempt=attempt + 1, error=last_err,
                        delay_s=round(delay, 3), network="mainnet")
            self._sleep(delay)
            # a retried request costs weight again
            self.limiter.acquire(BASE_WEIGHT.get(kind, DEFAULT_WEIGHT))
        raise HLRestError(f"{kind}: giving up after {self.max_retries + 1} attempts ({last_err})")

    # ---------------- endpoints ----------------
    def candle_snapshot(self, coin: str, interval: str, start_ms: int, end_ms: int) -> list[dict]:
        """Candles [{t, T, s, i, o, h, l, c, v, n}] with open time in [start_ms, end_ms]. Max ~5000/call."""
        return self.post_info({"type": "candleSnapshot",
                               "req": {"coin": coin, "interval": interval,
                                       "startTime": int(start_ms), "endTime": int(end_ms)}})

    def funding_history(self, coin: str, start_ms: int, end_ms: int | None = None) -> list[dict]:
        """Funding [{coin, fundingRate, premium, time}] from start_ms, pages of ~500."""
        body: dict[str, Any] = {"type": "fundingHistory", "coin": coin, "startTime": int(start_ms)}
        if end_ms is not None:
            body["endTime"] = int(end_ms)
        return self.post_info(body)

    def meta_and_asset_ctxs(self) -> dict[str, dict]:
        """Per coin: szDecimals, maxLeverage, mark/oracle/mid px, OI, funding, day volume."""
        meta, ctxs = self.post_info({"type": "metaAndAssetCtxs"})
        out: dict[str, dict] = {}
        for asset, ctx in zip(meta["universe"], ctxs):
            out[asset["name"]] = {
                "sz_decimals": asset.get("szDecimals"),
                "max_leverage": asset.get("maxLeverage"),
                "mark_px": ctx.get("markPx"),
                "oracle_px": ctx.get("oraclePx"),
                "mid_px": ctx.get("midPx"),
                "open_interest": ctx.get("openInterest"),
                "funding": ctx.get("funding"),
                "premium": ctx.get("premium"),
                "day_volume": ctx.get("dayNtlVlm"),
            }
        return out

    def l2_book(self, coin: str) -> dict:
        """{coin, time, levels: [bids, asks]} with levels as [{px, sz, n}], best first."""
        return self.post_info({"type": "l2Book", "coin": coin})
