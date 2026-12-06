import re
import threading
import types
import uuid
from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
import requests

from desk.execution import hyperliquid as hl
from desk.execution.cloid import cloid_for, is_cloid, new_cloid
from desk.execution.venue import VenueOrderRequest

HEX = re.compile(r"^0x[0-9a-f]{32}$")


# ---------------- cloid ----------------
def test_new_cloid_format_and_unique():
    ids = {new_cloid() for _ in range(200)}
    assert len(ids) == 200
    assert all(HEX.match(c) for c in ids)


def test_cloid_for_deterministic():
    iid = uuid.uuid4()
    assert cloid_for(iid, "entry") == cloid_for(iid, "entry")
    assert cloid_for(iid, "entry") == cloid_for(str(iid).upper(), "entry")
    assert HEX.match(cloid_for(iid, "entry"))


def test_cloid_for_differs_by_kind_and_intent():
    a, b = uuid.uuid4(), uuid.uuid4()
    assert cloid_for(a, "entry") != cloid_for(a, "stop")
    assert cloid_for(a, "entry") != cloid_for(b, "entry")


def test_cloid_for_validates():
    with pytest.raises(ValueError):
        cloid_for("not-a-uuid", "entry")
    with pytest.raises(ValueError):
        cloid_for(uuid.uuid4(), "")


def test_cloid_accepted_by_sdk():
    from hyperliquid.utils.signing import Cloid

    c = cloid_for(uuid.uuid4(), "tp")
    assert str(Cloid(c)) == c
    assert is_cloid(c) and not is_cloid("0x123")


# ---------------- HyperliquidVenue (mocked SDK, no network) ----------------
TEST_KEY = "0x" + "11" * 32
TEST_ADDR = "0x" + "ab" * 20
MAIN_KEY = "0x" + "22" * 32
MAIN_ADDR = "0x" + "cd" * 20

META = {"universe": [
    {"name": "BTC", "szDecimals": 5, "maxLeverage": 40},
    {"name": "ETH", "szDecimals": 4, "maxLeverage": 25},
    {"name": "SOL", "szDecimals": 2, "maxLeverage": 20},
]}
CTXS = [{"markPx": "97000.0"}, {"markPx": "3456.78"}, {"markPx": "187.12"}]
OK_LEV = {"status": "ok", "response": {"type": "default"}}


def _resting(oid=123):
    return {"status": "ok", "response": {"type": "order", "data": {"statuses": [{"resting": {"oid": oid}}]}}}


def _filled(sz, px, oid=456):
    return {"status": "ok", "response": {"type": "order", "data": {
        "statuses": [{"filled": {"totalSz": str(sz), "avgPx": str(px), "oid": oid}}]}}}


@pytest.fixture(autouse=True)
def _no_keys(monkeypatch):
    for n in ("TESTNET", "MAINNET"):
        for k in ("ACCOUNT_ADDRESS", "AGENT_PRIVATE_KEY"):
            monkeypatch.delenv(f"HL_{n}_{k}", raising=False)
    monkeypatch.setattr("desk.settings._dotenv_value", lambda name: None)


@pytest.fixture
def info():
    m = MagicMock()
    m.meta.return_value = META
    m.meta_and_asset_ctxs.return_value = [META, CTXS]
    return m


@pytest.fixture
def exchange():
    m = MagicMock()
    m.update_leverage.return_value = OK_LEV
    m.order.return_value = _resting()
    return m


@pytest.fixture
def venue(info, exchange):
    return hl.HyperliquidVenue("testnet", address=TEST_ADDR, info=info, exchange=exchange)


def req(**kw):
    base = {"client_order_id": cloid_for(uuid.uuid4(), "entry"), "symbol": "ETH", "side": "buy", "size": 0.1,
                "order_type": "limit", "limit_px": 3400.123}
    base.update(kw)
    return VenueOrderRequest(**base)


