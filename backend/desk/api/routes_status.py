"""Health, status bar, limits, data health and as-of market data."""
from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Query

from desk import settings
from desk.api.deps import jsonable, network
from desk.db import fetch_all, fetch_one

public_router = APIRouter(prefix="/api", tags=["status"])
router = APIRouter(prefix="/api", tags=["status"])


def _llm_provider_ok() -> bool:
    """True when every provider used by the active model profile has an API key configured."""
    try:
        prof = settings.models_yaml()["profiles"][settings.active_model_profile()]
        providers = {prof["default"]["provider"]} | {r["provider"] for r in (prof.get("roles") or {}).values()}
        e = settings.env()
        keys = {"groq": e.groq_api_key, "openrouter": e.openrouter_api_key, "anthropic": e.anthropic_api_key}
        return all(keys.get(p) is not None and keys[p].get_secret_value() for p in providers)
    except Exception:
        return False


@public_router.get("/health")
def health() -> dict:
    try:
        fetch_one("SELECT 1 AS ok")
        db_ok = True
    except Exception:
        db_ok = False
    return {"ok": db_ok, "db": db_ok, "llm_provider_ok": _llm_provider_ok()}


def feeds_summary() -> list[dict]:
    rows = fetch_all(
        "SELECT feed, symbol, status, last_msg_at, "
        "EXTRACT(EPOCH FROM (now() - last_msg_at)) AS age_s FROM feed_status ORDER BY feed, symbol"
    )
    return jsonable(rows)


def open_gaps() -> list[dict]:
    return jsonable(fetch_all(
        "SELECT id, dataset, symbol, gap_start, gap_end, detected_at FROM data_gaps "
        "WHERE resolved_at IS NULL ORDER BY gap_start"
    ))


def desk_state(net: str) -> dict:
    row = fetch_one("SELECT * FROM desk_state WHERE network = :n", {"n": net})
    return row or {"network": net, "kill_engaged": False, "trading_unlocked": net != "mainnet",
                   "mode": "approval"}


@router.get("/status")
def status() -> dict:
    net = network()
    st = desk_state(net)
    mainnet = desk_state("mainnet")
    n_gaps = fetch_one("SELECT count(*) AS n FROM data_gaps WHERE resolved_at IS NULL")
    mode = st["mode"]
    if net == "mainnet" and settings.network_config("mainnet").force_approval_mode:
        mode = "approval"
    return jsonable({
        "network": net,
        "model_profile": settings.active_model_profile(),
        "kill_engaged": bool(st["kill_engaged"]),
        "trading_unlocked": bool(st["trading_unlocked"]),
        "mode": mode,
        "mainnet_locked": not bool(mainnet["trading_unlocked"]),
        "feeds": feeds_summary(),
        "open_gaps": int(n_gaps["n"]) if n_gaps else 0,
        "symbols": settings.symbols(),
    })


@router.get("/limits")
def limits() -> dict:
    net = network()
    cfg = settings.network_config(net)
    return {"network": net, "limits": cfg.limits.model_dump(), "starts_locked": cfg.starts_locked,
            "force_approval_mode": cfg.force_approval_mode}


@router.get("/data/health")
def data_health() -> dict:
    try:
        from desk.data.health import feed_health

        result = feed_health()
        if isinstance(result, dict):
            return jsonable(result)
    except ImportError:
        pass  # data area not merged yet: read the same tables directly
    return {"feeds": feeds_summary(), "gaps": open_gaps()}


def _parse_as_of(as_of: datetime | None) -> datetime:
    if as_of is None:
        return datetime.now(UTC)
    return as_of if as_of.tzinfo else as_of.replace(tzinfo=UTC)


def check_symbol(symbol: str) -> str:
    s = symbol.upper()
    if s not in settings.symbols():
        raise HTTPException(status_code=400, detail=f"symbol {symbol} not in allowlist {settings.symbols()}")
    return s


@router.get("/market/{symbol}")
def market(symbol: str, as_of: datetime | None = Query(default=None),
           interval: str = Query(default="1h"), lookback: int = Query(default=72, ge=1, le=1000)) -> dict:
    sym = check_symbol(symbol)
    t = _parse_as_of(as_of)
    try:
        from desk.data import tools
    except ImportError:
        raise HTTPException(status_code=503, detail="desk.data.tools not available")
    return jsonable({
        "symbol": sym,
        "as_of": t,
        "snapshot": tools.get_snapshot(sym, t),
        "funding": tools.get_funding_history(sym, as_of=t),
        "candles": tools.get_candles(sym, as_of=t, interval=interval, lookback=lookback),
    })
