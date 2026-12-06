"""Chop score: "we keep getting chopped up when funding is extreme and OI is still climbing".

Computed in code, no LLM. Every input is read with an as-of filter (funding.time <= as_of,
market_snapshots.ts <= as_of, candles.close_time <= as_of), so it never sees later data.

Definition (goes into DECISIONS.md):
  F  funding extremeness = clip(|z| / 3, 0, 1), z = current hourly funding vs trailing 7d mean/std.
     F = 1 also when annualized |funding| (rate * 24 * 365) > 50%.
  O  OI climbing = clip(oi_change_24h_pct / 10, 0, 1); 0 if OI is falling.
  C  choppiness = 1 - |net move| / sum |moves| over the last 24 hourly closes (inverse efficiency ratio).
  score = 100 * F * O * (0.5 + 0.5 * C)
Multiplicative: high only when BOTH funding is extreme AND OI is still climbing.
Label: <33 calm, <66 elevated, else extreme. Crowding direction = sign of funding
(positive funding: longs pay, so longs are crowded).
Missing or stale data yields score None with a reason; nothing is fabricated.
"""
from __future__ import annotations

import math
import statistics
from datetime import datetime, timedelta, timezone
from typing import Any

from desk.db import fetch_all, fetch_one

ANNUALIZED_EXTREME = 0.50
MIN_FUNDING_SAMPLES = 24
MIN_CANDLES = 12
OI_STALE_HOURS = 3


def _clip(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def label_for(score: float) -> str:
    return "calm" if score < 33 else "elevated" if score < 66 else "extreme"


def _none(symbol: str, as_of: datetime, reason: str) -> dict:
    return {"score": None, "label": None, "reason": reason, "components": {},
            "direction_of_crowding": "none", "sources": [], "as_of": as_of.isoformat(), "symbol": symbol}


def _oi_at(symbol: str, ts: datetime) -> dict | None:
    """Latest OI snapshot at or before ts, no older than OI_STALE_HOURS before it."""
    return fetch_one(
        "SELECT id, ts, open_interest FROM market_snapshots WHERE symbol=:s AND ts<=:t AND ts>:lo "
        "AND open_interest IS NOT NULL ORDER BY ts DESC LIMIT 1",
        {"s": symbol, "t": ts, "lo": ts - timedelta(hours=OI_STALE_HOURS)})


def chop_score(symbol: str, as_of: datetime) -> dict[str, Any]:
    if as_of.tzinfo is None:
        as_of = as_of.replace(tzinfo=timezone.utc)
    sources: list[dict] = []

    fund = fetch_all(
        "SELECT time, rate FROM funding WHERE symbol=:s AND time<=:t AND time>:lo ORDER BY time",
        {"s": symbol, "t": as_of, "lo": as_of - timedelta(days=7)})
    if len(fund) < MIN_FUNDING_SAMPLES:
        return _none(symbol, as_of, f"insufficient funding history ({len(fund)} < {MIN_FUNDING_SAMPLES} samples)")
    if as_of - fund[-1]["time"] > timedelta(hours=3):
        return _none(symbol, as_of, "funding data stale")
    rates = [float(r["rate"]) for r in fund]
    cur = rates[-1]
    mean, std = statistics.fmean(rates), statistics.pstdev(rates)
    z = (cur - mean) / std if std > 0 else 0.0
    annualized = cur * 24 * 365
    f = 1.0 if abs(annualized) > ANNUALIZED_EXTREME else _clip(abs(z) / 3)
    sources.append({"table": "funding", "key": f"{symbol}@{fund[-1]['time'].isoformat()}"})

    oi_now = _oi_at(symbol, as_of)
    oi_24 = _oi_at(symbol, as_of - timedelta(hours=24))
    if not oi_now or not oi_24 or float(oi_24["open_interest"]) <= 0:
        return _none(symbol, as_of, "missing open interest snapshots (now or 24h ago)")
    now_oi, oi24 = float(oi_now["open_interest"]), float(oi_24["open_interest"])
    chg24 = (now_oi / oi24 - 1) * 100
    oi_4 = _oi_at(symbol, as_of - timedelta(hours=4))
    chg4 = (now_oi / float(oi_4["open_interest"]) - 1) * 100 if oi_4 and float(oi_4["open_interest"]) > 0 else None
    o = _clip(chg24 / 10) if chg24 > 0 else 0.0
    sources += [{"table": "market_snapshots", "key": oi_now["id"]}, {"table": "market_snapshots", "key": oi_24["id"]}]

    candles = fetch_all(
        "SELECT open_time, close FROM (SELECT open_time, close FROM candles WHERE symbol=:s AND interval='1h' "
        "AND close_time<=:t ORDER BY close_time DESC LIMIT 24) x ORDER BY open_time", {"s": symbol, "t": as_of})
    if len(candles) < MIN_CANDLES:
        return _none(symbol, as_of, f"insufficient 1h candles ({len(candles)} < {MIN_CANDLES})")
    closes = [float(c["close"]) for c in candles]
    moves = [closes[i + 1] - closes[i] for i in range(len(closes) - 1)]
    path = sum(abs(m) for m in moves)
    c = 1 - abs(closes[-1] - closes[0]) / path if path > 0 else 0.0
    rets = [math.log(closes[i + 1] / closes[i]) for i in range(len(closes) - 1) if closes[i] > 0 and closes[i + 1] > 0]
    vol = statistics.pstdev(rets) * math.sqrt(24) if len(rets) > 1 else 0.0
    sources.append({"table": "candles",
                    "key": f"{symbol}:1h@{candles[0]['open_time'].isoformat()}..{candles[-1]['open_time'].isoformat()}"})

    score = round(100 * f * o * (0.5 + 0.5 * c), 2)
    return {
        "score": score, "label": label_for(score), "reason": None,
        "components": {
            "funding_z": round(z, 4), "funding_abs_annualized": round(abs(annualized), 4),
            "oi_change_24h_pct": round(chg24, 4), "oi_change_4h_pct": None if chg4 is None else round(chg4, 4),
            "realized_vol_24h": round(vol, 6), "chop_ratio": round(c, 4),
            "F": round(f, 4), "O": round(o, 4),
        },
        "direction_of_crowding": "long" if cur > 0 else "short" if cur < 0 else "none",
        "sources": sources, "as_of": as_of.isoformat(), "symbol": symbol,
    }
