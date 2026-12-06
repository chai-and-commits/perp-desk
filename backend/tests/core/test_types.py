import pytest
from pydantic import ValidationError

from desk.types import IllegalTransition, OrderIntent, OrderState, check_transition


def _intent(**kw):
    base = dict(symbol="BTC", side="buy", notional_usd=100, order_type="limit", limit_price=100_000,
                leverage=2, stop_loss=98_000, thesis="t", invalidation="i")
    base.update(kw)
    return OrderIntent(**base)


def test_valid_intent():
    assert _intent().stop_loss == 98_000


def test_limit_needs_price():
    with pytest.raises(ValidationError):
        _intent(limit_price=None)


def test_long_stop_must_be_below_entry():
    with pytest.raises(ValidationError):
        _intent(stop_loss=101_000)


def test_short_stop_must_be_above_entry():
    with pytest.raises(ValidationError):
        _intent(side="sell", stop_loss=98_000)


def test_legal_and_illegal_transitions():
    check_transition(OrderState.intent, OrderState.checked)
    check_transition(OrderState.acknowledged, OrderState.partially_filled)
    with pytest.raises(IllegalTransition):
        check_transition(OrderState.filled, OrderState.cancelled)
    with pytest.raises(IllegalTransition):
        check_transition(OrderState.intent, OrderState.submitted)
