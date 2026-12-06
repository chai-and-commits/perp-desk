"""Single-operator auth: env credentials, itsdangerous-signed httpOnly cookie `desk_session` (12h)."""
from __future__ import annotations

import hmac
import threading
import time
from collections import defaultdict, deque

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from pydantic import BaseModel, Field

from desk.settings import env

COOKIE = "desk_session"
MAX_AGE_S = 12 * 3600
LOGIN_LIMIT = 5        # attempts
LOGIN_WINDOW_S = 60.0  # per client per minute

_attempts: dict[str, deque] = defaultdict(deque)
_attempts_lock = threading.Lock()


def _serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(env().desk_session_secret.get_secret_value(), salt="desk-session")


def issue_token(username: str) -> str:
    return _serializer().dumps({"u": username})


def read_token(token: str) -> str | None:
    try:
        data = _serializer().loads(token, max_age=MAX_AGE_S)
    except (BadSignature, SignatureExpired):
        return None
    user = data.get("u") if isinstance(data, dict) else None
    # Single-operator desk: a cookie for any other name (e.g. after the admin user is renamed) is void.
    if not user or not hmac.compare_digest(str(user), env().desk_admin_user):
        return None
    return user


def require_user(request: Request) -> str:
    token = request.cookies.get(COOKIE)
    user = read_token(token) if token else None
    if not user:
        raise HTTPException(status_code=401, detail="not authenticated")
    request.state.user = user
    return user


def _prune(q: deque, now: float) -> None:
    while q and now - q[0] > LOGIN_WINDOW_S:
        q.popleft()


def _rate_limited(key: str) -> bool:
    """True when this client already has LOGIN_LIMIT failed attempts in the window."""
    now = time.monotonic()
    with _attempts_lock:
        q = _attempts[key]
        _prune(q, now)
        return len(q) >= LOGIN_LIMIT


def _record_failure(key: str) -> None:
    now = time.monotonic()
    with _attempts_lock:
        q = _attempts[key]
        _prune(q, now)
        q.append(now)


def reset_rate_limit() -> None:
    with _attempts_lock:
        _attempts.clear()


def check_credentials(username: str, password: str) -> bool:
    e = env()
    user_ok = hmac.compare_digest(username.encode(), e.desk_admin_user.encode())
    pw_ok = hmac.compare_digest(password.encode(), e.desk_admin_password.get_secret_value().encode())
    return user_ok and pw_ok


class LoginBody(BaseModel):
    username: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=1, max_length=500)


public_router = APIRouter(prefix="/api/auth", tags=["auth"])
router = APIRouter(prefix="/api/auth", tags=["auth"])


@public_router.post("/login")
def login(body: LoginBody, request: Request, response: Response) -> dict:
    client = request.client.host if request.client else "unknown"
    if _rate_limited(client):
        raise HTTPException(status_code=429, detail="too many login attempts, wait a minute")
    if not check_credentials(body.username, body.password):
        _record_failure(client)
        _audit_login(body.username, ok=False)
        raise HTTPException(status_code=401, detail="invalid credentials")
    response.set_cookie(
        COOKIE, issue_token(body.username), max_age=MAX_AGE_S, httponly=True, samesite="lax",
        secure=env().desk_cookie_secure or request.url.scheme == "https", path="/",
    )
    _audit_login(body.username, ok=True)
    return {"ok": True, "user": body.username}


@router.post("/logout")
def logout(response: Response, user: str = Depends(require_user)) -> dict:
    # Known gap: tokens are stateless, so a copied cookie stays valid until it expires (MAX_AGE_S).
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


@router.get("/me")
def me(user: str = Depends(require_user)) -> dict:
    return {"user": user, "role": "admin"}


def _audit_login(username: str, ok: bool) -> None:
    from desk.api.deps import audit_api

    # never record attempted credentials: a failed "username" may be a password pasted in the wrong box
    if ok:
        audit_api("login", username, {"username": username})
    else:
        audit_api("login_failed", "anonymous", {})
