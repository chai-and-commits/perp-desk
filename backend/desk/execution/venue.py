"""Venue interface (C4). One protocol, three targets: paper, Hyperliquid testnet, Hyperliquid mainnet.

OWNERS: paper.py -> paper agent; hyperliquid.py -> HL venue agent. This file is the shared contract.
All sizes are in coin units already rounded by desk.execution.rounding; prices rounded to tick.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol

from desk.types import Network


@dataclass
class AssetRules:
    symbol: str
    sz_decimals: int          # lot size = 10**-sz_decimals
    max_leverage: float
    min_notional_usd: float = 10.0   # HL minimum order value
    price_sig_figs: int = 5          # HL: max 5 significant figures, and max (6 - szDecimals) decimals


@dataclass
class VenueOrderRequest:
    client_order_id: str      # 0x + 32 hex chars (HL cloid)
    symbol: str
    side: Literal["buy", "sell"]
    size: float
    order_type: Literal["limit", "market", "stop_market", "take_profit_market"]
    limit_px: float | None = None
    trigger_px: float | None = None
    reduce_only: bool = False
    tif: Literal["Gtc", "Ioc", "Alo"] = "Gtc"


@dataclass
class VenueOrderAck:
    client_order_id: str
    status: Literal["acknowledged", "filled", "rejected", "partially_filled"]
    venue_order_id: str | None = None
    filled_size: float = 0.0
    avg_px: float | None = None
    error: str | None = None
    acked_at: datetime | None = None


@dataclass
class VenuePosition:
    symbol: str
    size: float               # signed: + long, - short
    entry_px: float
    mark_px: float
    liquidation_px: float | None
    unrealized_pnl: float
    leverage: float
    funding_paid: float = 0.0   # cumulative since open (positive = paid)


@dataclass
class VenueOpenOrder:
    client_order_id: str | None
    venue_order_id: str
    symbol: str
    side: str
    size: float
    limit_px: float | None
    trigger_px: float | None
    reduce_only: bool
    order_type: str


@dataclass
class VenueFill:
    venue_fill_id: str
    client_order_id: str | None
    venue_order_id: str | None
    symbol: str
    side: str
    px: float
    size: float
    fee_usd: float
    closed_pnl: float | None
    ts: datetime


@dataclass
class VenueAccount:
    network: Network
    address: str | None
    equity_usd: float
    margin_used: float
    withdrawable: float
    positions: list[VenuePosition] = field(default_factory=list)


class Venue(Protocol):
    network: Network

    def asset_rules(self, symbol: str) -> AssetRules: ...
    def mark_price(self, symbol: str) -> tuple[float, datetime]: ...   # (mark, timestamp of the message)
    def place_order(self, req: VenueOrderRequest) -> VenueOrderAck: ...
    def cancel(self, symbol: str, client_order_id: str) -> bool: ...
    def cancel_all(self) -> int: ...
    def get_order_by_cloid(self, client_order_id: str) -> dict | None: ...  # for idempotent retry / reconcile
    def open_orders(self) -> list[VenueOpenOrder]: ...
    def account(self) -> VenueAccount: ...
    def fills_since(self, since: datetime) -> list[VenueFill]: ...


def get_venue(network: Network) -> Venue:
    """Factory. paper -> PaperVenue (no keys). testnet/mainnet -> HyperliquidVenue with ONLY that network's keys."""
    if network == "paper":
        from desk.execution.paper import PaperVenue

        return PaperVenue()
    from desk.execution.hyperliquid import HyperliquidVenue

    return HyperliquidVenue(network)