def test_rejects_paper():
    with pytest.raises(ValueError):
        hl.HyperliquidVenue("paper")


def test_asset_rules_cached(venue, info):
    r = venue.asset_rules("BTC")
    assert (r.sz_decimals, r.max_leverage, r.min_notional_usd) == (5, 40.0, 10.0)
    venue.asset_rules("ETH")
    assert info.meta.call_count == 1
    with pytest.raises(hl.VenueError):
        venue.asset_rules("DOGE")


def test_mark_price_cached_with_receive_ts(venue, info):
    px, ts = venue.mark_price("ETH")
    assert px == 3456.78 and ts.tzinfo is not None
    assert abs((datetime.now(UTC) - ts).total_seconds()) < 5
    venue.mark_price("BTC")
    assert info.meta_and_asset_ctxs.call_count == 1


def test_limit_order_request_and_ack(venue, exchange):
    r = req(size=0.123456, limit_px=3400.129, tif="Alo")
    ack = venue.place_order(r)
    kw = exchange.order.call_args.kwargs
    assert kw["name"] == "ETH" and kw["is_buy"] is True
    assert kw["sz"] == 0.1234                      # rounded down to szDecimals 4
    assert kw["limit_px"] == 3400.1                # buy rounds down (passive)
    assert kw["order_type"] == {"limit": {"tif": "Alo"}}
    assert kw["reduce_only"] is False
    assert str(kw["cloid"]) == r.client_order_id   # always pass cloid
    assert ack.status == "acknowledged" and ack.venue_order_id == "123" and ack.acked_at


def test_leverage_set_before_entry_and_cached(venue, exchange):
    venue.place_order(req())
    venue.place_order(req())
    exchange.update_leverage.assert_called_once_with(5, "ETH", is_cross=True)  # testnet limit max_leverage
    venue.set_leverage("ETH", 3)
    venue.place_order(req())
    assert exchange.update_leverage.call_args.args == (3, "ETH")
    names = [c[0] for c in exchange.method_calls]
    assert names.index("update_leverage") < names.index("order")


def test_leverage_capped_by_asset_max(venue):
    venue.set_leverage("SOL", 100)
    assert venue._leverage_target["SOL"] == 20


def test_market_order_is_aggressive_ioc(venue, exchange):
    exchange.order.return_value = _filled(0.1, 3460.0)
    ack = venue.place_order(req(order_type="market", limit_px=None, side="buy"))
    kw = exchange.order.call_args.kwargs
    assert kw["order_type"] == {"limit": {"tif": "Ioc"}}
    assert kw["limit_px"] == 3491.4               # 3456.78 * 1.01 = 3491.3478 -> rounded up
    assert ack.status == "filled" and ack.filled_size == 0.1 and ack.avg_px == 3460.0
    venue.place_order(req(order_type="market", limit_px=None, side="sell", reduce_only=True))
    assert exchange.order.call_args.kwargs["limit_px"] == 3422.2  # 3422.2122 -> rounded down


def test_partial_fill(venue, exchange):
    exchange.order.return_value = _filled(0.05, 3460.0)
    ack = venue.place_order(req(order_type="market", limit_px=None))
    assert ack.status == "partially_filled" and ack.filled_size == 0.05


def test_stop_market_is_reduce_only_trigger(venue, exchange):
    venue.place_order(req(order_type="stop_market", side="sell", limit_px=None, trigger_px=3300.456))
    kw = exchange.order.call_args.kwargs
    assert kw["order_type"] == {"trigger": {"triggerPx": 3300.5, "isMarket": True, "tpsl": "sl"}}
    assert kw["reduce_only"] is True
    assert kw["limit_px"] == 2970.4               # 10% worst-price slippage, rounded aggressively
    exchange.update_leverage.assert_not_called()  # exits never touch leverage


def test_take_profit_market(venue, exchange):
    venue.place_order(req(order_type="take_profit_market", side="sell", limit_px=None, trigger_px=3700))
    kw = exchange.order.call_args.kwargs
    assert kw["order_type"]["trigger"]["tpsl"] == "tp" and kw["reduce_only"] is True


