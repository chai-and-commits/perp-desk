"""Hyperliquid venue (C4) for testnet | mainnet, built on hyperliquid-python-sdk.

Keys come ONLY from desk.settings.load_venue_keys(network): the agent (API) wallet private key signs,
`account_address` is the main account whose state we read (vault_address is always None). A testnet venue
never reads HL_MAINNET_* and vice versa. Without keys the venue is read-only: market data works, account
reads work if an address is given, and every signed action raises VenueLockedError.

Network calls use the SDK's requests timeout. A timeout or 5xx during place_order raises VenueTimeout:
the outcome is unknown, so the OMS must query by cloid (get_order_by_cloid) before retrying with the
SAME cloid.
"""
from __future__ import annotations

import threading
import time
from datetime import UTC, datetime
from typing import Any

import requests

from desk.execution import rounding
from desk.execution.venue import (
    AssetRules,
    VenueAccount,
    VenueFill,
    VenueOpenOrder,
    VenueOrderAck,
    VenueOrderRequest,
    VenuePosition,
)
from desk.log import get_logger
from desk.settings import load_venue_keys, network_config, venue_address
from desk.types import Network

DEFAULT_TIMEOUT_S = 10.0
MARKET_SLIPPAGE = 0.01      # aggressive IOC limit at mark * (1 +/- 1%)
TRIGGER_SLIPPAGE = 0.10     # worst fill price for market stop / tp triggers (they must fill)
MARK_CACHE_S = 1.0


class VenueError(Exception):
    """Base error for venue problems."""


class VenueLockedError(VenueError):
    """Signed action attempted without keys for this network (read-only mode)."""


NoKeys = VenueLockedError


class VenueTimeout(VenueError):
    """The venue did not answer in time; the action's outcome is unknown. Query by cloid before retrying."""


# Process-wide signing lock. The SDK uses the current ms timestamp as the nonce; holding this lock and
# waiting for the clock to pass the last used ms guarantees two signings never share a nonce.
_SIGN_LOCK = threading.Lock()
_last_sign_ms = 0


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


def _signed(fn, *args, **kwargs):
    global _last_sign_ms
    with _SIGN_LOCK:
        while _now_ms() <= _last_sign_ms:
            time.sleep(0.0005)
        try:
            return fn(*args, **kwargs)
        finally:
            _last_sign_ms = _now_ms()


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _f(x: Any, default: float | None = 0.0) -> float | None:
    if x is None or x == "":
        return default
    return float(x)


def _side(hl_side: str) -> str:
    return "buy" if hl_side == "B" else "sell"


