"""Typed structured outputs for every pipeline role (C2). Validated by llm.structured()."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from desk.types import NoTrade, OrderIntent, PMDecision  # noqa: F401  (re-exported)


class KeyPoint(BaseModel):
    text: str
    fact_ids: list[str] = Field(default_factory=list, description="ids like F3 from the fact sheet")


class AnalystReport(BaseModel):
    stance: Literal["bullish", "bearish", "neutral"]
    confidence: float = Field(ge=0, le=1)
    key_points: list[KeyPoint] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)


class DebateTurn(BaseModel):
    argument: str
    confidence: float = Field(ge=0, le=1, description="confidence in your own side")
    fact_ids: list[str] = Field(default_factory=list)
    concede: bool = Field(default=False, description="true if the other side's case is stronger")


class ResearchDecision(BaseModel):
    direction: Literal["long", "short", "no_trade"]
    conviction: float = Field(ge=0, le=1)
    rationale: str
    decisive_facts: list[str] = Field(default_factory=list)


class TraderOutput(BaseModel):
    """Either a full OrderIntent or an explicit no-trade with a reason."""
    action: Literal["trade", "no_trade"]
    intent: OrderIntent | None = None
    no_trade_reason: str | None = None


class RiskView(BaseModel):
    stance: Literal["approve", "resize", "reject"]
    suggested_notional: float = Field(ge=0)
    reasoning: str