def test_error_status_rejected(venue, exchange):
    exchange.order.return_value = {"status": "ok", "response": {"type": "order", "data": {
        "statuses": [{"error": "Insufficient margin to place order."}]}}}
    ack = venue.place_order(req())
    assert ack.status == "rejected" and "Insufficient margin" in ack.error


def test_top_level_err_rejected(venue, exchange):
    exchange.order.return_value = {"status": "err", "response": "User or API Wallet does not exist."}
    ack = venue.place_order(req())
    assert ack.status == "rejected" and "does not exist" in ack.error


def test_below_min_notional_rejected_without_sending(venue, exchange):
    ack = venue.place_order(req(size=0.002, limit_px=3400))  # $6.8
    assert ack.status == "rejected" and "minimum" in ack.error
    exchange.order.assert_not_called()


def test_timeout_raises_venue_timeout(venue, exchange):
    exchange.order.side_effect = requests.Timeout("read timed out")
    with pytest.raises(hl.VenueTimeout):
        venue.place_order(req())


def test_server_error_is_ambiguous_timeout(venue, exchange):
    from hyperliquid.utils.error import ServerError

    exchange.order.side_effect = ServerError(502, "bad gateway")
    with pytest.raises(hl.VenueTimeout):
        venue.place_order(req())


def test_cancel_by_cloid(venue, exchange):
    exchange.cancel_by_cloid.return_value = {"status": "ok", "response": {"data": {"statuses": ["success"]}}}
    c = cloid_for(uuid.uuid4(), "stop")
    assert venue.cancel("ETH", c) is True
    name, cl = exchange.cancel_by_cloid.call_args.args
    assert name == "ETH" and str(cl) == c
    exchange.cancel_by_cloid.return_value = {"status": "ok", "response": {"data": {
        "statuses": [{"error": "Order was never placed, already canceled, or filled."}]}}}
    assert venue.cancel("ETH", c) is False


FRONTEND_ORDERS = [
    {"coin": "ETH", "side": "B", "limitPx": "3400.1", "sz": "0.1", "oid": 11, "isTrigger": False,
     "triggerPx": "0.0", "reduceOnly": False, "orderType": "Limit", "cloid": "0x" + "a" * 32},
    {"coin": "ETH", "side": "A", "limitPx": "2970.4", "sz": "0.1", "oid": 12, "isTrigger": True,
     "triggerPx": "3300.5", "reduceOnly": True, "orderType": "Stop Market", "cloid": None},
]


def test_open_orders_includes_triggers(venue, info):
    info.frontend_open_orders.return_value = FRONTEND_ORDERS
    oo = venue.open_orders()
    info.frontend_open_orders.assert_called_once_with(TEST_ADDR)
    assert [o.venue_order_id for o in oo] == ["11", "12"]
    assert oo[0].side == "buy" and oo[0].trigger_px is None and oo[0].client_order_id == "0x" + "a" * 32
    assert oo[1].side == "sell" and oo[1].trigger_px == 3300.5 and oo[1].reduce_only
    assert oo[1].order_type == "Stop Market"


def test_cancel_all(venue, info, exchange):
    info.frontend_open_orders.return_value = FRONTEND_ORDERS
    exchange.bulk_cancel.return_value = {"status": "ok", "response": {"data": {"statuses": ["success", "success"]}}}
    assert venue.cancel_all() == 2
    assert exchange.bulk_cancel.call_args.args[0] == [{"coin": "ETH", "oid": 11}, {"coin": "ETH", "oid": 12}]
    info.frontend_open_orders.return_value = []
    assert venue.cancel_all() == 0


