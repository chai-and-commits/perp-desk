import math
import random
from datetime import datetime, timedelta, timezone

import pytest

from desk.risk.gate import GateContext, build_context, check
from desk.settings import Limits
from desk.types import OrderIntent, OrderType, Side

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
LIMITS = Limits(symbol_allowlist=["BTC", "ETH", "SOL"], max_order_notional_usd=1000,
                max_position_notional_usd=2000, max_total_exposure_usd=4000, max_leverage=5,
                max_daily_loss_usd=300, price_band_bps=100, stale_data_seconds=30)
MARK = 100.0


def ctx(**kw) -> GateContext:
    base = dict(network="testnet", limits=LIMITS, kill_engaged=False, trading_unlocked=True, mode="auto",
                mark_px=MARK, mark_ts=NOW - timedelta(seconds=1), now=NOW)
    base.update(kw)
    return GateContext(**base)


def intent(**kw) -> OrderIntent:
    base = dict(symbol="BTC", side=Side.buy, notional_usd=500, order_type=OrderType.limit, limit_price=100.0,
                leverage=2, stop_loss=95.0, thesis="t", invalidation="i")
    base.update(kw)
    return OrderIntent(**base)


def failed(res) -> set[str]:
    return {c.name for c in res.checks if not c.passed}


def test_baseline_passes_and_reports_every_check():
    r = check(intent(), ctx())
    assert r.passed and r.reason == "all checks passed"
    names = {c.name for c in r.checks}
    assert {"kill_switch", "mainnet_lock", "symbol_allowlist", "max_order_notional", "max_position",
            "max_total_exposure", "max_leverage", "max_daily_loss", "price_band", "stale_data",
            "mandatory_stop", "reduce_only_valid"} <= names
    assert r.md_ts == NOW - timedelta(seconds=1) and r.network == "testnet"


def test_kill_switch_rejects():
    assert failed(check(intent(), ctx(kill_engaged=True))) == {"kill_switch"}


def test_kill_switch_blocks_reduce_only_too():
    c = ctx(kill_engaged=True, current_position_size=10, position_notional_by_symbol={"BTC": 1000},
            total_exposure_usd=1000)
    r = check(intent(side=Side.sell, reduce_only=True, notional_usd=100, stop_loss=None, limit_price=100.0), c)
    assert failed(r) == {"kill_switch"}


def test_mainnet_locked_rejects():
    assert failed(check(intent(), ctx(network="mainnet", trading_unlocked=False))) == {"mainnet_lock"}
    assert check(intent(), ctx(network="mainnet", trading_unlocked=True)).passed
    assert check(intent(), ctx(network="testnet", trading_unlocked=False)).passed  # lock is mainnet only


def test_symbol_allowlist_rejects():
    assert failed(check(intent(symbol="DOGE"), ctx())) == {"symbol_allowlist"}


def test_max_order_notional_rejects():
    r = check(intent(notional_usd=1001), ctx())
    assert "max_order_notional" in failed(r)
    c = next(c for c in r.checks if c.name == "max_order_notional")
    assert c.limit == 1000 and c.value == 1001


def test_max_position_rejects_post_trade():
    c = ctx(position_notional_by_symbol={"BTC": 1600}, total_exposure_usd=1600, current_position_size=16)
    assert failed(check(intent(notional_usd=500), c)) == {"max_position"}
    # shorting against a long reduces it: fine
    assert check(intent(side=Side.sell, notional_usd=500, stop_loss=105.0), c).passed


def test_max_total_exposure_rejects_post_trade():
    c = ctx(position_notional_by_symbol={"ETH": -1900, "SOL": 1700}, total_exposure_usd=3600)
    assert failed(check(intent(notional_usd=500), c)) == {"max_total_exposure"}


def test_max_leverage_rejects():
    assert failed(check(intent(leverage=5.5), ctx())) == {"max_leverage"}


def test_max_daily_loss_blocks_new_risk():
    assert failed(check(intent(), ctx(daily_realized_pnl_usd=-250, daily_unrealized_pnl_usd=-50))) == {"max_daily_loss"}
    assert check(intent(), ctx(daily_realized_pnl_usd=-250, daily_unrealized_pnl_usd=-49)).passed


def test_price_band_rejects_limit_and_market():
    assert failed(check(intent(limit_price=102.0, stop_loss=95), ctx())) == {"price_band"}
    # market order uses mark: always inside band
    r = check(intent(order_type=OrderType.market, limit_price=None), ctx())
    assert r.passed
    # mark itself bad (zero) fails
    assert "price_band" in failed(check(intent(), ctx(mark_px=0.0)))


