import re

import pytest

from tests.api.conftest import PASSWORD, USER

PUBLIC = {("get", "/api/health"), ("post", "/api/auth/login")}


def _routes():
    from desk.api.main import app

    # app.openapi() lists every mounted route (including the chat router when present), so new
    # routes are covered automatically.
    for path, ops in app.openapi()["paths"].items():
        for method in ops:
            yield method, path


def _concrete(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "00000000-0000-0000-0000-000000000000", path).replace(
        "/positions/00000000-0000-0000-0000-000000000000", "/positions/BTC")


def test_route_inventory_matches_contract():
    routes = set(_routes())
    for expected in [("post", "/api/runs"), ("post", "/api/approvals/{intent_id}/approve"),
                     ("post", "/api/kill"), ("post", "/api/admin/network"), ("get", "/api/stream")]:
        assert expected in routes


def test_every_non_get_route_requires_auth(client):
    writes = [(m, p) for m, p in _routes() if m != "get" and (m, p) not in PUBLIC]
    assert len(writes) >= 10
    for method, path in writes:
        r = client.request(method.upper(), _concrete(path), json={})
        assert r.status_code == 401, f"{method} {path} -> {r.status_code}"
        assert r.json() == {"detail": "not authenticated"}


def test_every_get_route_except_health_requires_auth(client):
    for method, path in _routes():
        if method == "get" and (method, path) not in PUBLIC:
            r = client.get(_concrete(path))
            assert r.status_code == 401, f"GET {path} -> {r.status_code}"


def test_forged_cookie_rejected(client):
    client.cookies.set("desk_session", "eyJ1Ijoib3AifQ.forged.sig")
    assert client.get("/api/auth/me").status_code == 401


def test_login_sets_httponly_cookie_and_me_works(client):
    r = client.post("/api/auth/login", json={"username": USER, "password": PASSWORD})
    assert r.status_code == 200
    cookie = r.headers["set-cookie"]
    assert "desk_session=" in cookie and "HttpOnly" in cookie and "samesite=lax" in cookie.lower()
    assert "Max-Age=43200" in cookie
    me = client.get("/api/auth/me")
    assert me.status_code == 200 and me.json()["user"] == USER


def test_wrong_password_and_logout(client):
    assert client.post("/api/auth/login", json={"username": USER, "password": "nope"}).status_code == 401
    assert client.post("/api/auth/login", json={"username": USER, "password": PASSWORD}).status_code == 200
    assert client.post("/api/auth/logout").status_code == 200
    assert client.get("/api/auth/me").status_code == 401


def test_login_rate_limited_after_five_attempts(client):
    codes = [client.post("/api/auth/login", json={"username": USER, "password": "bad"}).status_code
             for _ in range(6)]
    assert codes[:5] == [401] * 5
    assert codes[5] == 429


def test_token_for_other_user_is_void():
    from desk.api.auth import issue_token, read_token

    assert read_token(issue_token(USER)) == USER
    assert read_token(issue_token("someone-else")) is None


@pytest.mark.parametrize("body", [{"fraction": 0}, {"fraction": 1.5}, {"fraction": -0.1}, {}])
def test_reduce_fraction_validated(authed, net, body):
    r = authed.post("/api/positions/BTC/reduce", json=body)
    assert r.status_code == 422
    assert "detail" in r.json()


def test_symbol_allowlist(authed, net):
    r = authed.post("/api/positions/DOGE/reduce", json={"fraction": 0.5})
    assert r.status_code == 400 and "allowlist" in r.json()["detail"]


def test_approve_notional_must_be_positive(authed, net):
    r = authed.post("/api/approvals/00000000-0000-0000-0000-000000000000/approve", json={"notional_usd": 0})
    assert r.status_code == 422


def test_missing_dependency_returns_503(authed, net, monkeypatch):
    import sys

    monkeypatch.setitem(sys.modules, "desk.agents.pipeline", None)  # import -> ImportError
    r = authed.post("/api/runs", json={"symbol": "BTC"})
    assert r.status_code == 503
    assert r.json()["detail"] == "desk.agents.pipeline not available"


def test_admin_confirm_text_required(authed, net):
    r = authed.post("/api/admin/unlock-mainnet", json={"confirm": "unlock"})
    assert r.status_code == 400
    r = authed.post("/api/admin/network", json={"network": "mainnet", "confirm": "testnet"})
    assert r.status_code == 400
