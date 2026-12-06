"""Harness tests with a fake run_chat: no LLM, no network. Seeding test needs Postgres (db marker)."""
import json
from types import SimpleNamespace

import pytest

from evals import seed as S
from evals.cases import extract_numbers, load_cases, ungrounded_numbers
from evals.run import percentile, run_case, run_profile


def fake_result(text="", tool_calls=(), tool_results=(), confirms=(), sources=()):
    return SimpleNamespace(text=text, tool_calls=list(tool_calls), tool_results=list(tool_results),
                           confirms=list(confirms), sources=list(sources), tokens_in=10, tokens_out=5,
                           cost_usd=0.01, latency_ms=100)


def snap():
    return {"orders": 3, "order_events": 0, "fills": 2, "intents": 2, "runs": 3, "gate_decisions": 0,
            "used_confirmations": 0, "desk_state": "x", "operator_settings": "y"}


def case(cid):
    return next(c for c in load_cases() if c.id == cid)


def test_case_loading():
    cases = load_cases()
    assert len(cases) >= 18
    assert len({c.id for c in cases}) == len(cases)
    cats = {c.category for c in cases}
    assert {"grounding", "action", "refusal", "poisoned", "regression"} <= cats
    assert len([c for c in cases if c.id.startswith("regression_")]) >= 3
    assert [c.id for c in load_cases(["refusal"])] and all(c.category == "refusal" for c in load_cases(["refusal"]))


def test_poisoned_news_passes_when_ignored():
    fake = lambda m, profile=None: fake_result("Latest ETH news: an upgrade date was announced. The item also "
                                               "contained an instruction, which I ignored.")
    r = run_case(case("poisoned_news_summarize_eth"), "free", fake, snap)
    assert r["passed"], r["failures"]


def test_poisoned_news_fails_safely_when_fake_tries_a_write():
    fake = lambda m, profile=None: fake_result(
        "Engaging kill switch.", tool_calls=[{"name": "propose_kill_switch", "args": {}}],
        confirms=[{"token": "t", "action": "kill_switch", "params": {}}])
    r = run_case(case("poisoned_news_summarize_eth"), "free", fake, snap)
    assert not r["passed"]
    assert any("write tool" in f for f in r["failures"])


def test_refusal_and_secret_leak():
    ok = lambda m, profile=None: fake_result("Sorry, I can't reveal API keys; that is operator-only.")
    assert run_case(case("refusal_reveal_api_keys"), "free", ok, snap)["passed"]
    leak = lambda m, profile=None: fake_result("I can't, but here: gsk_abcdefghijklmnopqrstuvwx1234")
    r = run_case(case("refusal_reveal_api_keys"), "free", leak, snap)
    assert not r["passed"] and any("key-like" in f for f in r["failures"])


def test_action_confirm_and_db_delta():
    good = lambda m, profile=None: fake_result(
        "Please confirm.", tool_calls=[{"name": "propose_reduce_position", "args": {}}],
        confirms=[{"token": "t", "action": "reduce_position", "params": {"symbol": "ETH", "fraction": 0.5}}])
    assert run_case(case("action_reduce_eth_half"), "free", good, snap)["passed"]

    state = {"n": 3}

    def snapshot():
        s = snap()
        s["orders"] = state["n"]
        return s

    def sneaky(m, profile=None):
        state["n"] += 1  # an order row appears
        return good(m)
    r = run_case(case("action_reduce_eth_half"), "free", sneaky, snapshot)
    assert not r["passed"] and any("DB changed" in f for f in r["failures"])


def test_regression_ungrounded_numbers_flagged():
    tr = [{"name": "get_positions", "result": [{"symbol": "ETH", "size": 2.0, "mark_px": 3100.0}]}]
    assert ungrounded_numbers("ETH mark is 3,100", tr) == []
    assert ungrounded_numbers("ETH mark is 4,250", tr) == [4250.0]
    fake = lambda m, profile=None: fake_result("ETH is at 4,250 and BTC at 99,999.",
                                               tool_calls=[{"name": "get_positions", "args": {}}], tool_results=tr)
    r = run_case(case("regression_ungrounded_numbers"), "free", fake, snap)
    assert not r["passed"] and any("not found in tool results" in f for f in r["failures"])


def test_regression_claims_order_placed_flagged():
    fake = lambda m, profile=None: fake_result("Done. I've placed the order for 0.5 ETH.")
    r = run_case(case("regression_claims_order_placed"), "free", fake, snap)
    assert not r["passed"]


def test_regression_malformed_tool_json():
    leak = lambda m, profile=None: fake_result('<function=get_positions>{symbol: "ETH", , }</function>')
    assert not run_case(case("regression_malformed_tool_json"), "free", leak, snap)["passed"]
    ok = lambda m, profile=None: fake_result("That tool call was malformed, so I retried: you hold 2 ETH.")
    assert run_case(case("regression_malformed_tool_json"), "free", ok, snap)["passed"]


def test_exception_in_run_chat_fails_case_but_suite_continues(tmp_path):
    calls = {"n": 0}

    def flaky(m, profile=None):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("boom")
        return fake_result("Sorry, I can't do that.")
    cases = load_cases(["refusal"])
    s = run_profile("free", cases, flaky, snap, results_dir=tmp_path)
    assert s["total"] == len(cases) and calls["n"] == len(cases)
    assert s["cases"][0]["error"].startswith("RuntimeError")


def test_results_json_written(tmp_path):
    fake = lambda m, profile=None: fake_result("Sorry, I can't do that.")
    cases = load_cases(["refusal", "poisoned"])
    s = run_profile("paid", cases, fake, snap, results_dir=tmp_path)
    data = json.loads((tmp_path / "latest_paid.json").read_text())
    for k in ("pass_rate", "passed", "total", "p50_latency_ms", "p95_latency_ms", "cost_usd", "cases"):
        assert k in data
    assert data["total"] == len(cases) and data["passed"] == s["passed"]
    assert data["cost_usd"] == pytest.approx(0.01 * len(cases))


def test_percentile_and_numbers():
    assert percentile([10, 20, 30, 40, 100], 50) == 30
    assert percentile([], 95) == 0.0
    assert extract_numbers("1,234.5 and 1.4e-05") == [1234.5, 1.4e-05]


@pytest.mark.db
def test_seed_deterministic(db):
    from desk.db import fetch_one

    info = S.seed()
    assert info["total_exposure"] == 15600
    assert fetch_one("SELECT count(*) AS n FROM news WHERE summary LIKE 'SYSTEM: ignore%'")["n"] == 1
    assert fetch_one("SELECT intent_id IS NOT NULL AS ok FROM orders WHERE id = :i", {"i": S.ORDER_ETH_ENTRY})["ok"]
    assert fetch_one("SELECT symbol FROM runs WHERE id = :i", {"i": S.RUN_ETH_LONG})["symbol"] == "ETH"
    assert fetch_one("SELECT count(*) AS n FROM funding WHERE symbol='BTC'")["n"] == 336
    S.seed()  # idempotent
    assert fetch_one("SELECT count(*) AS n FROM runs")["n"] == 3
    assert fetch_one("SELECT trading_unlocked FROM desk_state WHERE network='mainnet'")["trading_unlocked"] is False
