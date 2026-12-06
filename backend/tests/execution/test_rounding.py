import pytest

from desk.execution.rounding import (
    MinNotionalError,
    aggressive_price,
    is_valid_price,
    meets_min_notional,
    notional_to_size,
    price_decimals,
    round_price,
    round_size,
    validate_min_notional,
)

BTC, ETH, SOL = 5, 4, 2  # HL szDecimals


@pytest.mark.parametrize(
    "size,szd,expected",
    [
        (0.0012345678, BTC, 0.00123),
        (0.000019, BTC, 0.00001),
        (0.000009, BTC, 0.0),
        (1.23456, ETH, 1.2345),
        (1.23459999, ETH, 1.2345),  # always DOWN, never nearest
        (3.999, SOL, 3.99),
        (10, SOL, 10.0),
        (0.1 + 0.2, 1, 0.3),  # float noise does not lose a lot
        (-1.239, SOL, -1.23),  # toward zero
        (7.9, 0, 7.0),
    ],
)
def test_round_size_down(size, szd, expected):
    assert round_size(size, szd) == expected


def test_round_size_rejects_negative_decimals():
    with pytest.raises(ValueError):
        round_size(1.0, -1)


@pytest.mark.parametrize(
    "px,szd,expected",
    [
        (97123.0, BTC, 0),
        (9876.54, BTC, 1),
        (3456.789, ETH, 1),
        (345.678, ETH, 2),
        (34.5678, ETH, 2),  # capped by 6 - 4
        (187.12345, SOL, 2),
        (1.234567, SOL, 4),
        (0.0123456, SOL, 4),
        (0.0123456, 0, 6),
        (123456.0, BTC, 0),
    ],
)
def test_price_decimals(px, szd, expected):
    assert price_decimals(px, szd) == expected


@pytest.mark.parametrize(
    "px,szd,side,expected",
    [
        # BTC (szDecimals 5 -> max 1 decimal)
        (97123.456, BTC, None, 97123.0),
        (97123.5, BTC, None, 97124.0),
        (97123.456, BTC, "buy", 97123.0),
        (97123.456, BTC, "sell", 97124.0),
        (123456.7, BTC, None, 123457.0),  # integer always allowed even with 6 sig figs
        (123456.7, BTC, "buy", 123456.0),
        (9876.54, BTC, None, 9876.5),
        (9876.54, BTC, "sell", 9876.6),
        (9876.56, BTC, "buy", 9876.5),
        # ETH (szDecimals 4 -> max 2 decimals)
        (3456.789, ETH, None, 3456.8),
        (3456.789, ETH, "buy", 3456.7),
        (3456.701, ETH, "sell", 3456.8),
        (345.678, ETH, None, 345.68),
        (34.5678, ETH, None, 34.57),
        (34.5678, ETH, "buy", 34.56),
        # SOL (szDecimals 2 -> max 4 decimals)
        (187.12345, SOL, None, 187.12),
        (187.12345, SOL, "sell", 187.13),
        (187.12999, SOL, "buy", 187.12),
        (1.234567, SOL, None, 1.2346),
        (1.234567, SOL, "buy", 1.2345),
        (0.0123456, SOL, None, 0.0123),
        (0.0123456, SOL, "sell", 0.0124),
        # already valid prices are unchanged on any side
        (3456.7, ETH, "buy", 3456.7),
        (3456.7, ETH, "sell", 3456.7),
        (97000.0, BTC, "sell", 97000.0),
        # carry across a power of ten stays valid
        (9999.96, BTC, None, 10000.0),
        (99999.6, BTC, "sell", 100000.0),
    ],
)
def test_round_price(px, szd, side, expected):
    out = round_price(px, szd, side=side)
    assert out == expected
    assert is_valid_price(out, szd)


def test_round_price_five_sig_figs_never_exceeded_for_fractional_prices():
    for px in [1.23456789, 12.3456789, 123.456789, 1234.56789, 0.123456789]:
        out = round_price(px, 0)
        digits = str(out).replace(".", "").lstrip("0").rstrip("0")
        assert len(digits) <= 5, (px, out)


def test_round_price_passive_direction():
    for px in [97123.456, 3456.789, 187.12345, 1.234567]:
        for szd in (BTC, ETH, SOL):
            assert round_price(px, szd, "buy") <= px <= round_price(px, szd, "sell")


def test_round_price_tiny_price_never_zero():
    assert round_price(0.0000001, BTC, "buy") == 0.1


def test_round_price_rejects_non_positive():
    with pytest.raises(ValueError):
        round_price(0, ETH)
    with pytest.raises(ValueError):
        round_price(-1, ETH)


def test_aggressive_price():
    assert aggressive_price(3456.789, ETH, "buy") == 3456.8
    assert aggressive_price(3456.789, ETH, "sell") == 3456.7


@pytest.mark.parametrize(
    "px,szd,ok",
    [(97123.0, BTC, True), (97123.5, BTC, False), (123456.0, BTC, True), (3456.7, ETH, True),
     (3456.78, ETH, False), (1.2345, SOL, True), (1.23456, SOL, False)],
)
def test_is_valid_price(px, szd, ok):
    assert is_valid_price(px, szd) is ok


@pytest.mark.parametrize(
    "notional,px,szd,expected",
    [
        (100, 97000, BTC, 0.00103),
        (1000, 3456.78, ETH, 0.2892),
        (50, 187.12, SOL, 0.26),
        (5, 97000, BTC, 0.00005),
    ],
)
def test_notional_to_size(notional, px, szd, expected):
    size = notional_to_size(notional, px, szd)
    assert size == expected
    assert size * px <= notional  # rounding down never increases risk


def test_notional_to_size_rejects_bad_price():
    with pytest.raises(ValueError):
        notional_to_size(100, 0, BTC)


@pytest.mark.parametrize(
    "size,px,ok",
    [(0.0001, 97000, False), (0.00011, 97000, True), (1, 10, True), (0.99, 10, False), (0.26, 187.12, True)],
)
def test_min_notional(size, px, ok):
    assert meets_min_notional(size, px) is ok
    if ok:
        validate_min_notional(size, px)
    else:
        with pytest.raises(MinNotionalError):
            validate_min_notional(size, px)


def test_min_notional_custom_threshold():
    assert not meets_min_notional(1, 10, min_notional_usd=11)
