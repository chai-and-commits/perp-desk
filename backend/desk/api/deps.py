"""Shared helpers for API routes: JSON conversion, lazy dependency imports, error mapping, audit."""
from __future__ import annotations

import importlib
from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel

from desk.log import get_logger

log = get_logger("desk.api")


def jsonable(obj: Any) -> Any:
    """Decimal -> float, datetime -> ISO-8601 UTC, UUID -> str, recursively."""
    if obj is None or isinstance(obj, (bool, int, float, str)):
        return obj
    if isinstance(obj, Decimal):
        return float(obj)
    if isinstance(obj, datetime):
        if obj.tzinfo is not None:
            obj = obj.astimezone(UTC)
        return obj.isoformat()
    if isinstance(obj, date):
        return obj.isoformat()
    if isinstance(obj, UUID):
        return str(obj)
    if isinstance(obj, BaseModel):
        return jsonable(obj.model_dump(mode="json"))
    if isinstance(obj, dict):
        return {str(k): jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [jsonable(v) for v in obj]
    if hasattr(obj, "__dataclass_fields__"):
        from dataclasses import asdict

        return jsonable(asdict(obj))
    if hasattr(obj, "value"):  # Enum
        return jsonable(obj.value)
    return str(obj)


def need(module: str) -> Any:
    """Import a module built by another area lazily. Missing -> 503 so the app still boots."""
    try:
        return importlib.import_module(module)
    except ImportError as e:
        log.warning("api.dependency_missing", module=module, error=str(e))
        raise HTTPException(status_code=503, detail=f"{module} not available") from e


def need_attr(module: str, name: str) -> Callable:
    mod = need(module)
    fn = getattr(mod, name, None)
    if fn is None:
        raise HTTPException(status_code=503, detail=f"{module}.{name} not available")
    return fn


# Domain exceptions from other areas, matched by class name so this module never imports them
# (most specific first). OMSRefused = kill switch / locked network; OMSError = bad state or input;
# VenueError = the exchange failed.
_DOMAIN_ERRORS: tuple[tuple[str, int, str], ...] = (
    ("OMSRefused", 423, "refused"),
    ("IllegalTransition", 409, "illegal order state transition"),
    ("OMSError", 409, "order request failed"),
    ("VenueError", 502, "venue error"),
)


def _domain_status(e: Exception) -> tuple[int, str] | None:
    names = {c.__name__ for c in type(e).__mro__}
    for name, status, default in _DOMAIN_ERRORS:
        if name in names:
            return status, default
    return None


def call(fn: Callable, *args: Any, **kwargs: Any) -> Any:
    """Run a domain function and map its exceptions to HTTP errors with a JSON {detail}."""
    try:
        return fn(*args, **kwargs)
    except HTTPException:
        raise
    except Exception as e:
        mapped = _domain_status(e)
        if mapped is not None:
            raise HTTPException(status_code=mapped[0], detail=str(e) or mapped[1]) from e
        if isinstance(e, PermissionError):
            raise HTTPException(status_code=403, detail=str(e) or "forbidden") from e
        if isinstance(e, LookupError):
            raise HTTPException(status_code=404, detail=str(e) or "not found") from e
        if isinstance(e, ValueError):
            raise HTTPException(status_code=400, detail=str(e) or "invalid request") from e
        raise


def network() -> str:
    from desk.settings import active_network

    return active_network()


def actor_for(user: str) -> str:
    return f"operator:{user}"


def audit_api(action: str, user: str, payload: dict | None = None, net: str | None = None,
              run_id: UUID | None = None, order_id: UUID | None = None) -> None:
    """API-level audit row. Domain functions audit their own effects; this records the request itself."""
    try:
        from desk.audit import audit

        audit(net or network(), actor_for(user), f"api.{action}", jsonable(payload or {}),
              run_id=run_id, order_id=order_id)
    except Exception as e:  # never let an audit failure mask the real response
        log.error("api.audit_failed", action=action, error=str(e))


def normalize_result(result: Any, net: str) -> dict:
    """Domain functions may return a dict, a pydantic model, a tuple (order_id, gate) or a bare id."""
    if isinstance(result, tuple) and len(result) == 2:
        out: dict = {"order_id": result[0], "gate": result[1]}
    elif isinstance(result, (UUID, str)):
        out = {"order_id": result}
    elif result is None:
        out = {}
    elif isinstance(result, dict):
        out = dict(result)
    else:
        converted = jsonable(result)
        out = converted if isinstance(converted, dict) else {"result": converted}
    out.setdefault("network", net)
    return jsonable(out)
