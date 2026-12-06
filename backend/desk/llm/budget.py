"""Per-run LLM budget. Charge every LLMResult; BudgetExceeded ends the run cleanly.

    budget = budget_for_profile("free", run_id=str(run_id))
    res = llm.complete(...); budget.charge(res)     # raises desk.llm.base.BudgetExceeded

Charge first, then check: the call that crosses the line is still recorded, so spend reports are honest.
max_usd <= 0 means no USD cap (free profile); max_tokens <= 0 means no token cap.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass

from desk.llm.base import BudgetExceeded, LLMResult


@dataclass
class BudgetState:
    usd_used: float
    tokens_used: int
    usd_remaining: float | None      # None = no cap
    tokens_remaining: int | None
    calls: int


class Budget:
    def __init__(self, run_id: str = "", max_usd: float = 0.0, max_tokens: int = 0):
        self.run_id = run_id
        self.max_usd = float(max_usd or 0.0)
        self.max_tokens = int(max_tokens or 0)
        self.usd_used = 0.0
        self.tokens_used = 0
        self.calls = 0
        self._lock = threading.Lock()

    def charge(self, result: LLMResult) -> None:
        with self._lock:
            self.calls += 1
            self.tokens_used += int(result.tokens_in) + int(result.tokens_out)
            self.usd_used += float(result.cost_usd)
            if self.max_tokens > 0 and self.tokens_used > self.max_tokens:
                raise BudgetExceeded(
                    f"run {self.run_id}: token budget exceeded ({self.tokens_used} > {self.max_tokens})")
            if self.max_usd > 0 and self.usd_used > self.max_usd:
                raise BudgetExceeded(
                    f"run {self.run_id}: USD budget exceeded (${self.usd_used:.4f} > ${self.max_usd:.4f})")

    def exhausted(self) -> bool:
        s = self.remaining()
        return (s.tokens_remaining is not None and s.tokens_remaining <= 0) or (
            s.usd_remaining is not None and s.usd_remaining <= 0)

    def remaining(self) -> BudgetState:
        with self._lock:
            return BudgetState(
                usd_used=self.usd_used,
                tokens_used=self.tokens_used,
                usd_remaining=(self.max_usd - self.usd_used) if self.max_usd > 0 else None,
                tokens_remaining=(self.max_tokens - self.tokens_used) if self.max_tokens > 0 else None,
                calls=self.calls,
            )

    def __repr__(self) -> str:
        return (f"Budget(run_id={self.run_id!r}, usd={self.usd_used:.4f}/{self.max_usd or 'inf'}, "
                f"tokens={self.tokens_used}/{self.max_tokens or 'inf'})")


def budget_for_profile(profile: str | None = None, run_id: str = "", models: dict | None = None) -> Budget:
    """Budget from config/models.yaml budget_usd_per_run / budget_tokens_per_run of `profile`."""
    if models is None:
        from desk import settings
        models = settings.models_yaml()
    if profile is None:
        from desk.settings import active_model_profile
        profile = active_model_profile()
    p = models["profiles"][profile]
    return Budget(run_id=run_id, max_usd=p.get("budget_usd_per_run", 0.0) or 0.0,
                  max_tokens=p.get("budget_tokens_per_run", 0) or 0)