def test_stale_data_rejects():
    assert failed(check(intent(), ctx(mark_ts=NOW - timedelta(seconds=31)))) == {"stale_data"}
    assert "stale_data" in failed(check(intent(), ctx(mark_ts=None)))
    assert "stale_data" in failed(check(intent(), ctx(mark_ts=NOW + timedelta(minutes=5))))


def test_mandatory_stop_missing_and_wrong_side():
    assert failed(check(intent(stop_loss=None), ctx())) == {"mandatory_stop"}
    wrong = intent().model_copy(update={"stop_loss": 105.0})  # bypass validator
    assert failed(check(wrong, ctx())) == {"mandatory_stop"}
    short_wrong = intent(side=Side.sell, stop_loss=105.0).model_copy(update={"stop_loss": 95.0})
    assert failed(check(short_wrong, ctx())) == {"mandatory_stop"}
    assert check(intent(side=Side.sell, stop_loss=105.0), ctx()).passed


def test_market_order_stop_checked_against_mark():
    m = intent(order_type=OrderType.market, limit_price=None).model_copy(update={"stop_loss": 101.0})
    assert failed(check(m, ctx())) == {"mandatory_stop"}


def test_reduce_only_requires_position_and_no_flip():
    ro = dict(side=Side.sell, reduce_only=True, stop_loss=None)
    assert failed(check(intent(notional_usd=100, **ro), ctx())) == {"reduce_only_valid"}  # no position
    c = ctx(current_position_size=10, position_notional_by_symbol={"BTC": 1000}, total_exposure_usd=1000)
    assert check(intent(notional_usd=1000, **ro), c).passed
    assert "reduce_only_valid" in failed(check(intent(notional_usd=1100, **ro), c))  # flips
    same_side = check(intent(notional_usd=100, side=Side.buy, reduce_only=True, stop_loss=None), c)
    assert "reduce_only_valid" in failed(same_side)


def test_reduce_only_skips_exposure_limits_but_not_locks():
    # over every size limit, in daily loss, leverage too high, but only reduces
    c = ctx(current_position_size=30, position_notional_by_symbol={"BTC": 3000, "ETH": 3000},
            total_exposure_usd=6000, daily_realized_pnl_usd=-900)
    ro = intent(side=Side.sell, reduce_only=True, stop_loss=None, notional_usd=1500, leverage=10, limit_price=100.0)
    assert check(ro, c).passed
    for kw in (dict(kill_engaged=True), dict(mark_ts=NOW - timedelta(minutes=5))):
        c2 = ctx(current_position_size=30, position_notional_by_symbol={"BTC": 3000}, total_exposure_usd=3000, **kw)
        assert not check(ro, c2).passed
    c3 = ctx(network="mainnet", trading_unlocked=False, current_position_size=30,
             position_notional_by_symbol={"BTC": 3000}, total_exposure_usd=3000)
    assert "mainnet_lock" in failed(check(ro, c3))
    assert "symbol_allowlist" in failed(check(ro.model_copy(update={"symbol": "XRP"}), c))


def test_nan_inf_negative_rejected():
    for bad in (math.nan, math.inf, -1.0, 0.0):
        i = intent().model_copy(update={"notional_usd": bad})
        r = check(i, ctx())
        assert not r.passed and "input_sane" in failed(r), bad
    assert not check(intent().model_copy(update={"leverage": math.nan}), ctx()).passed
    assert not check(intent().model_copy(update={"limit_price": math.inf}), ctx()).passed
    assert not check(intent(), ctx(mark_px=math.nan)).passed
    assert not check(intent(), ctx(daily_realized_pnl_usd=math.nan)).passed
    assert not check(intent(), ctx(position_notional_by_symbol={"BTC": math.nan})).passed
    assert not check(intent(), ctx(total_exposure_usd=-5)).passed


def test_all_checks_reported_when_many_fail():
    i = intent(symbol="DOGE", notional_usd=5000, leverage=20, stop_loss=None)
    r = check(i, ctx(kill_engaged=True, network="mainnet", trading_unlocked=False,
                     mark_ts=NOW - timedelta(hours=1), daily_realized_pnl_usd=-999))
    assert len(r.checks) >= 12
    assert failed(r) >= {"kill_switch", "mainnet_lock", "symbol_allowlist", "max_order_notional", "max_position",
                         "max_leverage", "max_daily_loss", "stale_data", "mandatory_stop"}
    assert all(c.detail for c in r.checks)


