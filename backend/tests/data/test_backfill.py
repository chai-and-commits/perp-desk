"""Backfill + HL REST client tests. HTTP is mocked with httpx.MockTransport (no network)."""
from __future__ import annotations

import json
import random
from datetime import UTC, datetime

import httpx
import pytest

from desk.data.hl_rest import HLRest, HLRestError, TokenBucket

HOUR = 3_600_000
NOW = datetime(2026, 11, 1, 12, 34, 56, tzinfo=UTC)
NOW_MS = int(NOW.timestamp() * 1000)
WS = (NOW_MS - 30 * 86_400_000) // HOUR * HOUR  # window start for --days 30
SYMS = ["TBFA", "TBFB"]  # synthetic symbols so we never touch other tests' rows


class Crash(Exception):
    pass


class FakeHL:
    """Deterministic Hyperliquid /info stand-in: hourly candles and funding (with ms jitter)."""

    def __init__(self, missing_candles=(), missing_funding=(), crash_after=None, fail_first=0,
                 fail_status=429):
        self.missing_candles, self.missing_funding = set(missing_candles), set(missing_funding)
        self.crash_after, self.fail_first, self.fail_status = crash_after, fail_first, fail_status
        self.calls: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.calls.append(body)
        if self.crash_after is not None and len(self.calls) > self.crash_after:
            raise Crash("simulated crash")
        if len(self.calls) <= self.fail_first:
            return httpx.Response(self.fail_status, json={"error": "rate limited"})
        if body["type"] == "candleSnapshot":
            r = body["req"]
            t = -(-r["startTime"] // HOUR) * HOUR
            out = []
            while t <= r["endTime"] and len(out) < 5000:
                if t not in self.missing_candles:
                    px = 100 + (t // HOUR) % 7
                    out.append({"t": t, "T": t + HOUR - 1, "s": r["coin"], "i": r["interval"], "o": str(px),
                                "h": str(px + 1), "l": str(px - 1), "c": str(px), "v": "12.5", "n": 3})
                t += HOUR
            return httpx.Response(200, json=out)
        if body["type"] == "fundingHistory":
            t = -(-(body["startTime"] - 37) // HOUR) * HOUR
            end = body.get("endTime", NOW_MS)
            out = []
            while t + 37 <= end and len(out) < 500:
                if t not in self.missing_funding and t + 37 >= body["startTime"]:
                    out.append({"coin": body["coin"], "fundingRate": "0.0000125", "premium": "0.0001",
                                "time": t + 37})
                t += HOUR
            return httpx.Response(200, json=out)
        return httpx.Response(400, json={"error": "unknown type"})


def make_rest(fake: FakeHL, sleeps: list | None = None) -> HLRest:
    sleeps = sleeps if sleeps is not None else []
    return HLRest("https://hl.test", client=httpx.Client(transport=httpx.MockTransport(fake)),
                  limiter=TokenBucket(10**9), sleep=sleeps.append, rng=random.Random(0))


# ---------------- unit: rate limiter + retries (no DB) ----------------
class FakeClock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def test_token_bucket_blocks_until_refilled():
    clk = FakeClock()
    b = TokenBucket(capacity=1200, per_seconds=60, clock=clk, sleep=clk.sleep)  # 20 tokens/s
    for _ in range(60):  # 60 * 20 = full budget, no waiting
        assert b.acquire(20) == 0
    assert b.acquire(20) == pytest.approx(1.0)  # needs 20 more tokens at 20/s
    b.debit(40)  # extra per-item weight charged after the fact
    assert b.acquire(20) == pytest.approx(3.0)


def test_backoff_on_429_then_success():
    fake, sleeps = FakeHL(fail_first=2), []
    rest = make_rest(fake, sleeps)
    rows = rest.candle_snapshot("BTC", "1h", WS, WS + 3 * HOUR - 1)
    assert len(rows) == 3
    assert len(fake.calls) == 3 and len(sleeps) == 2
    assert all(0 <= s <= 0.5 * 2 ** i for i, s in enumerate(sleeps))  # full jitter, exponential cap


def test_retries_5xx_then_gives_up():
    fake, sleeps = FakeHL(fail_first=99, fail_status=503), []
    rest = make_rest(fake, sleeps)
    rest.max_retries = 3
    with pytest.raises(HLRestError, match="giving up"):
        rest.funding_history("BTC", WS)
    assert len(fake.calls) == 4 and len(sleeps) == 3


def test_4xx_is_not_retried():
    fake = FakeHL()
    with pytest.raises(HLRestError, match="400"):
        make_rest(fake).post_info({"type": "nope"})
    assert len(fake.calls) == 1


# ---------------- DB: idempotency, resumability, gaps ----------------
@pytest.fixture
def clean(db):
    from desk.db import execute

    for t in ("candles", "funding", "data_gaps", "backfill_progress"):
        execute(f"DELETE FROM {t} WHERE symbol = ANY(:s)", {"s": SYMS})
    yield


def run(fake, days=30, page_candles=100):
    from desk.data.backfill import run_backfill

    return run_backfill(SYMS, days=days, interval="1h", rest=make_rest(fake), now=NOW, page_candles=page_candles)


@pytest.mark.db
def test_run_twice_identical_counts(clean):
    r1 = run(FakeHL())
    expected = {"candles:1h": {s: 720 for s in SYMS}, "funding": {s: 721 for s in SYMS},
                "data_gaps_open": {s: 0 for s in SYMS}}
    assert r1.counts == expected
    r2 = run(FakeHL())
    assert r2.counts == expected
    assert all(j["inserted"] == 0 for j in r2.jobs)


@pytest.mark.db
@pytest.mark.parametrize("crash_after", [3, 9, 12])  # mid candles, mid funding, second symbol
def test_resume_after_crash(clean, crash_after):
    from desk.data.backfill import get_cursor

    with pytest.raises(Crash):
        run(FakeHL(crash_after=crash_after))
    cursor = get_cursor("candles:1h", SYMS[0])
    assert cursor is not None and WS < cursor
    fake = FakeHL()
    r = run(fake)
    assert r.counts["candles:1h"] == {s: 720 for s in SYMS}
    assert r.counts["funding"] == {s: 721 for s in SYMS}
    if crash_after == 3:  # resumed from the cursor instead of the window start
        first = next(c for c in fake.calls if c["type"] == "candleSnapshot")
        assert first["req"]["startTime"] == WS + 300 * HOUR == cursor
    # cursors reached the end of the window
    assert get_cursor("candles:1h", SYMS[1]) == NOW_MS // HOUR * HOUR


@pytest.mark.db
def test_gap_detection_and_resolution(clean):
    from desk.db import fetch_all

    missing_c = {WS + 5 * HOUR, WS + 6 * HOUR}
    missing_f = {WS + 10 * HOUR}
    r = run(FakeHL(missing_candles=missing_c, missing_funding=missing_f))
    assert r.counts["candles:1h"][SYMS[0]] == 718
    assert r.counts["funding"][SYMS[0]] == 720
    gaps = fetch_all("SELECT dataset, gap_start, gap_end FROM data_gaps WHERE symbol = :s "
                     "AND resolved_at IS NULL ORDER BY dataset", {"s": SYMS[0]})
    ms = lambda d: int(d.timestamp() * 1000)
    assert [(g["dataset"], ms(g["gap_start"]), ms(g["gap_end"])) for g in gaps] == [
        ("candles:1h", WS + 5 * HOUR, WS + 7 * HOUR), ("funding", WS + 10 * HOUR, WS + 11 * HOUR)]

    # rerun with the same hole: no duplicate gap rows
    run(FakeHL(missing_candles=missing_c, missing_funding=missing_f))
    assert len(fetch_all("SELECT id FROM data_gaps WHERE symbol = :s", {"s": SYMS[0]})) == 2

    # venue now has the data: the gap ranges are re-fetched and the gaps resolved
    r = run(FakeHL())
    assert r.counts["candles:1h"][SYMS[0]] == 720 and r.counts["funding"][SYMS[0]] == 721
    assert r.counts["data_gaps_open"] == {s: 0 for s in SYMS}
    assert len(fetch_all("SELECT id FROM data_gaps WHERE symbol = :s AND resolved_at IS NOT NULL",
                         {"s": SYMS[0]})) == 2


@pytest.mark.db
def test_incomplete_candle_not_stored(clean):
    from desk.db import fetch_one

    run(FakeHL(), days=1)
    row = fetch_one("SELECT max(close_time) AS t FROM candles WHERE symbol = :s", {"s": SYMS[0]})
    assert row["t"] < NOW


@pytest.mark.db
def test_backfill_replaces_partial_ws_candle(clean):
    """A candle the WS feed stored while still open is corrected once backfill sees it closed."""
    from desk.data.backfill import ms_to_dt, refresh_recent
    from desk.db import execute, fetch_one

    run(FakeHL(), days=1)
    last_open = NOW_MS // HOUR * HOUR - HOUR
    # the WS feed upserts the still-open next candle with partial values...
    partial_open = last_open + HOUR
    execute("INSERT INTO candles (symbol, interval, open_time, close_time, open, high, low, close, volume) "
            "VALUES (:s, '1h', :o, :c, 1, 1, 1, 1, 0.1)",
            {"s": SYMS[0], "o": ms_to_dt(partial_open), "c": ms_to_dt(partial_open + HOUR - 1)})
    # ...then the worker restarts; an hour later the history refresh runs
    later = datetime.fromtimestamp((NOW_MS + HOUR) / 1000, tz=UTC)
    jobs = refresh_recent(SYMS, rest=make_rest(FakeHL()), now=later)
    row = fetch_one("SELECT close, volume FROM candles WHERE symbol=:s AND open_time=:o",
                    {"s": SYMS[0], "o": ms_to_dt(partial_open)})
    px = 100 + (partial_open // HOUR) % 7
    assert float(row["close"]) == px and float(row["volume"]) == 12.5
    assert {j["job"] for j in jobs} == {"candles:1h", "funding"}
    # identical rows are not rewritten on a rerun
    assert all(j["inserted"] == 0 for j in refresh_recent(SYMS, rest=make_rest(FakeHL()), now=later))
