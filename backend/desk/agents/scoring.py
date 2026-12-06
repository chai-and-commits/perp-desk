"""Score every past PM decision after a fixed horizon, fees and funding included.

Decision time t0 = the run's as_of (a run can be replayed at a past as_of), else intent created_at.
Entry = intent limit_px, else mark at t0 (latest snapshot, else candle close, as of t0).
Exit = close of the latest 1h candle closed at or before t0 + horizon (must be within 1h of it).
notional = pm_notional or notional_usd. Long = buy.
  gross   = notional * (exit/entry - 1) * (+1 long / -1 short)
  fees    = 2 * 0.045% taker * notional
  funding = sum(hourly rate for funding.time in (t0, t0 + horizon]) * notional * (+1 long / -1 short)
  net     = gross - fees - funding
Decisions approve/resize are scored whether or not they executed. Idempotent. No-trade runs get a
lightweight row in no_trade_scores (size of the move avoided).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from desk.db import execute, fetch_all, fetch_one
from desk.log import get_logger

log = get_logger("agents.scoring")
TAKER_FEE = 0.00045


def _price_asof(symbol: str, ts: datetime) -> float | None:
    r = fetch_one("SELECT mark_px FROM market_snapshots WHERE symbol=:s AND ts<=:t ORDER BY ts DESC LIMIT 1",
                  {"s": symbol, "t": ts})
    if r:
        return float(r["mark_px"])
    r = fetch_one("SELECT close FROM candles WHERE symbol=:s AND interval='1h' AND close_time<=:t "
                  "ORDER BY close_time DESC LIMIT 1", {"s": symbol, "t": ts})
    return float(r["close"]) if r else None


def _exit_price(symbol: str, end: datetime) -> float | None:
    r = fetch_one("SELECT close FROM candles WHERE symbol=:s AND interval='1h' AND close_time<=:t "
                  "AND close_time>:lo ORDER BY close_time DESC LIMIT 1",
                  {"s": symbol, "t": end, "lo": end - timedelta(hours=1)})
    return float(r["close"]) if r else None


def compute_pnl(side: str, notional: float, entry: float, exit_: float, funding_rate_sum: float) -> dict:
    sign = 1.0 if side == "buy" else -1.0
    gross = notional * (exit_ / entry - 1) * sign
    fees = 2 * TAKER_FEE * notional
    funding = funding_rate_sum * notional * sign
    return {"gross": gross, "fees": fees, "funding": funding, "net": gross - fees - funding}


def score_decisions(horizon_hours: int = 4, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=horizon_hours)
    scored = skipped = 0
    rows = fetch_all(
        "SELECT i.id, i.symbol, i.side, i.limit_px, i.notional_usd, i.pm_notional, "
        "COALESCE(r.as_of, i.created_at) AS t0 FROM intents i LEFT JOIN runs r ON r.id = i.run_id "
        "WHERE i.pm_decision IN ('approve','resize') AND COALESCE(r.as_of, i.created_at)<=:c "
        "AND NOT EXISTS (SELECT 1 FROM decision_scores d WHERE d.intent_id=i.id) ORDER BY t0", {"c": cutoff})
    for r in rows:
        t0 = r["t0"]
        end = t0 + timedelta(hours=horizon_hours)
        entry = float(r["limit_px"]) if r["limit_px"] else _price_asof(r["symbol"], t0)
        exit_ = _exit_price(r["symbol"], end)
        if not entry or exit_ is None:
            skipped += 1
            continue
        fsum = fetch_one("SELECT COALESCE(SUM(rate),0) AS s FROM funding WHERE symbol=:s AND time>:a AND time<=:b",
                         {"s": r["symbol"], "a": t0, "b": end})["s"]
        notional = float(r["pm_notional"] if r["pm_notional"] is not None else r["notional_usd"])
        p = compute_pnl(r["side"], notional, entry, exit_, float(fsum))
        scored += execute(
            "INSERT INTO decision_scores (intent_id, horizon_hours, entry_px, exit_px, gross_pnl_usd, fees_usd, "
            "funding_usd, net_pnl_usd) VALUES (:i,:h,:e,:x,:g,:f,:fu,:n) ON CONFLICT (intent_id) DO NOTHING",
            {"i": r["id"], "h": horizon_hours, "e": entry, "x": exit_, "g": p["gross"], "f": p["fees"],
             "fu": p["funding"], "n": p["net"]})
    nt = _score_no_trades(horizon_hours, cutoff)
    log.info("scored decisions", scored=scored, skipped=skipped, no_trade=nt)
    return {"scored": scored, "skipped": skipped, "no_trade_scored": nt}


def _score_no_trades(horizon_hours: int, cutoff: datetime) -> int:
    rows = fetch_all(
        "SELECT r.id, r.network, r.symbol, r.as_of FROM runs r WHERE r.status='no_trade' AND r.as_of<=:c "
        "AND NOT EXISTS (SELECT 1 FROM no_trade_scores n WHERE n.run_id=r.id)", {"c": cutoff})
    done = 0
    for r in rows:
        entry = _price_asof(r["symbol"], r["as_of"])
        exit_ = _exit_price(r["symbol"], r["as_of"] + timedelta(hours=horizon_hours))
        if not entry or exit_ is None:
            continue
        ret = (exit_ / entry - 1) * 100
        done += execute(
            "INSERT INTO no_trade_scores (run_id, network, symbol, horizon_hours, entry_px, exit_px, "
            "signed_return_pct, abs_return_pct) VALUES (:r,:n,:s,:h,:e,:x,:sr,:ar) ON CONFLICT (run_id) DO NOTHING",
            {"r": r["id"], "n": r["network"], "s": r["symbol"], "h": horizon_hours, "e": entry, "x": exit_,
             "sr": ret, "ar": abs(ret)})
    return done
