import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from desk.agents.memory import pm_memory
from desk.agents.scoring import compute_pnl, score_decisions
from desk.db import execute, fetch_one, tx

pytestmark = pytest.mark.db
T = datetime(2026, 2, 10, 12, tzinfo=timezone.utc)
NOW = T + timedelta(hours=6)


def _sym() -> str:
    return "S" + uuid.uuid4().hex[:8]


def seed_market(sym, exit_px=102.0, funding_rate=0.0001):
    with tx() as c:
        c.execute(text("INSERT INTO candles VALUES (:s,'1h',:o,:c,:p,:p,:p,:p,1)"),
                  {"s": sym, "o": T + timedelta(hours=3), "c": T + timedelta(hours=4), "p": exit_px})
        for h in range(1, 5):
            c.execute(text("INSERT INTO funding (symbol,time,rate) VALUES (:s,:t,:r)"),
                      {"s": sym, "t": T + timedelta(hours=h), "r": funding_rate})


def intent(sym, side, notional=1000, pm_notional=None, decision="approve", run_id=None):
    iid = uuid.uuid4()
    execute("INSERT INTO intents (id,run_id,network,symbol,side,notional_usd,order_type,limit_px,leverage,tif,"
            "thesis,invalidation,pm_decision,pm_notional,created_at) VALUES "
            "(:i,:r,'paper',:s,:sd,:n,'limit',100,2,'Gtc','t','i',:d,:pn,:c)",
            {"i": iid, "r": run_id, "s": sym, "sd": side, "n": notional, "d": decision, "pn": pm_notional, "c": T})
    return iid


def score_of(iid):
    return fetch_one("SELECT * FROM decision_scores WHERE intent_id=:i", {"i": iid})


def test_compute_pnl_signs():
    long = compute_pnl("buy", 1000, 100, 102, 0.0004)
    assert long["gross"] == pytest.approx(20) and long["fees"] == pytest.approx(0.9)
    assert long["funding"] == pytest.approx(0.4) and long["net"] == pytest.approx(18.7)
    short = compute_pnl("sell", 1000, 100, 102, 0.0004)
    assert short["gross"] == pytest.approx(-20) and short["funding"] == pytest.approx(-0.4)
    assert short["net"] == pytest.approx(-20.5)


def test_score_long_short_resize_and_idempotent(db):
    s = _sym()
    seed_market(s)
    a, b = intent(s, "buy"), intent(s, "sell", pm_notional=500, decision="resize")
    rej = intent(s, "buy", decision="reject")
    score_decisions(4, NOW)
    assert float(score_of(a)["net_pnl_usd"]) == pytest.approx(18.7)
    assert float(score_of(b)["net_pnl_usd"]) == pytest.approx(-10.25)  # uses pm_notional
    assert score_of(rej) is None
    assert score_decisions(4, NOW)["scored"] == 0
    assert fetch_one("SELECT count(*) n FROM decision_scores WHERE intent_id=:i", {"i": a})["n"] == 1


def test_not_scored_before_horizon(db):
    s = _sym()
    seed_market(s)
    a = intent(s, "buy")
    score_decisions(4, T + timedelta(hours=2))
    assert score_of(a) is None


def test_no_trade_scored(db):
    s = _sym()
    seed_market(s)
    rid = uuid.uuid4()
    execute("INSERT INTO runs (id,network,symbol,as_of,model_profile,status) VALUES (:i,'paper',:s,:t,'p','no_trade')",
            {"i": rid, "s": s, "t": T})
    execute("INSERT INTO market_snapshots (symbol,ts,mark_px) VALUES (:s,:t,100)", {"s": s, "t": T})
    score_decisions(4, NOW)
    r = fetch_one("SELECT * FROM no_trade_scores WHERE run_id=:i", {"i": rid})
    assert float(r["abs_return_pct"]) == pytest.approx(2.0)


def test_memory_as_of_safety_and_summary(db):
    s = _sym()
    seed_market(s)
    rid = uuid.uuid4()
    execute("INSERT INTO runs (id,network,symbol,as_of,model_profile,status,chop_score) VALUES "
            "(:i,'paper',:s,:t,'p','completed', CAST(:cs AS JSONB))",
            {"i": rid, "s": s, "t": T, "cs": json.dumps({"label": "extreme", "score": 80})})
    a = intent(s, "buy", run_id=rid)
    score_decisions(4, NOW)
    # horizon ends T+4h: at T+3h the score must be hidden
    early = pm_memory(s, T + timedelta(hours=3))
    assert early["decisions"][0]["outcome"] == "pending" and early["decisions"][0]["net_pnl_usd"] is None
    assert early["summary"]["count"] == 0
    late = pm_memory(s, T + timedelta(hours=5))
    d = late["decisions"][0]
    assert d["intent_id"] == str(a) and d["outcome"] == "win" and d["chop_label"] == "extreme"
    assert late["summary"]["count"] == 1 and late["summary"]["win_rate"] == 1.0
    assert late["summary"]["avg_net_pnl_when_chop_extreme"] == pytest.approx(18.7)
    assert pm_memory(s, T)["decisions"] == []  # decision created at as_of is excluded


def test_scoring_and_memory_use_run_as_of(db):
    """A run replayed at a past as_of is scored over [as_of, as_of+4h], not from when it was created."""
    s = _sym()
    seed_market(s)
    rid = uuid.uuid4()
    execute("INSERT INTO runs (id,network,symbol,as_of,model_profile,status) VALUES (:i,'paper',:s,:t,'p','completed')",
            {"i": rid, "s": s, "t": T})
    a = intent(s, "buy", run_id=rid)
    execute("UPDATE intents SET created_at=:c WHERE id=:i", {"i": a, "c": T + timedelta(days=3)})
    score_decisions(4, NOW)
    sc = score_of(a)
    assert sc is not None and float(sc["exit_px"]) == 102.0
    assert float(sc["net_pnl_usd"]) == pytest.approx(18.7)
    mem = pm_memory(s, T + timedelta(hours=5), network="paper")
    assert mem["decisions"][0]["intent_id"] == str(a) and mem["decisions"][0]["outcome"] == "win"
    assert pm_memory(s, T + timedelta(hours=5), network="mainnet")["decisions"] == []