def test_get_order_by_cloid(venue, info):
    c = cloid_for(uuid.uuid4(), "entry")
    info.query_order_by_cloid.return_value = {"status": "order", "order": {
        "order": {"coin": "ETH", "side": "B", "limitPx": "3400.1", "sz": "0.0", "origSz": "0.1",
                  "oid": 77, "cloid": c},
        "status": "filled", "statusTimestamp": 1}}
    o = venue.get_order_by_cloid(c)
    addr, cl = info.query_order_by_cloid.call_args.args
    assert addr == TEST_ADDR and str(cl) == c
    assert o["status"] == "filled" and o["venue_order_id"] == "77" and o["orig_size"] == 0.1
    assert o["network"] == "testnet"
    info.query_order_by_cloid.return_value = {"status": "unknownOid"}
    assert venue.get_order_by_cloid(c) is None


def test_account(venue, info):
    info.user_state.return_value = {
        "marginSummary": {"accountValue": "1234.5", "totalMarginUsed": "100.0"},
        "withdrawable": "1000.0",
        "assetPositions": [
            {"type": "oneWay", "position": {
                "coin": "ETH", "szi": "-0.5", "entryPx": "3500.0", "positionValue": "1728.39",
                "unrealizedPnl": "21.6", "liquidationPx": "5000.0", "leverage": {"type": "cross", "value": 3},
                "cumFunding": {"allTime": "1.0", "sinceOpen": "0.25", "sinceChange": "0.1"}}},
            {"type": "oneWay", "position": {"coin": "BTC", "szi": "0.0", "entryPx": None}},
        ],
    }
    a = venue.account()
    assert (a.network, a.address, a.equity_usd, a.margin_used, a.withdrawable) == (
        "testnet", TEST_ADDR, 1234.5, 100.0, 1000.0)
    assert len(a.positions) == 1
    p = a.positions[0]
    assert (p.symbol, p.size, p.entry_px, p.mark_px, p.liquidation_px, p.unrealized_pnl, p.leverage,
            p.funding_paid) == ("ETH", -0.5, 3500.0, 3456.78, 5000.0, 21.6, 3.0, 0.25)


def test_fills_since(venue, info):
    info.user_fills_by_time.return_value = [
        {"coin": "ETH", "px": "3460.0", "sz": "0.1", "side": "B", "time": 1733486400000, "closedPnl": "0.0",
         "hash": "0xh", "oid": 456, "fee": "0.17", "tid": 999, "cloid": "0x" + "b" * 32},
    ]
    since = datetime(2024, 12, 6, tzinfo=UTC)
    fills = venue.fills_since(since)
    assert info.user_fills_by_time.call_args.args == (TEST_ADDR, int(since.timestamp() * 1000))
    f = fills[0]
    assert (f.venue_fill_id, f.venue_order_id, f.side, f.px, f.size, f.fee_usd, f.closed_pnl) == (
        "999", "456", "buy", 3460.0, 0.1, 0.17, 0.0)
    assert f.client_order_id == "0x" + "b" * 32 and f.ts.tzinfo is not None


# ---------------- keys / read-only mode ----------------
class _RecordingEnviron(dict):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.read: list[str] = []

    def get(self, key, default=None):
        self.read.append(key)
        return super().get(key, default)


def _fake_env(monkeypatch, values):
    rec = _RecordingEnviron(values)
    monkeypatch.setattr("desk.settings.os", types.SimpleNamespace(environ=rec))
    return rec


def test_testnet_venue_never_reads_mainnet_keys(monkeypatch, info):
    rec = _fake_env(monkeypatch, {
        "HL_MAINNET_ACCOUNT_ADDRESS": MAIN_ADDR, "HL_MAINNET_AGENT_PRIVATE_KEY": MAIN_KEY,
    })
    v = hl.HyperliquidVenue("testnet", info=info)
    assert rec.read and not any(k.startswith("HL_MAINNET_") for k in rec.read)
    assert v.address is None and not v.can_sign
    with pytest.raises(hl.VenueLockedError):
        v.place_order(req())
    with pytest.raises(hl.VenueLockedError):
        v.account()
    assert v.mark_price("ETH")[0] == 3456.78       # market data still works read-only


