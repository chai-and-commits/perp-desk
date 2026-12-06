import threading

import pytest

from desk.llm.base import BudgetExceeded, LLMResult
from desk.llm.budget import Budget, budget_for_profile

MODELS = {"profiles": {
    "free": {"default": {}, "budget_usd_per_run": 0.0, "budget_tokens_per_run": 1000},
    "paid": {"default": {}, "budget_usd_per_run": 0.5, "budget_tokens_per_run": 200000}}}


def r(tin=0, tout=0, usd=0.0):
    return LLMResult(text="", tokens_in=tin, tokens_out=tout, cost_usd=usd)


def test_token_cap_charges_then_raises():
    b = Budget("run1", max_usd=0, max_tokens=100)
    b.charge(r(40, 40))
    with pytest.raises(BudgetExceeded):
        b.charge(r(20, 5))
    assert b.tokens_used == 105  # charged before the check
    assert b.remaining().tokens_remaining == -5
    assert b.exhausted()


def test_zero_usd_means_no_usd_cap():
    b = Budget("r", max_usd=0.0, max_tokens=10**9)
    b.charge(r(1, 1, usd=99.0))
    assert b.remaining().usd_remaining is None


def test_usd_cap():
    b = Budget("r", max_usd=0.5, max_tokens=0)
    b.charge(r(usd=0.3))
    with pytest.raises(BudgetExceeded):
        b.charge(r(usd=0.3))


def test_thread_safe():
    b = Budget("r", max_tokens=10**9)

    def work():
        for _ in range(1000):
            b.charge(r(1, 0))

    ts = [threading.Thread(target=work) for _ in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert b.tokens_used == 8000 and b.calls == 8000


def test_budget_for_profile():
    free = budget_for_profile("free", run_id="x", models=MODELS)
    assert (free.max_usd, free.max_tokens, free.run_id) == (0.0, 1000, "x")
    assert budget_for_profile("paid", models=MODELS).max_usd == 0.5
