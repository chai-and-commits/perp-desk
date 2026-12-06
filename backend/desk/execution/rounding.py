"""Hyperliquid size/price rounding rules (C4). Pure functions, no I/O.

HL perp rules (https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/tick-and-lot-size):
  * size: multiple of 10**-szDecimals (we always round DOWN so we never exceed the intended risk)
  * price: at most 5 significant figures AND at most (6 - szDecimals) decimals.
    Integer prices are always allowed regardless of significant figures.
  * trigger prices follow the same rules as limit prices.
  * minimum order value is $10 notional.

Decimal arithmetic is used throughout so 0.1 + 0.2 style float noise never leaks into a signed order.
"""
from __future__ import annotations

from decimal import ROUND_CEILING, ROUND_DOWN, ROUND_FLOOR, ROUND_HALF_UP, Decimal
from typing import Literal

PERP_MAX_DECIMALS = 6
MAX_SIG_FIGS = 5
MIN_NOTIONAL_USD = 10.0

Side = Literal["buy", "sell"]


class MinNotionalError(ValueError):
    """Order value is below the venue minimum."""


def _d(x: float | int | str | Decimal) -> Decimal:
    # str() of a float is its shortest round-trip repr, so Decimal(str(0.1)) == Decimal("0.1")
    return x if isinstance(x, Decimal) else Decimal(str(x))


def round_size(size: float, sz_decimals: int) -> float:
    """Round a coin size DOWN (toward zero) to the lot size 10**-sz_decimals."""
    if sz_decimals < 0:
        raise ValueError("sz_decimals must be >= 0")
    q = Decimal(1).scaleb(-sz_decimals)
    return float(_d(size).quantize(q, rounding=ROUND_DOWN))


def price_decimals(px: float, sz_decimals: int) -> int:
    """Number of decimals allowed for `px`: min(5 sig figs, 6 - szDecimals), never negative."""
    d = _d(px)
    if d <= 0:
        raise ValueError("price must be > 0")
    exponent = d.adjusted()  # floor(log10(px))
    sig_decimals = MAX_SIG_FIGS - 1 - exponent
    return max(0, min(PERP_MAX_DECIMALS - sz_decimals, sig_decimals))


def round_price(px: float, sz_decimals: int, side: Side | None = None) -> float:
    """Round a limit/trigger price to a valid HL perp price.

    side=None -> nearest (half up). side="buy" -> DOWN, side="sell" -> UP (toward the passive side,
    so rounding never makes a resting order more aggressive than requested).
    Prices with >= 5 integer digits are rounded to an integer (integers are always valid).
    """
    if sz_decimals < 0:
        raise ValueError("sz_decimals must be >= 0")
    d = _d(px)
    if d <= 0:
        raise ValueError("price must be > 0")
    mode = {None: ROUND_HALF_UP, "buy": ROUND_FLOOR, "sell": ROUND_CEILING}[side]
    decimals = price_decimals(float(d), sz_decimals)
    out = d.quantize(Decimal(1).scaleb(-decimals), rounding=mode)
    if out <= 0:  # a tiny price floored to zero: take the smallest valid tick instead
        out = Decimal(1).scaleb(-decimals)
    return float(out)


def aggressive_price(px: float, sz_decimals: int, side: Side) -> float:
    """Round toward the aggressive side (buy up, sell down); used for IOC 'market' orders."""
    return round_price(px, sz_decimals, side="sell" if side == "buy" else "buy")


def is_valid_price(px: float, sz_decimals: int) -> bool:
    d = _d(px)
    if d <= 0:
        return False
    if d == d.to_integral_value():
        return True
    return round_price(px, sz_decimals) == float(d)


def notional_to_size(notional_usd: float, px: float, sz_decimals: int) -> float:
    """Coin size for a USD notional at `px`, rounded DOWN to the lot size."""
    if px <= 0:
        raise ValueError("price must be > 0")
    return round_size(float(_d(notional_usd) / _d(px)), sz_decimals)


def meets_min_notional(size: float, px: float, min_notional_usd: float = MIN_NOTIONAL_USD) -> bool:
    return _d(size) * _d(px) >= _d(min_notional_usd)


def validate_min_notional(size: float, px: float, min_notional_usd: float = MIN_NOTIONAL_USD) -> None:
    """Raise MinNotionalError if size*px is below the venue minimum ($10 on HL)."""
    if not meets_min_notional(size, px, min_notional_usd):
        raise MinNotionalError(
            f"order value {float(_d(size) * _d(px)):.2f} USD is below minimum {min_notional_usd:.2f} USD"
        )