def _oracle_ok(i: OrderIntent, c: GateContext) -> bool:
    """Independent re-statement of the limits; used to prove a passed result satisfies all of them."""
    L = c.limits
    vals = [i.notional_usd, i.leverage, c.mark_px, c.total_exposure_usd, c.daily_realized_pnl_usd,
            c.daily_unrealized_pnl_usd, c.current_position_size, *c.position_notional_by_symbol.values()]
    assert all(isinstance(v, (int, float)) and math.isfinite(v) for v in vals)
    assert i.notional_usd > 0 and i.leverage > 0 and c.mark_px > 0
    assert not c.kill_engaged
    assert not (c.network == "mainnet" and not c.trading_unlocked)
    assert i.symbol in L.symbol_allowlist
    s = 1 if i.side == Side.buy else -1
    pos_size = c.current_position_size
    is_reducing = i.reduce_only
    if is_reducing:
        assert pos_size != 0 and s * pos_size < 0
        assert i.notional_usd <= abs(pos_size) * c.mark_px * (1 + 1e-6) + 1e-9
    else:
        assert i.notional_usd <= L.max_order_notional_usd
        cur = c.position_notional_by_symbol.get(i.symbol, 0.0)
        assert abs(cur + s * i.notional_usd) <= L.max_position_notional_usd
        others = sum(abs(v) for k, v in c.position_notional_by_symbol.items() if k != i.symbol)
        assert others + abs(cur + s * i.notional_usd) <= L.max_total_exposure_usd
        assert i.leverage <= L.max_leverage
        assert c.daily_realized_pnl_usd + c.daily_unrealized_pnl_usd > -L.max_daily_loss_usd
    ref = i.limit_price if i.order_type == OrderType.limit else c.mark_px
    assert abs(ref - c.mark_px) / c.mark_px * 1e4 <= L.price_band_bps + 1e-6
    assert c.mark_ts is not None and (c.now - c.mark_ts).total_seconds() <= L.stale_data_seconds
    return True


def test_property_no_passed_result_breaks_a_limit():
    rng = random.Random(1337)
    odd = [1e18, -1.0, 0.0, 1e-12, math.nan, math.inf, -math.inf, 1e308, 5.0, 1000.0, 1000.0000001]
    syms = ["BTC", "ETH", "SOL", "DOGE", ""]
    passes = 0

    def pick(lo, hi):
        return rng.choice(odd) if rng.random() < 0.2 else rng.uniform(lo, hi)

    for _ in range(200):
        otype = rng.choice([OrderType.limit, OrderType.market])
        i = OrderIntent.model_construct(
            symbol=rng.choice(syms), side=rng.choice([Side.buy, Side.sell]), notional_usd=pick(1, 1500),
            order_type=otype, limit_price=pick(90, 110) if otype == OrderType.limit else None,
            leverage=pick(0.5, 8), stop_loss=rng.choice([None, pick(80, 120)]),
            take_profit=None, reduce_only=rng.random() < 0.3, time_in_force="Gtc", thesis="t", invalidation="i")
        pos = pick(-30, 30)
        ex_btc = pick(-2500, 2500)
        c = ctx(kill_engaged=rng.random() < 0.1, network=rng.choice(["paper", "testnet", "mainnet"]),
                trading_unlocked=rng.random() < 0.7, mark_px=pick(95, 105),
                mark_ts=NOW - timedelta(seconds=rng.choice([0, 1, 29, 31, 500])),
                position_notional_by_symbol={"BTC": ex_btc, "ETH": pick(-2500, 2500)},
                total_exposure_usd=pick(0, 5000), current_position_size=pos,
                daily_realized_pnl_usd=pick(-400, 100), daily_unrealized_pnl_usd=pick(-100, 50))
        r = check(i, c)
        assert len(r.checks) >= 12
        if r.passed:
            passes += 1
            assert _oracle_ok(i, c)
    assert passes >= 0  # passing runs are rare under adversarial sampling; the oracle ran on each of them


