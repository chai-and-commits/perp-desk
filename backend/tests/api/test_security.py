"""Audit fixes: domain error mapping, CSRF origin guard, login limiter, default credentials, SSE 404."""
import sys
import types
import uuid

import pytest

from tests.api.conftest import PASSWORD, USER


# ---------------- deps.call error mapping (no DB) ----------------
def _raise(exc):
    def f(*a, **k):
        raise exc
    return f


def test_call_maps_real_oms_and_venue_errors():
    from fastapi import HTTPException

    from desk.api.deps import call
    from desk.execution.hyperliquid import VenueError
    from desk.execution.oms import OMSError, OMSRefused
    from desk.types import IllegalTransition

    for exc, status in [(OMSRefused("kill switch engaged"), 423), (OMSError("no open BTC position"), 409),
                        (IllegalTransition("cancelled -> filled"), 409), (VenueError("timeout"), 502),
                        (ValueError("bad"), 400), (LookupError("x"), 404), (PermissionError("p"), 403)]:
        with pytest.raises(HTTPException) as ei:
            call(_raise(exc))
        assert ei.value.status_code == status, exc
        assert ei.value.detail == str(exc)


def test_call_lets_unknown_errors_through():
    from desk.api.deps import call

    with pytest.raises(RuntimeError):
        call(_raise(RuntimeError("boom")))


@pytest.mark.db
def test_approve_oms_error_is_409_and_audited(db, authed, net, monkeypatch):
    from desk.db import fetch_one
    from desk.execution.oms import OMSError
    from tests.api.test_routes_db import _seed_intent, _seed_run

    intent_id = _seed_intent(_seed_run())
    fake = types.ModuleType("desk.execution.oms")
    fake.approve_intent = _raise(OMSError(f"intent {intent_id} is approved, not pending_approval"))
    monkeypatch.setitem(sys.modules, "desk.execution.oms", fake)
    r = authed.post(f"/api/approvals/{intent_id}/approve", json={})
    assert r.status_code == 409 and "not pending_approval" in r.json()["detail"]
    row = fetch_one("SELECT payload FROM audit_log WHERE action = 'api.approve_failed' "
                    "ORDER BY id DESC LIMIT 1")
    assert row and row["payload"]["intent_id"] == str(intent_id)


@pytest.mark.db
def test_reduce_refused_is_423_and_audited(db, authed, net, monkeypatch):
    from desk.db import fetch_one
    from desk.execution.oms import OMSRefused

    fake = types.ModuleType("desk.execution.oms")
    fake.reduce_position = _raise(OMSRefused("kill switch engaged"))
    monkeypatch.setitem(sys.modules, "desk.execution.oms", fake)
    r = authed.post("/api/positions/BTC/reduce", json={"fraction": 1})
    assert r.status_code == 423 and r.json()["detail"] == "kill switch engaged"
    row = fetch_one("SELECT payload FROM audit_log WHERE action = 'api.reduce_failed' "
                    "ORDER BY id DESC LIMIT 1")
    assert row and row["payload"]["error"] == "kill switch engaged"


# ---------------- CSRF origin guard ----------------
def test_cross_origin_post_rejected(authed):
    r = authed.post("/api/kill/rearm", headers={"Origin": "http://localhost:8080"})
    assert r.status_code == 403 and r.json()["detail"] == "origin not allowed"
    r = authed.post("/api/auth/logout", headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    assert authed.get("/api/auth/me").status_code == 200  # logout did not happen


def test_login_from_foreign_origin_rejected(client):
    r = client.post("/api/auth/login", json={"username": USER, "password": PASSWORD},
                    headers={"Origin": "http://localhost:9999"})
    assert r.status_code == 403


def test_allowed_origin_and_no_origin_pass(client):
    r = client.post("/api/auth/login", json={"username": USER, "password": PASSWORD},
                    headers={"Origin": "http://localhost:3000"})
    assert r.status_code == 200
    assert client.post("/api/auth/logout").status_code == 200  # no Origin (CLI/curl)


def test_get_with_foreign_origin_not_blocked(authed):
    assert authed.get("/api/auth/me", headers={"Origin": "http://localhost:8080"}).status_code == 200


# ---------------- login limiter ----------------
def test_successful_logins_do_not_count_toward_limit(client):
    good = {"username": USER, "password": PASSWORD}
    for _ in range(8):
        assert client.post("/api/auth/login", json=good).status_code == 200


def test_limit_blocks_even_correct_password_after_failures(client):
    for _ in range(5):
        assert client.post("/api/auth/login", json={"username": USER, "password": "bad"}).status_code == 401
    assert client.post("/api/auth/login", json={"username": USER, "password": PASSWORD}).status_code == 429


def test_cookie_secure_flag_from_setting(client, monkeypatch):
    from desk import settings

    monkeypatch.setenv("DESK_COOKIE_SECURE", "true")
    settings.env.cache_clear()
    r = client.post("/api/auth/login", json={"username": USER, "password": PASSWORD})
    assert r.status_code == 200 and "secure" in r.headers["set-cookie"].lower()


# ---------------- default credentials ----------------
@pytest.mark.parametrize("pw,secret,bad", [
    ("change-me", "x" * 40, True),
    ("strong-password", "dev-secret-change-me", True),
    ("strong-password", "change-me-to-a-long-random-string", True),
    ("strong-password", "short", True),
    ("strong-password", "x" * 40, False),
])
def test_insecure_credentials(monkeypatch, pw, secret, bad):
    from desk import settings

    monkeypatch.setenv("DESK_ADMIN_PASSWORD", pw)
    monkeypatch.setenv("DESK_SESSION_SECRET", secret)
    settings.env.cache_clear()
    assert bool(settings.insecure_credentials(settings.env())) is bad


@pytest.mark.parametrize("network,refuses", [("paper", False), ("testnet", True), ("mainnet", True)])
def test_boot_check_refuses_defaults_off_paper(monkeypatch, network, refuses):
    from desk import settings
    from desk.api import main

    monkeypatch.setenv("DESK_ADMIN_PASSWORD", "change-me")
    settings.env.cache_clear()
    monkeypatch.setattr(settings, "active_network", lambda: network)
    if refuses:
        with pytest.raises(main.InsecureCredentials):
            main.check_credentials_for_network()
    else:
        main.check_credentials_for_network()


def test_admin_network_switch_refused_with_defaults(authed, net, monkeypatch):
    from desk import settings

    monkeypatch.setenv("DESK_SESSION_SECRET", "dev-secret-change-me")
    settings.env.cache_clear()
    # the session cookie was signed with the old secret: log in again under the default one
    assert authed.post("/api/auth/login", json={"username": USER, "password": PASSWORD}).status_code == 200
    r = authed.post("/api/admin/network", json={"network": "testnet", "confirm": "testnet"})
    assert r.status_code == 409 and "DESK_SESSION_SECRET" in r.json()["detail"]


# ---------------- SSE ----------------
@pytest.mark.db
def test_run_stream_unknown_run_is_404(db, authed, net):
    r = authed.get(f"/api/runs/{uuid.uuid4()}/stream")
    assert r.status_code == 404


@pytest.mark.db
def test_run_stream_other_network_is_404(db, authed, net):
    from tests.api.test_routes_db import _seed_run

    rid = _seed_run(net="testnet", status="completed")
    assert authed.get(f"/api/runs/{rid}/stream").status_code == 404