class HyperliquidVenue:
    def __init__(
        self,
        network: Network,
        *,
        address: str | None = None,
        info: Any = None,
        exchange: Any = None,
        timeout: float = DEFAULT_TIMEOUT_S,
    ):
        if network not in ("testnet", "mainnet"):
            raise ValueError(f"HyperliquidVenue supports testnet|mainnet, not {network!r}")
        self.network: Network = network
        self._cfg = network_config(network)
        self.base_url = self._cfg.api_url
        self._timeout = timeout
        self._keys = load_venue_keys(network)   # ONLY this network's keys
        self.address: str | None = self._keys.account_address if self._keys else (address or venue_address(network))
        self._info = info
        self._exchange = exchange
        self._rules: dict[str, AssetRules] | None = None
        self._ctx_cache: tuple[float, datetime, dict[str, dict]] | None = None
        self._leverage_target: dict[str, int] = {}
        self._leverage_applied: dict[str, int] = {}
        self._lock = threading.RLock()
        self.log = get_logger(__name__).bind(network=network, venue="hyperliquid")

    def __repr__(self) -> str:  # never include keys
        return f"HyperliquidVenue(network={self.network}, address={self.address}, signing={self.can_sign})"

    __str__ = __repr__

    # ---------------- clients ----------------
    @property
    def can_sign(self) -> bool:
        return self._keys is not None or self._exchange is not None

    @property
    def info(self):
        if self._info is None:
            from hyperliquid.info import Info

            self._info = self._call(Info, self.base_url, True, timeout=self._timeout)
        return self._info

    @property
    def exchange(self):
        if self._exchange is None:
            if self._keys is None:
                raise VenueLockedError(
                    f"no HL_{self.network.upper()}_* keys loaded: {self.network} venue is read-only"
                )
            from eth_account import Account
            from hyperliquid.exchange import Exchange

            wallet = Account.from_key(self._keys.agent_private_key.get_secret_value())
            self._exchange = self._call(
                Exchange, wallet, self.base_url, account_address=self._keys.account_address,
                vault_address=None, timeout=self._timeout,
            )
        return self._exchange

    def _require_address(self) -> str:
        if not self.address:
            raise VenueLockedError(f"no account address for {self.network}")
        return self.address

    def _call(self, fn, *args, **kwargs):
        """Run an unsigned SDK call, mapping transport timeouts to VenueTimeout."""
        try:
            return fn(*args, **kwargs)
        except (requests.Timeout, requests.ConnectionError) as e:
            raise VenueTimeout(f"{self.network}: {type(e).__name__}") from e

    def _sign(self, fn, *args, **kwargs):
        from hyperliquid.utils.error import ServerError

        try:
            return _signed(fn, *args, **kwargs)
        except (requests.Timeout, requests.ConnectionError) as e:
            raise VenueTimeout(f"{self.network}: {type(e).__name__}") from e
        except ServerError as e:  # 5xx: outcome unknown, treat like a timeout
            raise VenueTimeout(f"{self.network}: server error {e.status_code}") from e

    # ---------------- market data ----------------
    def _load_rules(self) -> dict[str, AssetRules]:
        if self._rules is None:
            meta = self._call(self.info.meta)
            self._rules = {
                a["name"]: AssetRules(
                    symbol=a["name"], sz_decimals=int(a["szDecimals"]), max_leverage=float(a["maxLeverage"])
                )
                for a in meta["universe"]
            }
        return self._rules

    def asset_rules(self, symbol: str) -> AssetRules:
        rules = self._load_rules()
        if symbol not in rules:
            raise VenueError(f"unknown symbol {symbol!r} on {self.network}")
        return rules[symbol]

    def _asset_ctxs(self) -> tuple[datetime, dict[str, dict]]:
        now = time.monotonic()
        with self._lock:
            if self._ctx_cache and now - self._ctx_cache[0] < MARK_CACHE_S:
                return self._ctx_cache[1], self._ctx_cache[2]
            meta, ctxs = self._call(self.info.meta_and_asset_ctxs)
            ts = _utcnow()  # local receive time
            by_sym = {a["name"]: c for a, c in zip(meta["universe"], ctxs)}
            self._ctx_cache = (now, ts, by_sym)
            return ts, by_sym

    def mark_price(self, symbol: str) -> tuple[float, datetime]:
        ts, ctxs = self._asset_ctxs()
        if symbol not in ctxs or ctxs[symbol].get("markPx") is None:
            raise VenueError(f"no mark price for {symbol!r} on {self.network}")
        return float(ctxs[symbol]["markPx"]), ts

    # ---------------- leverage ----------------
    def set_leverage(self, symbol: str, leverage: float) -> None:
        """Target cross leverage for future entries; applied (once per change) before the next entry."""
        rules = self.asset_rules(symbol)
        self._leverage_target[symbol] = max(1, min(int(leverage), int(rules.max_leverage)))

    def _ensure_leverage(self, symbol: str) -> None:
        rules = self.asset_rules(symbol)
        target = self._leverage_target.get(symbol) or max(
            1, int(min(self._cfg.limits.max_leverage, rules.max_leverage))
        )
        if self._leverage_applied.get(symbol) == target:
            return
        resp = self._sign(self.exchange.update_leverage, target, symbol, is_cross=True)
        if not isinstance(resp, dict) or resp.get("status") != "ok":
            raise VenueError(f"update_leverage failed for {symbol}: {resp}")
        self._leverage_applied[symbol] = target
        self.log.info("venue.leverage_set", symbol=symbol, leverage=target)

    # ---------------- orders ----------------
    def build_order(self, req: VenueOrderRequest) -> dict:
        """Translate a VenueOrderRequest into SDK `order()` kwargs (pure apart from rules / mark)."""
        rules = self.asset_rules(req.symbol)
        szd = rules.sz_decimals
        is_buy = req.side == "buy"
        size = rounding.round_size(req.size, szd)
        if size <= 0:
            raise ValueError(f"size {req.size} rounds to zero at szDecimals={szd}")
        reduce_only = req.reduce_only
        if req.order_type == "limit":
            if req.limit_px is None:
                raise ValueError("limit order needs limit_px")
            px = rounding.round_price(req.limit_px, szd, side=req.side)
            order_type: dict = {"limit": {"tif": req.tif}}
        elif req.order_type == "market":
            mark, _ = self.mark_price(req.symbol)
            slip = MARKET_SLIPPAGE
            if not req.reduce_only:  # entries may not cross further than the gate's price band allows
                slip = min(slip, network_config(self.network).limits.price_band_bps / 1e4)
            raw = mark * (1 + slip if is_buy else 1 - slip)
            px = rounding.aggressive_price(raw, szd, req.side)
            order_type = {"limit": {"tif": "Ioc"}}
        elif req.order_type in ("stop_market", "take_profit_market"):
            if req.trigger_px is None:
                raise ValueError(f"{req.order_type} needs trigger_px")
            trigger = rounding.round_price(req.trigger_px, szd)
            if req.limit_px is not None:
                px = rounding.round_price(req.limit_px, szd)
            else:
                raw = trigger * (1 + TRIGGER_SLIPPAGE if is_buy else 1 - TRIGGER_SLIPPAGE)
                px = rounding.aggressive_price(raw, szd, req.side)
            tpsl = "sl" if req.order_type == "stop_market" else "tp"
            order_type = {"trigger": {"triggerPx": trigger, "isMarket": True, "tpsl": tpsl}}
            reduce_only = True
        else:
            raise ValueError(f"unsupported order_type {req.order_type!r}")
        return {
            "name": req.symbol, "is_buy": is_buy, "sz": size, "limit_px": px,
            "order_type": order_type, "reduce_only": reduce_only,
        }

    def place_order(self, req: VenueOrderRequest) -> VenueOrderAck:
        from hyperliquid.utils.error import ClientError
        from hyperliquid.utils.signing import Cloid

        if not self.can_sign:
            raise VenueLockedError(f"no HL_{self.network.upper()}_* keys loaded: {self.network} venue is read-only")
        log = self.log.bind(client_order_id=req.client_order_id, symbol=req.symbol)
        try:
            params = self.build_order(req)
            notional_px = params["limit_px"]
            if params["order_type"].get("trigger"):
                notional_px = params["order_type"]["trigger"]["triggerPx"]
            if not params["reduce_only"]:
                rounding.validate_min_notional(
                    params["sz"], notional_px, self.asset_rules(req.symbol).min_notional_usd
                )
        except ValueError as e:  # invalid request (incl. below min notional): never sent
            log.warning("venue.order_invalid", error=str(e))
            return VenueOrderAck(req.client_order_id, "rejected", error=str(e), acked_at=_utcnow())
        if not params["reduce_only"]:
            self._ensure_leverage(req.symbol)
        try:
            resp = self._sign(self.exchange.order, cloid=Cloid(req.client_order_id), **params)
        except VenueTimeout:
            log.warning("venue.order_timeout")
            raise
        except ClientError as e:
            log.warning("venue.order_rejected", error=str(e.error_message))
            return VenueOrderAck(req.client_order_id, "rejected", error=str(e.error_message), acked_at=_utcnow())
        ack = self.parse_order_response(req, resp, params["sz"])
        log.info("venue.order_ack", status=ack.status, venue_order_id=ack.venue_order_id,
                 filled_size=ack.filled_size, avg_px=ack.avg_px, error=ack.error)
        return ack

    @staticmethod
    def parse_order_response(req: VenueOrderRequest, resp: Any, size: float) -> VenueOrderAck:
        now = _utcnow()
        cid = req.client_order_id
        if not isinstance(resp, dict) or resp.get("status") != "ok":
            msg = resp.get("response") if isinstance(resp, dict) else resp
            return VenueOrderAck(cid, "rejected", error=str(msg), acked_at=now)
        try:
            st = resp["response"]["data"]["statuses"][0]
        except (KeyError, IndexError, TypeError):
            return VenueOrderAck(cid, "rejected", error=f"unparseable response: {resp}", acked_at=now)
        if isinstance(st, str):  # e.g. "waitingForFill" / "waitingForTrigger"
            return VenueOrderAck(cid, "acknowledged", acked_at=now)
        if "error" in st:
            return VenueOrderAck(cid, "rejected", error=str(st["error"]), acked_at=now)
        if "filled" in st:
            f = st["filled"]
            total = float(f.get("totalSz", 0))
            status = "filled" if total >= size - 1e-12 else "partially_filled"
            return VenueOrderAck(cid, status, venue_order_id=str(f.get("oid")) if f.get("oid") is not None else None,
                                 filled_size=total, avg_px=_f(f.get("avgPx"), None), acked_at=now)
        if "resting" in st:
            return VenueOrderAck(cid, "acknowledged", venue_order_id=str(st["resting"].get("oid")), acked_at=now)
        return VenueOrderAck(cid, "rejected", error=f"unknown status: {st}", acked_at=now)

    def cancel(self, symbol: str, client_order_id: str) -> bool:
        from hyperliquid.utils.signing import Cloid

        resp = self._sign(self.exchange.cancel_by_cloid, symbol, Cloid(client_order_id))
        ok = _cancel_ok(resp)
        self.log.info("venue.cancel", symbol=symbol, client_order_id=client_order_id, ok=ok)
        return ok

    def cancel_all(self) -> int:
        orders = self.open_orders()
        if not orders:
            return 0
        reqs = [{"coin": o.symbol, "oid": int(o.venue_order_id)} for o in orders]
        resp = self._sign(self.exchange.bulk_cancel, reqs)
        n = 0
        if isinstance(resp, dict) and resp.get("status") == "ok":
            statuses = resp.get("response", {}).get("data", {}).get("statuses", [])
            n = sum(1 for s in statuses if s == "success")
        self.log.warning("venue.cancel_all", requested=len(reqs), cancelled=n)
        return n

    def get_order_by_cloid(self, client_order_id: str) -> dict | None:
        from hyperliquid.utils.signing import Cloid

        resp = self._call(self.info.query_order_by_cloid, self._require_address(), Cloid(client_order_id))
        if not isinstance(resp, dict) or resp.get("status") != "order":
            return None
        wrapper = resp.get("order") or {}
        o = wrapper.get("order") or {}
        return {
            "client_order_id": o.get("cloid") or client_order_id,
            "venue_order_id": str(o["oid"]) if o.get("oid") is not None else None,
            "status": wrapper.get("status"),          # open | filled | canceled | triggered | rejected | ...
            "symbol": o.get("coin"),
            "side": _side(o.get("side", "")),
            "size": _f(o.get("sz")),                   # remaining
            "orig_size": _f(o.get("origSz")),
            "filled_size": max((_f(o.get("origSz")) or 0.0) - (_f(o.get("sz")) or 0.0), 0.0),
            "limit_px": _f(o.get("limitPx"), None),
            "trigger_px": _f(o.get("triggerPx"), None),
            "status_ts": wrapper.get("statusTimestamp"),
            "network": self.network,
        }

    def open_orders(self) -> list[VenueOpenOrder]:
        rows = self._call(self.info.frontend_open_orders, self._require_address()) or []
        out = []
        for o in rows:
            trig = _f(o.get("triggerPx"), None) if o.get("isTrigger") else None
            out.append(VenueOpenOrder(
                client_order_id=o.get("cloid"),
                venue_order_id=str(o["oid"]),
                symbol=o["coin"],
                side=_side(o.get("side", "")),
                size=_f(o.get("sz")),
                limit_px=_f(o.get("limitPx"), None),
                trigger_px=trig,
                reduce_only=bool(o.get("reduceOnly", False)),
                order_type=o.get("orderType", "Limit"),
            ))
        return out

    def account(self) -> VenueAccount:
        addr = self._require_address()
        st = self._call(self.info.user_state, addr)
        _, ctxs = self._asset_ctxs()
        ms = st.get("marginSummary", {})
        positions = []
        for ap in st.get("assetPositions", []):
            p = ap.get("position", ap)
            size = float(p.get("szi", 0))
            if size == 0:
                continue
            sym = p["coin"]
            entry = float(p.get("entryPx") or 0)
            mark = _f(ctxs.get(sym, {}).get("markPx"), None)
            if mark is None:
                pv = float(p.get("positionValue") or 0)
                mark = abs(pv / size) if size else entry
            positions.append(VenuePosition(
                symbol=sym, size=size, entry_px=entry, mark_px=mark,
                liquidation_px=_f(p.get("liquidationPx"), None),
                unrealized_pnl=float(p.get("unrealizedPnl") or 0),
                leverage=float((p.get("leverage") or {}).get("value", 0)),
                funding_paid=float((p.get("cumFunding") or {}).get("sinceOpen", 0)),
            ))
        return VenueAccount(
            network=self.network, address=addr,
            equity_usd=float(ms.get("accountValue", 0)),
            margin_used=float(ms.get("totalMarginUsed", 0)),
            withdrawable=float(st.get("withdrawable", 0)),
            positions=positions,
        )

    def fills_since(self, since: datetime) -> list[VenueFill]:
        start_ms = int(since.timestamp() * 1000)
        rows = self._call(self.info.user_fills_by_time, self._require_address(), start_ms) or []
        return [
            VenueFill(
                venue_fill_id=str(r.get("tid") or r.get("hash")),
                client_order_id=r.get("cloid"),
                venue_order_id=str(r["oid"]) if r.get("oid") is not None else None,
                symbol=r["coin"],
                side=_side(r.get("side", "")),
                px=float(r["px"]),
                size=float(r["sz"]),
                fee_usd=float(r.get("fee") or 0),
                closed_pnl=_f(r.get("closedPnl"), None),
                ts=datetime.fromtimestamp(int(r["time"]) / 1000, tz=UTC),
            )
            for r in rows
        ]


def _cancel_ok(resp: Any) -> bool:
    if not isinstance(resp, dict) or resp.get("status") != "ok":
        return False
    statuses = resp.get("response", {}).get("data", {}).get("statuses", [])
    return bool(statuses) and statuses[0] == "success"
