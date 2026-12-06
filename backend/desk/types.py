"""Shared typed contracts. Every module codes against these; change only with a coordinated commit."""
from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

Network = Literal["paper", "testnet", "mainnet"]


class Side(str, Enum):
    buy = "buy"
    sell = "sell"


class OrderType(str, Enum):
    limit = "limit"
    market = "market"


class TimeInForce(str, Enum):
    gtc = "Gtc"
    ioc = "Ioc"
    alo = "Alo"


class OrderIntent(BaseModel):
    """The Trader's typed output (C2). Every price must be grounded in a stored data row (evidence)."""

    symbol: str
    side: Side
    notional_usd: float = Field(gt=0)
    order_type: OrderType
    limit_price: float | None = Field(default=None, gt=0)
    leverage: float = Field(gt=0, le=50)
    stop_loss: float | None = Field(default=None, gt=0)
    take_profit: float | None = Field(default=None, gt=0)
    reduce_only: bool = False
    time_in_force: TimeInForce = TimeInForce.gtc
    thesis: str = Field(min_length=1)
    invalidation: str = Field(min_length=1)

    @model_validator(mode="after")
    def _check(self) -> "OrderIntent":
        if self.order_type == OrderType.limit and self.limit_price is None:
            raise ValueError("limit order needs limit_price")
        ref = self.limit_price
        if ref and self.stop_loss:
            if self.side == Side.buy and self.stop_loss >= ref:
                raise ValueError("long stop_loss must be below entry")
            if self.side == Side.sell and self.stop_loss <= ref:
                raise ValueError("short stop_loss must be above entry")
        if ref and self.take_profit and not self.reduce_only:
            if self.side == Side.buy and self.take_profit <= ref:
                raise ValueError("long take_profit must be above entry")
            if self.side == Side.sell and self.take_profit >= ref:
                raise ValueError("short take_profit must be below entry")
        return self


class NoTrade(BaseModel):
    """Explicit, valid 'no trade' outcome."""
    decision: Literal["no_trade"] = "no_trade"
    reason: str


class PMDecision(BaseModel):
    decision: Literal["approve", "resize", "reject"]
    notional_usd: float | None = Field(default=None, ge=0)  # required when resize
    reason: str


class Evidence(BaseModel):
    """A number shown to a human or agent, traced to a stored row."""
    label: str
    value: float | str
    source_table: str
    source_id: str  # primary key (or composite key rendered as string)


# ---------------- order lifecycle (C4) ----------------
class OrderState(str, Enum):
    intent = "intent"
    checked = "checked"
    submitted = "submitted"
    acknowledged = "acknowledged"
    partially_filled = "partially_filled"
    filled = "filled"
    cancelled = "cancelled"
    rejected = "rejected"
    expired = "expired"


TERMINAL_STATES = {OrderState.filled, OrderState.cancelled, OrderState.rejected, OrderState.expired}

ALLOWED_TRANSITIONS: dict[OrderState, set[OrderState]] = {
    OrderState.intent: {OrderState.checked, OrderState.rejected},
    OrderState.checked: {OrderState.submitted, OrderState.rejected, OrderState.cancelled},
    # submitted -> rejected: venue refused; -> expired: IOC unfilled; -> cancelled: kill before ack
    OrderState.submitted: {OrderState.acknowledged, OrderState.rejected, OrderState.filled,
                           OrderState.partially_filled, OrderState.cancelled, OrderState.expired},
    OrderState.acknowledged: {OrderState.partially_filled, OrderState.filled, OrderState.cancelled,
                              OrderState.expired},
    OrderState.partially_filled: {OrderState.partially_filled, OrderState.filled, OrderState.cancelled,
                                  OrderState.expired},
}


class IllegalTransition(Exception):
    pass


def check_transition(src: OrderState, dst: OrderState) -> None:
    if dst not in ALLOWED_TRANSITIONS.get(src, set()):
        raise IllegalTransition(f"{src.value} -> {dst.value}")


# ---------------- risk gate (C3) ----------------
class GateCheck(BaseModel):
    name: str            # symbol_allowlist | max_order_notional | max_position | max_total_exposure |
                         # max_leverage | max_daily_loss | price_band | stale_data | mandatory_stop | take_profit_side |
                         # kill_switch | mainnet_lock
    passed: bool
    detail: str
    limit: float | str | None = None
    value: float | str | None = None


class GateResult(BaseModel):
    passed: bool
    checks: list[GateCheck]
    network: Network
    md_ts: datetime | None = None   # last market-data message used (latency start)

    @property
    def reason(self) -> str:
        failed = [c for c in self.checks if not c.passed]
        return "; ".join(f"{c.name}: {c.detail}" for c in failed) or "all checks passed"


# ---------------- streaming events (pipeline -> API SSE -> web) ----------------
class DeskEvent(BaseModel):
    type: str            # run.started | agent.started | agent.token | agent.done | run.intent | run.no_trade |
                         # gate.result | order.update | fill | kill_switch | alert | feed.status | run.failed
    network: Network
    run_id: UUID | None = None
    order_id: UUID | None = None
    data: dict = Field(default_factory=dict)
    ts: datetime = Field(default_factory=lambda: datetime.now().astimezone())
