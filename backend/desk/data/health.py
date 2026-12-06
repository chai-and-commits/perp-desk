"""Feed health: stale detection and data-gap detection (hourly buckets)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from desk.db import execute, fetch_all, tx

INTERVAL_SECONDS = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1d": 86400}


def refresh_feed_health(stale_after_s: float = 30, rss_stale_after_s: float = 900) -> int:
    """Mark feeds stale when last_msg_at is too old (ws:* use stale_after_s; rss:* are polled every
    5 min so they get rss_stale_after_s). A stale feed that is fresh again returns to ok.
    Returns the number of rows changed."""
    changed = 0
    sql_mark = (
        "UPDATE feed_status SET status='stale', updated_at=now() "
        "WHERE status='ok' AND feed LIKE :pat AND (last_msg_at IS NULL OR last_msg_at < now() - make_interval(secs => :s))")
    sql_revive = (
        "UPDATE feed_status SET status='ok', updated_at=now() "
        "WHERE status='stale' AND feed LIKE :pat AND last_msg_at >= now() - make_interval(secs => :s)")
    with tx() as c:
        for pat, s in (("ws:%", stale_after_s), ("rss:%", rss_stale_after_s)):
            changed += execute(sql_mark, {"pat": pat, "s": s}, conn=c)
            changed += execute(sql_revive, {"pat": pat, "s": s}, conn=c)
    return changed


def _floor(dt: datetime, step_s: int) -> datetime:
    ts = int(dt.timestamp())
    return datetime.fromtimestamp(ts - ts % step_s, tz=timezone.utc)


def _missing_ranges(present: set[datetime], start: datetime, end: datetime, step: timedelta
                    ) -> list[tuple[datetime, datetime]]:
    """Contiguous missing buckets in [start, end) as (gap_start, gap_end_exclusive)."""
    out: list[tuple[datetime, datetime]] = []
    cur, run_start = start, None
    while cur < end:
        if cur not in present:
            run_start = run_start or cur
        elif run_start:
            out.append((run_start, cur))
            run_start = None
        cur += step
    if run_start:
        out.append((run_start, end))
    return out


def _sync_gaps(dataset: str, symbol: str, present: set[datetime], since: datetime, until: datetime,
               step_s: int) -> list[tuple[datetime, datetime]]:
    step = timedelta(seconds=step_s)
    start = _floor(since, step_s)
    if start < since:
        start += step
    gaps = _missing_ranges(present, start, _floor(until, step_s), step)
    with tx() as c:
        for gs, ge in gaps:
            execute("INSERT INTO data_gaps (dataset, symbol, gap_start, gap_end) VALUES (:d,:s,:gs,:ge) "
                    "ON CONFLICT (dataset, symbol, gap_start) DO NOTHING",
                    {"d": dataset, "s": symbol, "gs": gs, "ge": ge}, conn=c)
        # resolve open gaps that no longer contain any missing bucket
        for g in fetch_all("SELECT id, gap_start, gap_end FROM data_gaps WHERE dataset=:d AND symbol=:s "
                           "AND resolved_at IS NULL AND gap_start >= :since", {"d": dataset, "s": symbol, "since": start}, conn=c):
            if not _missing_ranges(present, g["gap_start"], g["gap_end"], step):
                execute("UPDATE data_gaps SET resolved_at=now() WHERE id=:i", {"i": g["id"]}, conn=c)
    return gaps


def detect_candle_gaps(symbol: str, interval: str, since: datetime, until: datetime | None = None
                       ) -> list[tuple[datetime, datetime]]:
    step_s = INTERVAL_SECONDS[interval]
    until = until or datetime.now(timezone.utc)
    rows = fetch_all("SELECT open_time FROM candles WHERE symbol=:s AND interval=:i AND open_time >= :since "
                     "AND open_time <= :until", {"s": symbol, "i": interval, "since": since, "until": until})
    present = {r["open_time"].astimezone(timezone.utc) for r in rows}
    return _sync_gaps(f"candles:{interval}", symbol, present, since, until, step_s)


def detect_funding_gaps(symbol: str, since: datetime, until: datetime | None = None
                        ) -> list[tuple[datetime, datetime]]:
    until = until or datetime.now(timezone.utc)
    rows = fetch_all("SELECT time FROM funding WHERE symbol=:s AND time >= :since AND time <= :until",
                     {"s": symbol, "since": since, "until": until})
    present = {_floor(r["time"].astimezone(timezone.utc), 3600) for r in rows}
    return _sync_gaps("funding", symbol, present, since, until, 3600)


def feed_health() -> dict:
    feeds = fetch_all(
        "SELECT feed, symbol, last_msg_at, status, detail, updated_at, "
        "EXTRACT(EPOCH FROM (now() - last_msg_at)) AS age_s FROM feed_status ORDER BY feed, symbol")
    for f in feeds:
        f["age_s"] = float(f["age_s"]) if f["age_s"] is not None else None
    gaps = fetch_all("SELECT id, dataset, symbol, gap_start, gap_end, detected_at FROM data_gaps "
                     "WHERE resolved_at IS NULL ORDER BY gap_start")
    return {"feeds": feeds, "gaps": gaps}


def run_gap_detection(symbols: list[str], lookback_h: int = 72) -> None:
    since = datetime.now(timezone.utc) - timedelta(hours=lookback_h)
    for s in symbols:
        detect_candle_gaps(s, "1h", since)
        detect_funding_gaps(s, since)
