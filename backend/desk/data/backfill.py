"""C1 historical backfill: candles + funding from Hyperliquid mainnet (public) into Postgres.

Guarantees
- Idempotent: rows go in with INSERT ... ON CONFLICT on the natural keys, so a rerun of the
  same window yields identical row counts. Funding conflicts are ignored; a candle conflict updates the
  row only when its values differ (fixes a partial candle the WS feed stored before the hour closed).
- Resumable: each page is inserted and backfill_progress.cursor_ts advanced in ONE transaction, so a
  crash loses at most the page in flight. A rerun resumes from the cursor when the stored data already
  covers the head of the requested window; otherwise (first run, or a wider --days) it starts at the
  window start. Either way pages overlap safely thanks to ON CONFLICT.
- Only closed candles are written here (close time < now).
- After backfill, gap detection compares stored rows to the expected cadence and writes data_gaps
  rows; previously open gaps that are now filled get resolved_at set.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import text

from desk.data.hl_rest import FUNDING_PAGE_SIZE, INTERVAL_MS, HLRest
from desk.db import fetch_all, fetch_one, tx
from desk.log import get_logger

log = get_logger(__name__)

HOUR_MS = 3_600_000
FUNDING_JOB = "funding"
DEFAULT_PAGE_CANDLES = 500


def candles_job(interval: str) -> str:
    return f"candles:{interval}"


def ms_to_dt(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, tz=UTC)


def dt_to_ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def _floor(ms: int, step: int) -> int:
    return (ms // step) * step


def get_cursor(job: str, symbol: str) -> int | None:
    row = fetch_one("SELECT cursor_ts FROM backfill_progress WHERE job = :j AND symbol = :s",
                    {"j": job, "s": symbol})
    return dt_to_ms(row["cursor_ts"]) if row else None


def _set_cursor(conn, job: str, symbol: str, cursor_ms: int) -> None:
    conn.execute(text(
        "INSERT INTO backfill_progress (job, symbol, cursor_ts, updated_at) VALUES (:j, :s, :c, now()) "
        "ON CONFLICT (job, symbol) DO UPDATE SET cursor_ts = EXCLUDED.cursor_ts, updated_at = now()"
    ), {"j": job, "s": symbol, "c": ms_to_dt(cursor_ms)})


def _start_ms(job: str, symbol: str, window_start: int, earliest_stored: int | None, step: int) -> int:
    """Resume from the cursor only if stored data already reaches back to the window start."""
    cursor = get_cursor(job, symbol)
    if cursor is None or earliest_stored is None or earliest_stored > window_start + step:
        return window_start
    return max(window_start, cursor)


# ---------------- candles ----------------
def _insert_candles(conn, symbol: str, interval: str, raw: list[dict], lo: int, hi: int, now_ms: int) -> int:
    rows = [
        {"sym": symbol, "i": interval, "ot": ms_to_dt(int(c["t"])), "ct": ms_to_dt(int(c["T"])),
         "o": c["o"], "h": c["h"], "l": c["l"], "c": c["c"], "v": c["v"]}
        for c in raw
        if lo <= int(c["t"]) < hi and int(c["T"]) < now_ms
    ]
    if not rows:
        return 0
    return conn.execute(text(
        "INSERT INTO candles (symbol, interval, open_time, close_time, open, high, low, close, volume) "
        "VALUES (:sym, :i, :ot, :ct, :o, :h, :l, :c, :v) "
        # Only closed candles reach here. A row the WS feed stored while the candle was still open
        # (partial high/low/close) is overwritten with the final REST values; identical rows are left alone.
        "ON CONFLICT (symbol, interval, open_time) DO UPDATE SET close_time = EXCLUDED.close_time, "
        "open = EXCLUDED.open, high = EXCLUDED.high, low = EXCLUDED.low, close = EXCLUDED.close, "
        "volume = EXCLUDED.volume "
        "WHERE (candles.close_time, candles.open, candles.high, candles.low, candles.close, candles.volume) "
        "IS DISTINCT FROM (EXCLUDED.close_time, EXCLUDED.open, EXCLUDED.high, EXCLUDED.low, EXCLUDED.close, "
        "EXCLUDED.volume)"
    ), rows).rowcount


def _insert_funding(conn, symbol: str, recs: list[dict]) -> int:
    if not recs:
        return 0
    rows = [{"sym": symbol, "t": ms_to_dt(int(r["time"])), "r": r["fundingRate"], "p": r.get("premium")}
            for r in recs]
    return conn.execute(text(
        "INSERT INTO funding (symbol, time, rate, premium) VALUES (:sym, :t, :r, :p) "
        "ON CONFLICT (symbol, time) DO NOTHING"
    ), rows).rowcount


def backfill_candles(rest: HLRest, symbol: str, interval: str, days: float, now_ms: int,
                     page_candles: int = DEFAULT_PAGE_CANDLES) -> dict:
    step = INTERVAL_MS[interval]
    page_candles = max(1, min(page_candles, 5000))
    job = candles_job(interval)
    window_start = _floor(now_ms - int(days * 86_400_000), step)
    end = _floor(now_ms, step)  # candles opening before this are closed
    earliest = fetch_one("SELECT min(open_time) AS t FROM candles WHERE symbol = :s AND interval = :i",
                         {"s": symbol, "i": interval})["t"]
    start = _start_ms(job, symbol, window_start, dt_to_ms(earliest) if earliest else None, step)
    pages = inserted = 0
    s = start
    while s < end:
        page_end = min(s + page_candles * step, end)
        raw = rest.candle_snapshot(symbol, interval, s, page_end - 1)
        with tx() as conn:
            inserted += _insert_candles(conn, symbol, interval, raw, s, page_end, now_ms)
            _set_cursor(conn, job, symbol, page_end)
        pages += 1
        s = page_end
    log.info("backfill.candles", symbol=symbol, interval=interval, start=ms_to_dt(start).isoformat(),
             pages=pages, inserted=inserted, network="mainnet")
    return {"job": job, "symbol": symbol, "pages": pages, "inserted": inserted,
            "window_start": window_start, "end": end}


# ---------------- funding ----------------
def backfill_funding(rest: HLRest, symbol: str, days: float, now_ms: int) -> dict:
    window_start = _floor(now_ms - int(days * 86_400_000), HOUR_MS)
    earliest = fetch_one("SELECT min(time) AS t FROM funding WHERE symbol = :s", {"s": symbol})["t"]
    start = _start_ms(FUNDING_JOB, symbol, window_start, dt_to_ms(earliest) if earliest else None, HOUR_MS)
    pages = inserted = 0
    s = start
    while s < now_ms:
        raw = rest.funding_history(symbol, s, now_ms)
        recs = [r for r in raw if s <= int(r["time"]) < now_ms]
        if not recs:
            break
        last = max(int(r["time"]) for r in recs)
        with tx() as conn:
            inserted += _insert_funding(conn, symbol, recs)
            _set_cursor(conn, FUNDING_JOB, symbol, last + 1)
        pages += 1
        s = last + 1
        if len(raw) < FUNDING_PAGE_SIZE and last >= now_ms - HOUR_MS:
            break  # short page reaching the present: done, skip the empty trailing call
    log.info("backfill.funding", symbol=symbol, start=ms_to_dt(start).isoformat(), pages=pages,
             inserted=inserted, network="mainnet")
    return {"job": FUNDING_JOB, "symbol": symbol, "pages": pages, "inserted": inserted,
            "window_start": window_start, "end": _floor(now_ms, HOUR_MS)}


# ---------------- gap detection ----------------
_DATASETS = {
    # dataset -> (table, ts column, extra filter)
    "candles": ("candles", "open_time", "AND interval = :interval"),
    "funding": ("funding", "time", ""),
}


def detect_gaps(dataset: str, symbol: str, start_ms: int, end_ms: int, step_ms: int = HOUR_MS) -> dict:
    """Find missing buckets of `step_ms` in [start_ms, end_ms) and sync data_gaps.

    dataset is 'funding' or 'candles:<interval>'. Funding timestamps carry ms jitter, so rows are
    bucketed by flooring to the step. Returns {"missing": n_buckets, "opened": n, "resolved": n}.
    """
    kind, _, interval = dataset.partition(":")
    table, col, extra = _DATASETS[kind]
    step_s = step_ms / 1000
    missing_rows = fetch_all(
        f"""
        WITH expected AS (
            SELECT generate_series(CAST(:start AS timestamptz), CAST(:end AS timestamptz) - make_interval(secs => :step),
                                   make_interval(secs => :step)) AS b
        ), have AS (
            SELECT DISTINCT to_timestamp(floor(extract(epoch FROM {col}) / :step) * :step) AS b
            FROM {table} WHERE symbol = :sym {extra} AND {col} >= :start AND {col} < :end
        )
        SELECT e.b FROM expected e LEFT JOIN have h ON h.b = e.b WHERE h.b IS NULL ORDER BY e.b
        """,
        {"start": ms_to_dt(start_ms), "end": ms_to_dt(end_ms), "step": step_s, "sym": symbol,
         "interval": interval},
    )
    missing = [dt_to_ms(r["b"]) for r in missing_rows]
    islands: list[tuple[int, int]] = []  # [gap_start, gap_end) in ms
    for b in missing:
        if islands and islands[-1][1] == b:
            islands[-1] = (islands[-1][0], b + step_ms)
        else:
            islands.append((b, b + step_ms))

    opened = resolved = 0
    with tx() as conn:
        for gs, ge in islands:
            opened += conn.execute(text(
                "INSERT INTO data_gaps (dataset, symbol, gap_start, gap_end) VALUES (:d, :s, :gs, :ge) "
                "ON CONFLICT (dataset, symbol, gap_start) DO NOTHING"
            ), {"d": dataset, "s": symbol, "gs": ms_to_dt(gs), "ge": ms_to_dt(ge)}).rowcount
        open_gaps = conn.execute(text(
            "SELECT id, gap_start, gap_end FROM data_gaps WHERE dataset = :d AND symbol = :s "
            "AND resolved_at IS NULL AND gap_start >= :start AND gap_end <= :end"
        ), {"d": dataset, "s": symbol, "start": ms_to_dt(start_ms), "end": ms_to_dt(end_ms)}).all()
        for gid, gs, ge in open_gaps:
            lo, hi = dt_to_ms(gs), dt_to_ms(ge)
            if not any(lo <= b < hi for b in missing):
                resolved += conn.execute(text("UPDATE data_gaps SET resolved_at = now() WHERE id = :id"),
                                         {"id": gid}).rowcount
    if islands:
        log.warning("backfill.gaps", dataset=dataset, symbol=symbol, missing=len(missing),
                    islands=len(islands), network="mainnet")
    return {"missing": len(missing), "opened": opened, "resolved": resolved}


def refill_open_gaps(rest: HLRest, symbol: str, interval: str, days: float, now_ms: int) -> int:
    """Re-fetch ranges of open data_gaps inside the window (the cursor alone would skip them).

    Does not move cursors. Returns rows inserted; detect_gaps() then resolves what got filled.
    """
    step = INTERVAL_MS[interval]
    window_start = _floor(now_ms - int(days * 86_400_000), min(step, HOUR_MS))
    inserted = 0
    gaps = fetch_all(
        "SELECT dataset, gap_start, gap_end FROM data_gaps WHERE symbol = :s AND resolved_at IS NULL "
        "AND dataset IN (:c, :f) AND gap_end > :ws ORDER BY gap_start",
        {"s": symbol, "c": candles_job(interval), "f": FUNDING_JOB, "ws": ms_to_dt(window_start)})
    for g in gaps:
        lo, hi = max(dt_to_ms(g["gap_start"]), window_start), dt_to_ms(g["gap_end"])
        if g["dataset"] == FUNDING_JOB:
            s = lo
            while s < hi:
                recs = [r for r in rest.funding_history(symbol, s, hi - 1) if s <= int(r["time"]) < hi]
                if not recs:
                    break
                with tx() as conn:
                    inserted += _insert_funding(conn, symbol, recs)
                s = max(int(r["time"]) for r in recs) + 1
        else:
            s = lo
            while s < hi:
                page_end = min(s + 5000 * step, hi)
                raw = rest.candle_snapshot(symbol, interval, s, page_end - 1)
                with tx() as conn:
                    inserted += _insert_candles(conn, symbol, interval, raw, s, page_end, now_ms)
                s = page_end
    return inserted


# ---------------- orchestration ----------------
@dataclass
class BackfillResult:
    jobs: list[dict] = field(default_factory=list)
    gaps: dict[str, dict] = field(default_factory=dict)
    counts: dict[str, dict[str, int]] = field(default_factory=dict)


def row_counts(symbols: Iterable[str], interval: str = "1h") -> dict[str, dict[str, int]]:
    syms = list(symbols)
    out: dict[str, dict[str, int]] = {
        candles_job(interval): {s: 0 for s in syms}, FUNDING_JOB: {s: 0 for s in syms},
        "data_gaps_open": {s: 0 for s in syms},
    }
    for r in fetch_all("SELECT symbol, count(*) AS n FROM candles WHERE interval = :i AND symbol = ANY(:s) "
                       "GROUP BY symbol", {"i": interval, "s": syms}):
        out[candles_job(interval)][r["symbol"]] = r["n"]
    for r in fetch_all("SELECT symbol, count(*) AS n FROM funding WHERE symbol = ANY(:s) GROUP BY symbol",
                       {"s": syms}):
        out[FUNDING_JOB][r["symbol"]] = r["n"]
    for r in fetch_all("SELECT symbol, count(*) AS n FROM data_gaps WHERE resolved_at IS NULL "
                       "AND symbol = ANY(:s) AND dataset IN (:c, 'funding') GROUP BY symbol",
                       {"s": syms, "c": candles_job(interval)}):
        out["data_gaps_open"][r["symbol"]] = r["n"]
    return out


def refresh_recent(symbols: Iterable[str], interval: str = "1h", *, rest: HLRest | None = None,
                   now: datetime | None = None) -> list[dict]:
    """Worker task: pull newly closed candles and new funding prints for the last day.

    Resumes from the stored cursors, so a normal tick fetches only the latest hour. Closed candles replace
    any partial row the WS feed left behind.
    """
    now_ms = dt_to_ms(now or datetime.now(UTC))
    own = rest is None
    rest = rest or HLRest()
    out: list[dict] = []
    try:
        for sym in symbols:
            out.append(backfill_candles(rest, sym, interval, 1, now_ms))
            out.append(backfill_funding(rest, sym, 1, now_ms))
    finally:
        if own:
            rest.close()
    return out


def run_backfill(symbols: Iterable[str], days: float = 30, interval: str = "1h", *,
                 rest: HLRest | None = None, now: datetime | None = None,
                 page_candles: int = DEFAULT_PAGE_CANDLES) -> BackfillResult:
    """Backfill candles + funding for each symbol, then detect gaps. Safe to rerun at any time."""
    if interval not in INTERVAL_MS:
        raise ValueError(f"unsupported interval {interval!r}")
    now_ms = dt_to_ms(now or datetime.now(UTC))
    own = rest is None
    rest = rest or HLRest()
    res = BackfillResult()
    syms = list(symbols)
    try:
        for sym in syms:
            refilled = refill_open_gaps(rest, sym, interval, days, now_ms)
            c = backfill_candles(rest, sym, interval, days, now_ms, page_candles=page_candles)
            f = backfill_funding(rest, sym, days, now_ms)
            c["refilled"] = f["refilled"] = refilled
            res.jobs += [c, f]
            res.gaps[f"{c['job']}:{sym}"] = detect_gaps(c["job"], sym, c["window_start"], c["end"],
                                                         INTERVAL_MS[interval])
            res.gaps[f"funding:{sym}"] = detect_gaps(FUNDING_JOB, sym, f["window_start"], f["end"], HOUR_MS)
    finally:
        if own:
            rest.close()
    res.counts = row_counts(syms, interval)
    return res
