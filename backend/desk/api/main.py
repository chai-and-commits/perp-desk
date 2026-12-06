"""FastAPI app (port 8000). Run: uvicorn desk.api.main:app --port 8000

Every route requires the `desk_session` cookie except /api/health and /api/auth/login: the auth
dependency is attached at router-include time, so a new route cannot forget it.
"""
from __future__ import annotations

import asyncio
import os
import threading
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from desk.api import auth, routes_control, routes_history, routes_runs, routes_status, routes_trading
from desk.api.auth import require_user
from desk.log import configure, get_logger
from desk.settings import env

log = get_logger("desk.api")

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def _startup_reconcile() -> None:
    try:
        from desk.execution.sync import run_startup
        from desk.settings import active_network

        run_startup(active_network())
        log.info("api.startup_reconcile_done")
    except ImportError:
        log.warning("api.startup_reconcile_skipped", reason="desk.execution.sync not available")
    except Exception as e:  # never block boot on reconcile
        log.error("api.startup_reconcile_failed", error=str(e))


class InsecureCredentials(RuntimeError):
    pass


def check_credentials_for_network() -> None:
    """Shipped placeholder credentials are tolerated on paper only; on testnet/mainnet the API refuses to boot."""
    from desk.settings import active_network, env, insecure_credentials

    problems = insecure_credentials(env())
    if not problems:
        return
    net = active_network()
    log.error("api.insecure_credentials", network=net, problems=problems)
    if net != "paper":
        raise InsecureCredentials(
            f"refusing to start on {net}: {'; '.join(problems)}. Set them in .env (see .env.example).")


@asynccontextmanager
async def lifespan(app: FastAPI):
    configure()
    check_credentials_for_network()
    try:
        from desk.db import migrate

        applied = migrate()
        log.info("api.migrated", applied=applied)
    except Exception as e:
        log.error("api.migrate_failed", error=str(e))
    if os.environ.get("DESK_API_SKIP_STARTUP_SYNC") != "1":
        threading.Thread(target=_startup_reconcile, name="startup-reconcile", daemon=True).start()
    # the worker publishes fill / order.update in its own process; bring them onto this process's bus
    listener = None
    if os.environ.get("DESK_EVENTS_PG", "1") != "0":
        from desk.events import listen

        listener = asyncio.create_task(listen(), name="desk-events-listen")
    try:
        yield
    finally:
        if listener is not None:
            listener.cancel()
            try:
                await listener
            except asyncio.CancelledError:
                pass


def create_app() -> FastAPI:
    app = FastAPI(title="perp-desk API", version="0.1.0", lifespan=lifespan)
    @app.middleware("http")
    async def _csrf_origin_check(request: Request, call_next):
        # Same-site CSRF guard: SameSite=Lax treats every localhost port as the same site, so a page on
        # another local port could POST here with the operator's cookie. Browsers always send Origin on
        # cross-origin POSTs; reject state-changing requests from any origin not explicitly allowed.
        # Requests without Origin (CLI, curl, server-side callers) are not browser CSRF and pass.
        if request.method not in SAFE_METHODS:
            origin = request.headers.get("origin")
            if origin is not None and origin.rstrip("/") not in env().allowed_origins():
                log.warning("api.csrf_rejected", path=request.url.path, origin=origin)
                return JSONResponse(status_code=403, content={"detail": "origin not allowed"})
        return await call_next(request)

    app.add_middleware(
        CORSMiddleware, allow_origins=sorted(env().allowed_origins()), allow_credentials=True,
        allow_methods=["*"], allow_headers=["*"],
    )

    # public
    app.include_router(routes_status.public_router)
    app.include_router(auth.public_router)
    # everything else requires the operator session
    authed = [Depends(require_user)]
    for r in (auth.router, routes_status.router, routes_runs.router, routes_trading.router,
              routes_history.router, routes_control.router):
        app.include_router(r, dependencies=authed)
    try:
        from desk.chat.router import router as chat_router

        app.include_router(chat_router, prefix="/api", dependencies=authed)
    except ImportError:
        log.warning("api.chat_router_missing")

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError):
        errs = exc.errors()
        msg = "; ".join(f"{'.'.join(str(p) for p in e.get('loc', []) if p != 'body')}: {e.get('msg')}"
                        for e in errs) or "invalid request"
        return JSONResponse(status_code=422, content={"detail": msg, "errors": _safe(errs)})

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):
        log.error("api.unhandled", path=request.url.path, error=str(exc), error_type=type(exc).__name__)
        return JSONResponse(status_code=500, content={"detail": "internal error"})

    return app


def _safe(errs: list) -> list:
    return [{"loc": [str(p) for p in e.get("loc", [])], "msg": str(e.get("msg"))} for e in errs]


app = create_app()