def test_mainnet_venue_never_reads_testnet_keys(monkeypatch, info):
    rec = _fake_env(monkeypatch, {"HL_TESTNET_ACCOUNT_ADDRESS": TEST_ADDR, "HL_TESTNET_AGENT_PRIVATE_KEY": TEST_KEY})
    v = hl.HyperliquidVenue("mainnet", info=info)
    assert rec.read and not any(k.startswith("HL_TESTNET_") for k in rec.read)
    assert v.address is None


def test_keys_loaded_for_own_network_and_hidden(monkeypatch, info):
    _fake_env(monkeypatch, {
        "HL_TESTNET_ACCOUNT_ADDRESS": TEST_ADDR, "HL_TESTNET_AGENT_PRIVATE_KEY": TEST_KEY,
        "HL_MAINNET_ACCOUNT_ADDRESS": MAIN_ADDR, "HL_MAINNET_AGENT_PRIVATE_KEY": MAIN_KEY,
    })
    v = hl.HyperliquidVenue("testnet", info=info)
    assert v.address == TEST_ADDR and v.can_sign
    assert TEST_KEY[2:] not in repr(v) and TEST_KEY[2:] not in str(v) and MAIN_ADDR not in repr(v)
    assert v.base_url == "https://api.hyperliquid-testnet.xyz"


def test_exchange_built_with_agent_wallet_and_main_account(monkeypatch, info):
    _fake_env(monkeypatch, {"HL_TESTNET_ACCOUNT_ADDRESS": TEST_ADDR, "HL_TESTNET_AGENT_PRIVATE_KEY": TEST_KEY})
    captured = {}

    class FakeExchange:
        def __init__(self, wallet, base_url, **kw):
            captured.update(wallet=wallet, base_url=base_url, **kw)

    monkeypatch.setattr("hyperliquid.exchange.Exchange", FakeExchange)
    v = hl.HyperliquidVenue("testnet", info=info)
    assert v.exchange is not None
    from eth_account import Account

    assert captured["wallet"].address == Account.from_key(TEST_KEY).address
    assert captured["account_address"] == TEST_ADDR and captured["vault_address"] is None
    assert captured["base_url"] == "https://api.hyperliquid-testnet.xyz" and captured["timeout"]


# ---------------- nonce guard ----------------
def test_signing_never_reuses_a_ms_nonce():
    seen = []

    def sign():
        seen.append(hl._now_ms())

    def worker():
        for _ in range(5):
            hl._signed(sign)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(seen) == 20 and len(set(seen)) == 20


def test_get_order_by_cloid_reports_filled_size(venue, info):
    c = cloid_for(uuid.uuid4(), "entry")
    info.query_order_by_cloid.return_value = {"status": "order", "order": {
        "order": {"coin": "ETH", "side": "B", "limitPx": "3400.1", "sz": "0.04", "origSz": "0.1",
                  "oid": 77, "cloid": c},
        "status": "canceled", "statusTimestamp": 1}}
    o = venue.get_order_by_cloid(c)
    assert abs(o["filled_size"] - 0.06) < 1e-12
    from desk.execution.oms import _ack_from_venue

    ack = _ack_from_venue(c, o)
    assert ack.status == "partially_filled" and abs(ack.filled_size - 0.06) < 1e-12


def test_market_entry_slippage_capped_by_price_band(venue, exchange, monkeypatch):
    from desk.settings import network_config

    cfg = network_config("testnet")
    cfg.limits.price_band_bps = 50
    monkeypatch.setattr(hl, "network_config", lambda n: cfg)
    exchange.order.return_value = _filled(0.1, 3460.0)
    venue.place_order(req(order_type="market", limit_px=None, side="buy"))
    assert exchange.order.call_args.kwargs["limit_px"] <= 3456.78 * 1.005 + 0.1
