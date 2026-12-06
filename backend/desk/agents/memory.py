"""PM memory: recent scored decisions for a symbol, as-of safe.

Decision time t0 = the run's as_of (runs can replay a past as_of), else intent created_at.
A score is visible only once its horizon end (t0 + horizon_hours) <= as_of; before that the
decision shows as `pending` with no P&L. Summary covers scored decisions only; avg_net_pnl_when_chop_extreme
is how the PM learns whether the chop hunch holds.
Returns {"decisions": [...newest first, at most n], "summary": {...}}.
"""
from __future__ import annotations

from datetime import datetime

from desk.db import fetch_all

_T0 = "COALESCE(r.as_of, i.created_at)"
_VISIBLE = f"(d.intent_id IS NOT NULL AND {_T0} + d.horizon_hours * interval '1 hour' <= :t)"


def pm_memory(symbol: str, as_of: datetime, n: int = 10, network: str | None = None) -> dict:
    rows = fetch_all(
        f"SELECT i.id AS intent_id, i.run_id, {_T0} AS created_at, i.symbol, i.side, "
        "COALESCE(i.pm_notional, i.notional_usd) AS notional, i.pm_decision, "
        "r.chop_score->>'label' AS chop_label, "
        f"CASE WHEN {_VISIBLE} THEN d.net_pnl_usd END AS net_pnl_usd, "
        f"CASE WHEN {_VISIBLE} THEN d.gross_pnl_usd END AS gross, "
        f"CASE WHEN {_VISIBLE} THEN d.fees_usd END AS fees, "
        f"CASE WHEN {_VISIBLE} THEN d.funding_usd END AS funding "
        "FROM intents i LEFT JOIN decision_scores d ON d.intent_id=i.id LEFT JOIN runs r ON r.id=i.run_id "
        f"WHERE i.symbol=:s AND {_T0}<:t AND i.pm_decision IN ('approve','resize') "
        f"AND (CAST(:net AS TEXT) IS NULL OR i.network=:net) ORDER BY {_T0} DESC",
        {"s": symbol, "t": as_of, "net": network})

    def f(v):
        return None if v is None else float(v)

    out = []
    for r in rows:
        pnl = f(r["net_pnl_usd"])
        out.append({
            "intent_id": str(r["intent_id"]), "run_id": str(r["run_id"]) if r["run_id"] else None,
            "created_at": r["created_at"].isoformat(), "symbol": r["symbol"], "side": r["side"],
            "notional": float(r["notional"]), "pm_decision": r["pm_decision"],
            "chop_label": r["chop_label"] or "unknown", "net_pnl_usd": pnl,
            "gross": f(r["gross"]), "fees": f(r["fees"]), "funding": f(r["funding"]),
            "outcome": "pending" if pnl is None else "win" if pnl > 0 else "loss",
        })
    scored = [x for x in out if x["outcome"] != "pending"]
    extreme = [x["net_pnl_usd"] for x in scored if x["chop_label"] == "extreme"]
    summary = {
        "count": len(scored),
        "win_rate": sum(x["outcome"] == "win" for x in scored) / len(scored) if scored else None,
        "total_net_pnl": sum(x["net_pnl_usd"] for x in scored),
        "avg_net_pnl_when_chop_extreme": sum(extreme) / len(extreme) if extreme else None,
        "count_chop_extreme": len(extreme),
    }
    return {"decisions": out[:n], "summary": summary}
