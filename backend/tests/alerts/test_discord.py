import httpx
import pytest
from pydantic import SecretStr

from desk import alerts
from desk.alerts import discord
from desk.settings import env

KEY = "0x" + "ab" * 32


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(discord.time, "sleep", lambda s: None)


@pytest.fixture
def no_audit(monkeypatch):
    monkeypatch.setattr(discord, "_audit", lambda *a, **k: None)


@pytest.fixture
def webhook(monkeypatch, no_audit):
    monkeypatch.setattr(env(), "discord_webhook_url", SecretStr("https://discord.test/hook"))


def test_no_webhook_returns_false(monkeypatch, no_audit):
    monkeypatch.setattr(env(), "discord_webhook_url", None)
    called = []
    monkeypatch.setattr(httpx, "post", lambda *a, **k: called.append(1))
    assert alerts.send("fill", "x", "paper") is False
    alerts.flush()
    assert not called


def test_payload_network_tag_and_redaction(webhook, monkeypatch):
    got = []

    def post(url, json, timeout):
        got.append((url, json, timeout))
        return httpx.Response(204)

    monkeypatch.setattr(httpx, "post", post)
    assert alerts.send("kill_switch", f"flatten {KEY}", "mainnet", symbol="BTC", note=KEY) is True
    alerts.flush()
    _, payload, timeout = got[0]
    e = payload["embeds"][0]
    assert e["title"].startswith("[MAINNET]") and e["color"] == 0xE74C3C
    assert timeout == 5.0
    assert KEY not in str(payload) and "[REDACTED]" in e["description"]
    assert {"name": "symbol", "value": "BTC", "inline": True} in e["fields"]


@pytest.mark.parametrize("net,color", [("testnet", 0xF1C40F), ("paper", 0x95A5A6)])
def test_colors(net, color):
    p = discord.build_payload("alert", "m", net, {})
    assert p["embeds"][0]["color"] == color and net.upper() in p["embeds"][0]["title"]


def test_never_raises_on_errors(webhook, monkeypatch):
    def boom(*a, **k):
        raise httpx.ReadTimeout("slow")

    monkeypatch.setattr(httpx, "post", boom)
    assert alerts.send("fill", "x", "testnet") is True
    alerts.flush()
    assert discord._post("https://x", {}) is False


def test_retry_once_on_429(monkeypatch):
    calls = []

    def post(url, json, timeout):
        calls.append(1)
        return httpx.Response(429, json={"retry_after": 0.1}) if len(calls) == 1 else httpx.Response(204)

    monkeypatch.setattr(httpx, "post", post)
    assert discord._post("https://x", {}) is True
    assert len(calls) == 2


def test_send_with_garbage_never_raises(monkeypatch):
    monkeypatch.setattr(discord, "_ensure_worker", lambda: 1 / 0)
    assert alerts.send("fill", None, None) is False


@pytest.mark.db
def test_audit_row_written(db):
    from desk.db import fetch_one
    discord._audit("rearm", "paper", "m", {"a": KEY}, None, None)
    row = fetch_one("SELECT actor, payload FROM audit_log WHERE action='alert.rearm' ORDER BY id DESC LIMIT 1")
    assert row["actor"] == "system" and KEY not in str(row["payload"])
