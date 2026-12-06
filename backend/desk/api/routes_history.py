"""Audit log, latency and cost metrics."""
from __future__ import annotations

import math

from fastapi import APIRouter, Query

from desk.api.deps import jsonable, network
from desk.db import fetch_all

router = APIRouter(prefix="/api", tags=["history"])

# Lower edges of latency histogram buckets (ms); the last bucket is open-ended.
LATENCY_BUCKETS_MS = [0, 50, 100, 200, 500, 1000, 2000, 5000]


@router.get("/audit")
def audit_log(limit: int = Query(default=200, ge=1, le=2000), action: str | None = None) -> list[dict]:
    sql = "SELECT * FROM audit_log WHERE network = :n"
    params: dict = {"n": network(), "lim": limit}
    if action:
        sql += " AND action = :a"
        params["a"] = action
    return jsonable(fetch_all(sql + " ORDER BY id DESC LIMIT :lim", params))


def percentile(values: list[float], q: float) -> float | None:
    """Linear-interpolated percentile (same as numpy's default), q in [0, 100]."""
    if not values:
        return None
    xs = sorted(values)
    pos = (len(xs) - 1) * q / 100.0
    lo, hi = math.floor(pos), math.ceil(pos)
    return float(xs[lo] + (xs[hi] - xs[lo]) * (pos - lo))


def histogram(values: list[float], edges: list[int] = LATENCY_BUCKETS_MS) -> list[dict]:
    counts = [0] * len(edges)
    for v in values:
        idx = 0
        for i, e in enumerate(edges):
            if v >= e:
                idx = i
        counts[idx] += 1
    return [{"bucket_ms": e, "count": c} for e, c in zip(edges, counts)]


def latency_stats(values: list[float]) -> dict:
    return {"p50_ms": percentile(values, 50), "p95_ms": percentile(values, 95), "count": len(values),
            "histogram": histogram(values)}


@router.get("/metrics/latency")
def latency() -> dict:
    net = network()
    rows = fetch_all("SELECT latency_ms FROM orders WHERE network = :n AND latency_ms IS NOT NULL", {"n": net})
    return {"network": net, **latency_stats([float(r["latency_ms"]) for r in rows])}


@router.get("/metrics/costs")
def costs(limit: int = Query(default=500, ge=1, le=5000)) -> dict:
    net = network()
    rows = jsonable(fetch_all(
        "SELECT id AS run_id, symbol, model_profile, status, cost_usd, tokens_in, tokens_out, started_at, "
        "EXTRACT(EPOCH FROM (finished_at - started_at)) AS duration_s "
        "FROM runs WHERE network = :n ORDER BY started_at DESC LIMIT :lim", {"n": net, "lim": limit}))
    totals = {
        "runs": len(rows),
        "cost_usd": round(sum(r["cost_usd"] or 0 for r in rows), 6),
        "tokens_in": sum(r["tokens_in"] or 0 for r in rows),
        "tokens_out": sum(r["tokens_out"] or 0 for r in rows),
    }
    return {"network": net, "runs": rows, "totals": totals}
