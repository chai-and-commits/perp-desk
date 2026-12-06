import os

import pytest

os.environ["DESK_API_SKIP_STARTUP_SYNC"] = "1"

USER = "op"
PASSWORD = "test-password-123"


@pytest.fixture(autouse=True)
def _operator_env(monkeypatch):
    from desk import settings
    from desk.api import auth

    monkeypatch.setenv("DESK_ADMIN_USER", USER)
    monkeypatch.setenv("DESK_ADMIN_PASSWORD", PASSWORD)
    monkeypatch.setenv("DESK_SESSION_SECRET", "test-secret-" + "x" * 32)
    settings.env.cache_clear()
    auth.reset_rate_limit()
    yield
    settings.env.cache_clear()
    auth.reset_rate_limit()


@pytest.fixture
def net(monkeypatch):
    """Pin the active network so tests do not depend on operator_settings rows."""
    from desk import settings

    monkeypatch.setattr(settings, "active_network", lambda: "paper")
    return "paper"


@pytest.fixture
def client():
    from fastapi.testclient import TestClient

    from desk.api.main import app

    return TestClient(app)


@pytest.fixture
def authed(client):
    r = client.post("/api/auth/login", json={"username": USER, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return client
