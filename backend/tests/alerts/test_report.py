import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from desk.cli import report


def test_percentile():
    assert report.percentile([], 50) is None
    assert report.percentile([5], 95) == 5
    assert report.percentile([1, 2, 3, 4], 50) == 2.5
    assert report.percentile([0, 10, 20, 30, 40], 95) == pytest.approx(38)


def test_render_and_write(tmp_path):
    data = {"profiles": {"free": {"runs": 2, "completed": 1, "no_trade": 1, "failed": 0, "p50": 10.0,
                                  "p95": 19.0, "avg_cost": 0.01, "cost": 0.02, "avg_tokens": 500.0}},
            "orders": {"testnet": {"count": 3, "p50": 120.0, "p95": 300.0}},
            "total_cost": 0.02,
            "evals": {"free": {"pass_rate": 0.8, "passed": 4, "total": 5, "p50_latency_ms": 900, "cost_usd": 0.1}}}
    md = report.render(data)
    assert "| free | 2 | 1 | 1 | 0 | 10.0 | 19.0 | $0.0100 | $0.0200 | 500 | 80% (4/5) | 900 | $0.1000 |" in md
    assert "| testnet | 3 | 120 | 300 |" in md and "Total LLM spend: $0.0200" in md
    f = tmp_path / "R.md"
    f.write_text("# Results\nkeep me\n")
    report.write_results(f, md)
    report.write_results(f, "second")
    t = f.read_text()
    assert "keep me" in t and t.count(report.START) == 1 and "second" in t and "| free |" not in t


def test_load_evals(tmp_path):
    (tmp_path / "latest_free.json").write_text(json.dumps({"pass_rate": 1, "passed": 1, "total": 1}))
    (tmp_path / "latest_bad.json").write_text("{")
    assert list(report.load_evals(tmp_path)) == ["free"]


@pytest.mark.db
def test_collect_seeded(db):
    from desk.db import execute
    prof = f"t{uuid.uuid4().hex[:8]}"
    t0 = datetime.now(timezone.utc)
    for st, d in [("completed", 10), ("no_trade", 20), ("failed", 30)]:
        execute("INSERT INTO runs (id, network, symbol, as_of, model_profile, status, tokens_in, tokens_out,"
                " cost_usd, started_at, finished_at) VALUES (:id,'paper','BTC',:t,:p,:s,100,50,0.5,:t,:f)",
                {"id": uuid.uuid4(), "t": t0, "p": prof, "s": st, "f": t0 + timedelta(seconds=d)})
    data = report.collect("paper")
    p = data["profiles"][prof]
    assert (p["runs"], p["completed"], p["no_trade"], p["failed"]) == (3, 1, 1, 1)
    assert p["p50"] == 20 and p["p95"] == pytest.approx(29) and p["avg_cost"] == 0.5
    assert p["avg_tokens"] == 150
    assert prof in report.render(data)
