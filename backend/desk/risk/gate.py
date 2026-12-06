"""C3 pre-trade risk gate. Plain code, NO LLM (no imports from desk.agents / desk.llm / desk.chat).

`check()` is a pure function: it runs EVERY check (no short-circuit) and reports each as its own
GateCheck with limit and value, so a human can see everything that was wrong with an order.

Policy decisions
- Kill switch blocks ALL new orders through the gate, reduce-only included. Flattening while the kill
  switch is engaged goes through a separate path inside desk.risk.kill that never uses this gate.
- Reduce-only orders that validly reduce an existing position skip notional, position, exposure,
  leverage, daily-loss and stop checks (they only reduce risk). They never skip kill_switch,
  mainnet_lock, symbol_allowlist, stale_data, price_band or input_sane.
- Missing or bad data never passes: NaN/inf/negative values fail (check `input_sane`), and
  build_context() produces a context that fails stale_data when the venue cannot be read.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timezone

from desk.settings import Limits
from desk.types import GateCheck, GateResult, Network, OrderIntent, OrderType, Side

_EPS = 1e-9
_REDUCE_TOL_USD = 0.01  # notionals are stored to the cent, so a 100% close may round a cent above the position
_FUTURE_SKEW_S = 5.0  # a market-data timestamp this far in the future is not trustworthy
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


@dataclass
class GateContext:
    network: Network
    limits: Limits
    kill_engaged: bool
    trading_unlocked: bool
    mode: str
    mark_px: float                      # mark of the ORDER'S network
    mark_ts: datetime | None            # timestamp of the last market-data message used
    now: datetime
    position_notional_by_symbol: dict[str, float] = field(default_factory=dict)  # signed USD
    total_exposure_usd: float = 0.0                                              # sum of abs
    daily_realized_pnl_usd: float = 0.0                                          # net of fees, today UTC
    daily_unrealized_pnl_usd: float = 0.0
    current_position_size: float = 0.0                                           # signed coin units


def _ok(x: object) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _utc(d: datetime) -> datetime:
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _c(name: str, passed: bool, detail: str, limit=None, value=None) -> GateCheck:
    return GateCheck(name=name, passed=bool(passed), detail=detail, limit=limit, value=value)


def _num(v: object, default: float = math.nan) -> float:
    return float(v) if _ok(v) else default  # type: ignore[arg-type]


def check(intent: OrderIntent, ctx: GateContext) -> GateResult:
    lim = ctx.limits
    sign = 1.0 if intent.side == Side.buy else -1.0
    out: list[GateCheck] = []

    # ---- input sanity: every numeric that feeds a decision must be finite and sane
    bad: list[str] = []
    cands: list[tuple[str, object, bool | None]] = [
        ("notional_usd", intent.notional_usd, True), ("leverage", intent.leverage, True),
        ("mark_px", ctx.mark_px, True),
        ("total_exposure_usd", ctx.total_exposure_usd, False),
        ("daily_realized_pnl_usd", ctx.daily_realized_pnl_usd, None),
        ("daily_unrealized_pnl_usd", ctx.daily_unrealized_pnl_usd, None),
        ("current_position_size", ctx.current_position_size, None),
    ]
    if intent.limit_price is not None or intent.order_type == OrderType.limit:
        cands.append(("limit_price", intent.limit_price, True))
    if intent.stop_loss is not None:
        cands.append(("stop_loss", intent.stop_loss, True))
    if intent.take_profit is not None:
        cands.append(("take_profit", intent.take_profit, True))
    for n, v, positive in cands:
        if not _ok(v) or (positive is True and v <= 0) or (positive is False and v < 0):  # type: ignore[operator]
            bad.append(n)
    if not all(_ok(v) for v in ctx.position_notional_by_symbol.values()):
        bad.append("position_notional_by_symbol")
    for n in ("max_order_notional_usd", "max_position_notional_usd", "max_total_exposure_usd",
              "max_leverage", "max_daily_loss_usd", "price_band_bps", "stale_data_seconds"):
        v = getattr(lim, n)
        if not _ok(v) or v < 0:
            bad.append(f"limits.{n}")
    sane = not bad
    out.append(_c("input_sane", sane, "all inputs finite" if sane else f"invalid values: {', '.join(bad)}",
                  limit="finite, positive sizes", value=",".join(bad) or "ok"))

    notional = _num(intent.notional_usd)
    mark = _num(ctx.mark_px)
    pos_size = _num(ctx.current_position_size, 0.0)
    cur_notional = _num(ctx.position_notional_by_symbol.get(intent.symbol, 0.0), 0.0)

    # ---- reduce-only validity (computed first, used to relax some limits)
    pos_value = abs(pos_size) * mark if sane else math.nan
    reduces_side = pos_size != 0 and (sign * pos_size) < 0
    fits = sane and notional <= pos_value * (1 + 1e-6) + _REDUCE_TOL_USD + _EPS
    ro_valid = False
    if intent.reduce_only:
        ro_valid = reduces_side and fits
        if not sane:
            d = "cannot validate on invalid inputs"
        elif pos_size == 0:
            d = "reduce-only but no open position"
        elif not reduces_side:
            d = "reduce-only order is on the same side as the position (would increase it)"
        elif not fits:
            d = f"reduce-only notional {notional:.2f} exceeds position value {pos_value:.2f} (would flip)"
        else:
            d = "reduces existing position without flipping"
        out.append(_c("reduce_only_valid", ro_valid, d, limit=pos_value if sane else None, value=notional))
    else:
        out.append(_c("reduce_only_valid", True, "not a reduce-only order"))
    skip_risk = intent.reduce_only and ro_valid
    why_skip = "skipped: valid reduce-only order only reduces risk"

    # ---- hard locks (never skipped)
    out.append(_c("kill_switch", not ctx.kill_engaged,
                  "kill switch engaged: no new orders" if ctx.kill_engaged else "kill switch not engaged",
                  limit="not engaged", value="engaged" if ctx.kill_engaged else "not engaged"))
    locked = ctx.network == "mainnet" and not ctx.trading_unlocked
    out.append(_c("mainnet_lock", not locked,
                  "mainnet is locked by the operator" if locked else "not locked",
                  limit="unlocked" if ctx.network == "mainnet" else "n/a",
                  value="locked" if locked else "unlocked"))
    allowed = intent.symbol in lim.symbol_allowlist
    out.append(_c("symbol_allowlist", allowed,
                  f"{intent.symbol} is allowed" if allowed else f"{intent.symbol} not in allowlist",
                  limit=",".join(lim.symbol_allowlist), value=intent.symbol))

    # ---- size limits
    if skip_risk:
        out.append(_c("max_order_notional", True, why_skip, lim.max_order_notional_usd, notional))
    else:
        p = sane and notional <= lim.max_order_notional_usd
        out.append(_c("max_order_notional", p,
                      f"order notional {notional:.2f} vs limit {lim.max_order_notional_usd:.2f}",
                      lim.max_order_notional_usd, notional))

    post_pos = cur_notional + sign * notional
    if skip_risk:
        out.append(_c("max_position", True, why_skip, lim.max_position_notional_usd, abs(post_pos)))
    else:
        p = sane and abs(post_pos) <= lim.max_position_notional_usd
        out.append(_c("max_position", p,
                      f"post-trade |{intent.symbol}| {abs(post_pos):.2f} vs limit {lim.max_position_notional_usd:.2f}",
                      lim.max_position_notional_usd, abs(post_pos)))

    others = sum(abs(v) for k, v in ctx.position_notional_by_symbol.items() if k != intent.symbol and _ok(v))
    recomputed = others + abs(post_pos)
    # also honour the reported total: an inconsistent context fails closed
    reported = _num(ctx.total_exposure_usd, 0.0) - abs(cur_notional) + abs(post_pos)
    post_total = max(recomputed, reported)
    if skip_risk:
        out.append(_c("max_total_exposure", True, why_skip, lim.max_total_exposure_usd, post_total))
    else:
        p = sane and post_total <= lim.max_total_exposure_usd
        out.append(_c("max_total_exposure", p,
                      f"post-trade exposure {post_total:.2f} vs limit {lim.max_total_exposure_usd:.2f}",
                      lim.max_total_exposure_usd, post_total))

    if skip_risk:
        out.append(_c("max_leverage", True, why_skip, lim.max_leverage, intent.leverage))
    else:
        p = sane and intent.leverage <= lim.max_leverage
        out.append(_c("max_leverage", p, f"leverage {intent.leverage:g} vs limit {lim.max_leverage:g}",
                      lim.max_leverage, intent.leverage))

    daily = _num(ctx.daily_realized_pnl_usd) + _num(ctx.daily_unrealized_pnl_usd)
    if skip_risk:
        out.append(_c("max_daily_loss", True, why_skip, -lim.max_daily_loss_usd, daily))
    else:
        p = sane and daily > -lim.max_daily_loss_usd
        out.append(_c("max_daily_loss", p, f"daily pnl {daily:.2f} vs loss limit -{lim.max_daily_loss_usd:.2f}",
                      -lim.max_daily_loss_usd, daily))

    # ---- price checks (apply to reduce-only too)
    ref = intent.limit_price if (intent.order_type == OrderType.limit and intent.limit_price is not None) else mark
    ref = _num(ref)
    dev_bps = abs(ref - mark) / mark * 1e4 if sane and mark > 0 else math.inf
    out.append(_c("price_band", sane and dev_bps <= lim.price_band_bps + _EPS,
                  f"price {ref:g} is {dev_bps:.1f} bps from mark {mark:g} (limit {lim.price_band_bps:g})",
                  lim.price_band_bps, round(dev_bps, 4) if math.isfinite(dev_bps) else "inf"))

    if ctx.mark_ts is None or not _ok(mark) or mark <= 0:
        out.append(_c("stale_data", False, "no usable market data", lim.stale_data_seconds, "missing"))
    else:
        age = (_utc(ctx.now) - _utc(ctx.mark_ts)).total_seconds()
        fresh = -_FUTURE_SKEW_S <= age <= lim.stale_data_seconds
        out.append(_c("stale_data", fresh, f"market data age {age:.1f}s vs limit {lim.stale_data_seconds:g}s",
                      lim.stale_data_seconds, round(age, 3)))

    # ---- mandatory stop on opening orders (a pure reduction of an existing position is not opening)
    closing = reduces_side and fits
    opening = not intent.reduce_only and not closing
    if not lim.require_stop_on_open or not opening:
        out.append(_c("mandatory_stop", True, "stop not required for this order"))
    elif intent.stop_loss is None:
        out.append(_c("mandatory_stop", False, "opening order needs a stop_loss", "stop required", "missing"))
    else:
        sl = _num(intent.stop_loss)
        right = sane and ((sign > 0 and sl < ref) or (sign < 0 and sl > ref))
        out.append(_c("mandatory_stop", right,
                      f"stop {sl:g} {'is' if right else 'is NOT'} on the protective side of entry {ref:g}",
                      f"{'below' if sign > 0 else 'above'} {ref:g}", sl))

    # ---- take-profit must sit on the profit side, or it triggers at once and closes the trade at a loss
    if intent.take_profit is None or intent.reduce_only:
        out.append(_c("take_profit_side", True, "no take-profit on this order"))
    else:
        tp = _num(intent.take_profit)
        right = sane and ((sign > 0 and tp > ref) or (sign < 0 and tp < ref))
        out.append(_c("take_profit_side", right,
                      f"take-profit {tp:g} {'is' if right else 'is NOT'} on the profit side of entry {ref:g}",
                      f"{'above' if sign > 0 else 'below'} {ref:g}", tp))

    passed = all(c.passed for c in out)
    return GateResult(passed=passed, checks=out, network=ctx.network, md_ts=ctx.mark_ts)


def build_context(network: Network, symbol: str) -> GateContext:
    """Assemble a GateContext from DB + venue. Any failure to read data yields a context that fails stale_data."""
    from desk.db import fetch_all, fetch_one
    from desk.log import get_logger
    from desk.settings import network_config

    log = get_logger("risk.gate").bind(network=network)
    limits = network_config(network).limits
    now = datetime.now(timezone.utc)

    # desk control state; missing/unreadable -> most restrictive
    kill, unlocked, mode = True, False, "approval"
    try:
        row = fetch_one("SELECT kill_engaged, trading_unlocked, mode FROM desk_state WHERE network = :n",
                        {"n": network})
        if row:
            kill, unlocked, mode = bool(row["kill_engaged"]), bool(row["trading_unlocked"]), row["mode"]
    except Exception as e:  # noqa: BLE001
        log.error("desk_state_read_failed", error=str(e))

    ctx = GateContext(network=network, limits=limits, kill_engaged=kill, trading_unlocked=unlocked, mode=mode,
                      mark_px=math.nan, mark_ts=_EPOCH, now=now)
    try:
        from desk.execution.venue import get_venue  # lazy: pulls in venue SDKs

        venue = get_venue(network)
        mark, ts = venue.mark_price(symbol)
        account = venue.account()
        by_sym: dict[str, float] = {}
        size = 0.0
        unreal = 0.0
        for p in account.positions:
            px = p.mark_px if _ok(p.mark_px) and p.mark_px > 0 else (mark if p.symbol == symbol else math.nan)
            by_sym[p.symbol] = by_sym.get(p.symbol, 0.0) + p.size * px
            unreal += p.unrealized_pnl
            if p.symbol == symbol:
                size += p.size
        day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
        rows = fetch_all(
            "SELECT COALESCE(SUM(COALESCE(closed_pnl,0) - fee_usd),0) AS pnl FROM fills "
            "WHERE network = :n AND ts >= :t", {"n": network, "t": day0})
        realized = float(rows[0]["pnl"]) if rows else 0.0
        ctx.mark_px, ctx.mark_ts = float(mark), ts
        ctx.position_notional_by_symbol = by_sym
        ctx.total_exposure_usd = sum(abs(v) for v in by_sym.values())
        ctx.daily_realized_pnl_usd, ctx.daily_unrealized_pnl_usd = realized, float(unreal)
        ctx.current_position_size = size
    except Exception as e:  # noqa: BLE001  never pass on missing data
        log.error("gate_context_failed", error=str(e))
        ctx.mark_px, ctx.mark_ts = math.nan, _EPOCH
        ctx.position_notional_by_symbol, ctx.total_exposure_usd = {}, 0.0
    return ctx