def test_property_baseline_neighbourhood_has_passes():
    """Sample near a sane context so the oracle is exercised on many PASSING results."""
    rng = random.Random(7)
    passes = 0
    for _ in range(200):
        side = rng.choice([Side.buy, Side.sell])
        n = rng.uniform(1, 1200)
        px = MARK * rng.uniform(0.985, 1.015)
        stop = px * (0.95 if side == Side.buy else 1.05)
        i = intent(side=side, notional_usd=n, limit_price=px, stop_loss=stop, leverage=rng.uniform(0.5, 6),
                   reduce_only=rng.random() < 0.2)
        pos = rng.uniform(-20, 20)
        c = ctx(current_position_size=pos, position_notional_by_symbol={"BTC": pos * MARK, "ETH": rng.uniform(-1500, 1500)},
                total_exposure_usd=abs(pos * MARK) + 1000, daily_realized_pnl_usd=rng.uniform(-350, 0))
        if check(i, c).passed:
            passes += 1
            assert _oracle_ok(i, c)
    assert passes > 5


class _Pos:
    def __init__(self, symbol, size, mark, upnl):
        self.symbol, self.size, self.mark_px, self.unrealized_pnl = symbol, size, mark, upnl


def test_build_context_failure_fails_stale(monkeypatch):
    import desk.db as db
    import desk.execution.venue as venue

    monkeypatch.setattr(db, "fetch_one", lambda *a, **k: {"kill_engaged": False, "trading_unlocked": True, "mode": "auto"})

    def boom(network):
        raise RuntimeError("venue down")

    monkeypatch.setattr(venue, "get_venue", boom)
    c = build_context("testnet", "BTC")
    r = check(intent(), c)
    assert not r.passed and "stale_data" in failed(r)


def test_build_context_happy_path(monkeypatch):
    import desk.db as db
    import desk.execution.venue as venue

    monkeypatch.setattr(db, "fetch_one", lambda *a, **k: {"kill_engaged": False, "trading_unlocked": True, "mode": "auto"})
    monkeypatch.setattr(db, "fetch_all", lambda *a, **k: [{"pnl": -40.5}])
    ts = datetime.now(timezone.utc)

    class V:
        def mark_price(self, s):
            return 100.0, ts

        def account(self):
            class A:
                positions = [_Pos("BTC", 5.0, 100.0, -10.0), _Pos("ETH", -2.0, 50.0, 3.0)]
            return A()

    monkeypatch.setattr(venue, "get_venue", lambda n: V())
    c = build_context("testnet", "BTC")
    assert c.mark_px == 100.0 and c.mark_ts == ts and c.current_position_size == 5.0
    assert c.position_notional_by_symbol == {"BTC": 500.0, "ETH": -100.0}
    assert c.total_exposure_usd == 600.0
    assert c.daily_realized_pnl_usd == -40.5 and c.daily_unrealized_pnl_usd == -7.0
    assert check(intent(limit_price=100.0), c).passed


def test_build_context_missing_desk_state_is_restrictive(monkeypatch):
    import desk.db as db

    monkeypatch.setattr(db, "fetch_one", lambda *a, **k: None)
    monkeypatch.setattr(db, "fetch_all", lambda *a, **k: [])
    c = build_context("testnet", "BTC")
    assert c.kill_engaged and not check(intent(), c).passed


def test_full_close_with_cent_rounding_is_not_a_flip():
    # 100% close: notional stored to the cent may sit a fraction of a cent above size * mark
    size, mark = 0.12345, 97123.456
    c = ctx(mark_px=mark, current_position_size=size, position_notional_by_symbol={"BTC": size * mark},
            total_exposure_usd=size * mark)
    ro = intent(side=Side.sell, reduce_only=True, notional_usd=round(size * mark, 2) + 0.004,
                order_type=OrderType.market, limit_price=None, stop_loss=None)
    assert check(ro, c).passed
    flip = intent(side=Side.sell, reduce_only=True, notional_usd=size * mark + 1.0,
                  order_type=OrderType.market, limit_price=None, stop_loss=None)
    assert "reduce_only_valid" in failed(check(flip, c))


def test_take_profit_on_loss_side_rejected():
    # market orders reference the mark; a long TP below it would trigger at once
    long_bad = intent(order_type=OrderType.market, limit_price=None, take_profit=90.0)
    assert failed(check(long_bad, ctx())) == {"take_profit_side"}
    short_bad = intent(side=Side.sell, order_type=OrderType.market, limit_price=None, stop_loss=105.0,
                       take_profit=110.0)
    assert failed(check(short_bad, ctx())) == {"take_profit_side"}
    assert check(intent(take_profit=110.0), ctx()).passed


def test_order_intent_rejects_take_profit_on_wrong_side_of_limit():
    with pytest.raises(ValueError):
        intent(take_profit=99.0)
    with pytest.raises(ValueError):
        intent(side=Side.sell, stop_loss=105.0, take_profit=101.0)
