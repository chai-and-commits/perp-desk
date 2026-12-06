"""Paper venue (C4): simulated fills against live or recorded marks, state persisted in Postgres.

No keys needed. Marks: latest market_snapshots row if fresher than 15s, else Hyperliquid public REST.
Resting orders and funding are evaluated lazily (account/open_orders/fills_since/place_order) and via
`match_resting()` for a worker.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable

import httpx
from sqlalchemy.engine import Connection

from desk.audit import audit
from desk.db import execute, fetch_all, fetch_one, tx
from desk.execution.venue import (
    AssetRules, VenueAccount, VenueFill, VenueOpenOrder, VenueOrderAck, VenueOrderRequest, VenuePosition,
)
from desk.log import get_logger
from desk.settings import network_config
from desk.types import Network

log = get_logger("desk.execution.paper")

SLIPPAGE = 0.0002          # 2 bps on market fills
TAKER_FEE = 0.00045
MAKER_FEE = 0.00015
FRESH_S = 15
HL_INFO = "https://api.hyperliquid.xyz/info"
DEFAULT_RULES = {
    "BTC": AssetRules("BTC", 5, 40),
    "ETH": AssetRules("ETH", 4, 25),
    "SOL": AssetRules("SOL", 2, 20),
}

MarkProvider = Callable[[str], tuple[float, datetime]]


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _f(x) -> float | None:
    return None if x is None else float(x)


class PaperVenue:
    network: Network = "paper"

    def __init__(self, mark_provider: MarkProvider | None = None,
                 funding_provider: Callable[[str], float] | None = None,
                 now: Callable[[], datetime] | None = None) -> None:
        self._mark_provider = mark_provider
        self._funding_provider = funding_provider
        self._now = now or _utcnow
        self._rules = dict(DEFAULT_RULES)

    # ------------------------------------------------------------------ market data
    def asset_rules(self, symbol: str) -> AssetRules:
        if symbol not in self._rules:
            raise ValueError(f"unsupported symbol {symbol}")
        return self._rules[symbol]

    def refresh_rules(self) -> None:
        """Optional: refresh szDecimals/maxLeverage from public meta."""
        r = httpx.post(HL_INFO, json={"type": "meta"}, timeout=5.0)
        r.raise_for_status()
        for a in r.json()["universe"]:
            if a["name"] in self._rules:
                self._rules[a["name"]] = AssetRules(a["name"], int(a["szDecimals"]), float(a["maxLeverage"]))

    def mark_price(self, symbol: str) -> tuple[float, datetime]:
        if self._mark_provider is not None:
            return self._mark_provider(symbol)
        row = fetch_one(
            "SELECT mark_px, ts FROM market_snapshots WHERE symbol=:s ORDER BY ts DESC LIMIT 1", {"s": symbol})
        now = self._now()
        if row and (now - row["ts"]).total_seconds() <= FRESH_S:
            return float(row["mark_px"]), row["ts"]
        r = httpx.post(HL_INFO, json={"type": "allMids"}, timeout=5.0)
        r.raise_for_status()
        mids = r.json()
        if symbol not in mids:
            raise RuntimeError(f"no mark for {symbol}")
        return float(mids[symbol]), now

    def _funding_rate(self, symbol: str) -> float:
        if self._funding_provider is not None:
            return self._funding_provider(symbol)
        row = fetch_one("SELECT funding_rate FROM market_snapshots WHERE symbol=:s AND funding_rate IS NOT NULL "
                        "ORDER BY ts DESC LIMIT 1", {"s": symbol})
        return float(row["funding_rate"]) if row else 0.0

    # ------------------------------------------------------------------ internals
    def _begin(self, conn: Connection) -> None:
        """Ensure the account row exists and take the account lock for this transaction."""
        start = float(network_config("paper").starting_equity_usd)
        execute("INSERT INTO paper_account (id, cash, last_funding_ts) VALUES (1, :c, :t) "
                "ON CONFLICT DO NOTHING", {"c": start, "t": self._now()}, conn)
        fetch_all("SELECT 1 FROM paper_account WHERE id=1 FOR UPDATE", conn=conn)

    def _position(self, conn: Connection, symbol: str) -> dict | None:
        return fetch_one("SELECT * FROM paper_positions WHERE symbol=:s AND size<>0", {"s": symbol}, conn)

    def _accrue_funding(self, conn: Connection) -> None:
        acct = fetch_one("SELECT last_funding_ts FROM paper_account WHERE id=1", conn=conn)
        now = self._now()
        positions = fetch_all("SELECT * FROM paper_positions WHERE size<>0", conn=conn)
        if not positions:
            execute("UPDATE paper_account SET last_funding_ts=:t", {"t": now}, conn)
            return
        hours = int((now - acct["last_funding_ts"]).total_seconds() // 3600)
        if hours <= 0:
            return
        total = 0.0
        for p in positions:
            mark, _ = self.mark_price(p["symbol"])
            pay = float(p["size"]) * mark * self._funding_rate(p["symbol"]) * hours  # + = paid
            total += pay
            execute("UPDATE paper_positions SET funding_paid=funding_paid+:f WHERE symbol=:s",
                    {"f": pay, "s": p["symbol"]}, conn)
        execute("UPDATE paper_account SET cash=cash-:t, "
                "last_funding_ts=last_funding_ts + make_interval(hours => :h)", {"t": total, "h": hours}, conn)

    def _apply_fill(self, conn: Connection, order: dict, px: float, size: float, fee_rate: float) -> None:
        sym, side = order["symbol"], order["side"]
        signed = size if side == "buy" else -size
        pos = self._position(conn, sym)
        s = float(pos["size"]) if pos else 0.0
        e = float(pos["entry_px"]) if pos else 0.0
        pnl = 0.0
        if s == 0 or (s > 0) == (signed > 0):
            new_s = s + signed
            new_e = (abs(s) * e + size * px) / abs(new_s)
        else:
            closed = min(size, abs(s))
            pnl = closed * (px - e) * (1 if s > 0 else -1)
            new_s = s + signed
            new_e = e if abs(new_s) > 1e-12 and (new_s > 0) == (s > 0) else px
        if abs(new_s) < 1e-12:
            new_s = 0.0
        fee = size * px * fee_rate
        execute(
            "INSERT INTO paper_positions (symbol, size, entry_px, realized_pnl, funding_paid) "
            "VALUES (:s, :sz, :e, :pnl, 0) ON CONFLICT (symbol) DO UPDATE SET size=:sz, entry_px=:e, "
            "realized_pnl=paper_positions.realized_pnl+:pnl, updated_at=now(), "
            "funding_paid=CASE WHEN CAST(:flat AS BOOLEAN) THEN 0 ELSE paper_positions.funding_paid END",
            {"s": sym, "sz": new_s, "e": new_e if new_s else 0.0, "pnl": pnl, "flat": s == 0}, conn)
        execute("UPDATE paper_account SET cash=cash+:d", {"d": pnl - fee}, conn)
        filled = float(order["filled_size"]) + size
        avg = (float(order["avg_px"] or 0.0) * float(order["filled_size"]) + px * size) / filled
        execute("UPDATE paper_orders SET status='filled', filled_size=:f, avg_px=:a, updated_at=now() WHERE id=:i",
                {"f": filled, "a": avg, "i": order["id"]}, conn)
        execute("INSERT INTO paper_fills (order_id, cloid, symbol, side, px, size, fee_usd, closed_pnl, ts) "
                "VALUES (:o, :c, :s, :sd, :px, :sz, :fee, :pnl, :ts)",
                {"o": order["id"], "c": order["cloid"], "s": sym, "sd": side, "px": px, "sz": size,
                 "fee": fee, "pnl": pnl if pnl else None, "ts": self._now()}, conn)
        audit("paper", "paper_venue", "fill", {"cloid": order["cloid"], "symbol": sym, "side": side,
                                               "px": px, "size": size, "fee": fee}, conn=conn)

    @staticmethod
    def _slipped(side: str, mark: float) -> float:
        return mark * (1 + SLIPPAGE) if side == "buy" else mark * (1 - SLIPPAGE)

    def _reduce_clip(self, conn: Connection, o: dict) -> float:
        """Size allowed for a reduce-only order (0 if it would not reduce)."""
        pos = self._position(conn, o["symbol"])
        if not pos:
            return 0.0
        s = float(pos["size"])
        if (o["side"] == "buy") == (s > 0):
            return 0.0
        return min(float(o["size"]), abs(s))

    @staticmethod
    def _ack(o: dict) -> VenueOrderAck:
        status = {"filled": "filled", "resting": "acknowledged"}.get(o["status"], "rejected")
        err = o["error"] or (o["status"] if status == "rejected" else None)
        return VenueOrderAck(
            client_order_id=o["cloid"], status=status, venue_order_id=f"paper-{o['id']}",
            filled_size=float(o["filled_size"]), avg_px=_f(o["avg_px"]), error=err, acked_at=o["updated_at"])

    @staticmethod
    def _finish(conn: Connection, order_id: int, status: str, error: str | None = None) -> None:
        execute("UPDATE paper_orders SET status=:s, error=:e, updated_at=now() WHERE id=:i",
                {"s": status, "e": error, "i": order_id}, conn)

    def _match(self, conn: Connection) -> int:
        n = 0
        for o in fetch_all("SELECT * FROM paper_orders WHERE status='resting' ORDER BY id", conn=conn):
            mark, _ = self.mark_price(o["symbol"])
            side, typ = o["side"], o["order_type"]
            if typ == "limit":
                lp = float(o["limit_px"])
                hit = mark <= lp if side == "buy" else mark >= lp
                px, fee = lp, MAKER_FEE
            else:
                tp = float(o["trigger_px"])
                if typ == "stop_market":
                    hit = mark <= tp if side == "sell" else mark >= tp
                else:
                    hit = mark >= tp if side == "sell" else mark <= tp
                px, fee = self._slipped(side, mark), TAKER_FEE
            if not hit:
                continue
            size = float(o["size"])
            if o["reduce_only"]:
                size = self._reduce_clip(conn, o)
                if size <= 0:
                    self._finish(conn, o["id"], "cancelled", "reduce_only with no position")
                    continue
            self._apply_fill(conn, o, px, size, fee)
            n += 1
        return n

    # ------------------------------------------------------------------ public
    def match_resting(self) -> int:
        """Evaluate resting limit/trigger orders against current marks. Returns number filled."""
        with tx() as conn:
            self._begin(conn)
            self._accrue_funding(conn)
            return self._match(conn)

    def place_order(self, req: VenueOrderRequest) -> VenueOrderAck:
        with tx() as conn:
            self._begin(conn)
            existing = fetch_one("SELECT * FROM paper_orders WHERE cloid=:c", {"c": req.client_order_id}, conn)
            if existing:
                return self._ack(existing)
            self._accrue_funding(conn)
            self._match(conn)
            return self._ack(self._insert(conn, req))

    def _insert(self, conn: Connection, req: VenueOrderRequest) -> dict:
        trigger = req.order_type in ("stop_market", "take_profit_market")
        reduce_only = req.reduce_only or trigger
        o = fetch_one(
            "INSERT INTO paper_orders (cloid, symbol, side, size, limit_px, trigger_px, order_type, tif, "
            "reduce_only, status) VALUES (:c, :s, :sd, :sz, :lp, :tp, :ot, :tif, :ro, 'resting') RETURNING *",
            {"c": req.client_order_id, "s": req.symbol, "sd": req.side, "sz": req.size, "lp": req.limit_px,
             "tp": req.trigger_px, "ot": req.order_type, "tif": req.tif, "ro": reduce_only}, conn)

        def reload() -> dict:
            return fetch_one("SELECT * FROM paper_orders WHERE id=:i", {"i": o["id"]}, conn)

        def reject(msg: str, status: str = "rejected") -> dict:
            self._finish(conn, o["id"], status, msg)
            audit("paper", "paper_venue", "reject_order", {"cloid": req.client_order_id, "reason": msg},
                  conn=conn)
            return reload()

        if req.symbol not in self._rules:
            return reject(f"unsupported symbol {req.symbol}")
        if req.size <= 0:
            return reject("size must be positive")
        if req.order_type == "limit" and not req.limit_px:
            return reject("limit order needs limit_px")
        if trigger and not req.trigger_px:
            return reject("trigger order needs trigger_px")
        mark, _ = self.mark_price(req.symbol)
        min_notional = self._rules[req.symbol].min_notional_usd
        if req.size * (req.limit_px or req.trigger_px or mark) < min_notional:
            return reject("below minimum notional $10")
        size = req.size
        if reduce_only and not trigger:
            size = self._reduce_clip(conn, o)
            if size <= 0:
                return reject("reduce_only order would not reduce position")
            if size * (req.limit_px or mark) < min_notional:
                return reject("below minimum notional $10")
        elif trigger and self._reduce_clip(conn, o) <= 0:
            return reject("reduce_only trigger order has no position to reduce")

        if req.order_type == "market":
            self._apply_fill(conn, o, self._slipped(req.side, mark), size, TAKER_FEE)
        elif req.order_type == "limit":
            marketable = mark <= req.limit_px if req.side == "buy" else mark >= req.limit_px
            if marketable and req.tif == "Alo":
                return reject("post-only order would cross")
            if marketable:
                px = self._slipped(req.side, mark)
                px = min(px, req.limit_px) if req.side == "buy" else max(px, req.limit_px)
                self._apply_fill(conn, o, px, size, TAKER_FEE)
            elif req.tif == "Ioc":
                return reject("ioc order not marketable (expired)", "expired")
            elif size != req.size:
                execute("UPDATE paper_orders SET size=:s WHERE id=:i", {"s": size, "i": o["id"]}, conn)
        # trigger orders rest; _match evaluates them on the next lazy call
        audit("paper", "paper_venue", "place_order",
              {"cloid": req.client_order_id, "symbol": req.symbol, "side": req.side, "size": size,
               "type": req.order_type}, conn=conn)
        return reload()

    def cancel(self, symbol: str, client_order_id: str) -> bool:
        with tx() as conn:
            self._begin(conn)
            n = execute("UPDATE paper_orders SET status='cancelled', updated_at=now() "
                        "WHERE cloid=:c AND symbol=:s AND status='resting'",
                        {"c": client_order_id, "s": symbol}, conn)
            if n:
                audit("paper", "paper_venue", "cancel", {"cloid": client_order_id}, conn=conn)
            return n > 0

    def cancel_all(self) -> int:
        with tx() as conn:
            self._begin(conn)
            n = execute("UPDATE paper_orders SET status='cancelled', updated_at=now() WHERE status='resting'",
                        conn=conn)
            audit("paper", "paper_venue", "cancel_all", {"count": n}, conn=conn)
            return n

    def get_order_by_cloid(self, client_order_id: str) -> dict | None:
        o = fetch_one("SELECT * FROM paper_orders WHERE cloid=:c", {"c": client_order_id})
        if not o:
            return None
        return {
            "client_order_id": o["cloid"], "venue_order_id": f"paper-{o['id']}", "symbol": o["symbol"],
            "side": o["side"], "size": float(o["size"]), "filled_size": float(o["filled_size"]),
            "avg_px": _f(o["avg_px"]), "limit_px": _f(o["limit_px"]), "trigger_px": _f(o["trigger_px"]),
            "order_type": o["order_type"], "reduce_only": o["reduce_only"], "status": o["status"],
            "error": o["error"],
        }

    def open_orders(self) -> list[VenueOpenOrder]:
        self.match_resting()
        return [
            VenueOpenOrder(client_order_id=o["cloid"], venue_order_id=f"paper-{o['id']}", symbol=o["symbol"],
                           side=o["side"], size=float(o["size"]) - float(o["filled_size"]),
                           limit_px=_f(o["limit_px"]), trigger_px=_f(o["trigger_px"]),
                           reduce_only=o["reduce_only"], order_type=o["order_type"])
            for o in fetch_all("SELECT * FROM paper_orders WHERE status='resting' ORDER BY id")
        ]

    def account(self) -> VenueAccount:
        self.match_resting()
        cash = float(fetch_one("SELECT cash FROM paper_account WHERE id=1")["cash"])
        rows = fetch_all("SELECT * FROM paper_positions WHERE size<>0 ORDER BY symbol")
        marks = {r["symbol"]: self.mark_price(r["symbol"])[0] for r in rows}
        equity = cash + sum(float(r["size"]) * (marks[r["symbol"]] - float(r["entry_px"])) for r in rows)
        positions: list[VenuePosition] = []
        margin = 0.0
        for r in rows:
            s, e, m = float(r["size"]), float(r["entry_px"]), marks[r["symbol"]]
            lev = min(self._rules[r["symbol"]].max_leverage, max(1.0, abs(s) * m / max(equity, 1.0)))
            liq = e * (1 - 0.9 / lev) if s > 0 else e * (1 + 0.9 / lev)
            margin += abs(s) * m / lev
            positions.append(VenuePosition(
                symbol=r["symbol"], size=s, entry_px=e, mark_px=m, liquidation_px=liq,
                unrealized_pnl=s * (m - e), leverage=lev, funding_paid=float(r["funding_paid"])))
        return VenueAccount(network="paper", address=None, equity_usd=equity, margin_used=margin,
                            withdrawable=max(0.0, equity - margin), positions=positions)

    def fills_since(self, since: datetime) -> list[VenueFill]:
        self.match_resting()
        return [
            VenueFill(venue_fill_id=f"paper-fill-{f['id']}", client_order_id=f["cloid"],
                      venue_order_id=f"paper-{f['order_id']}", symbol=f["symbol"], side=f["side"],
                      px=float(f["px"]), size=float(f["size"]), fee_usd=float(f["fee_usd"]),
                      closed_pnl=_f(f["closed_pnl"]), ts=f["ts"])
            for f in fetch_all("SELECT * FROM paper_fills WHERE ts > :t ORDER BY id", {"t": since})
        ]
