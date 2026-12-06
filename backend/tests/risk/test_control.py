import pytest

from desk.db import execute, fetch_all, fetch_one
from desk.risk import control

pytestmark = pytest.mark.db


@pytest.fixture(autouse=True)
def clean(db):
    def reset():
        execute("UPDATE desk_state SET trading_unlocked = false, mode = 'approval' WHERE network = 'mainnet'")
        execute("UPDATE desk_state SET mode = 'approval' WHERE network <> 'mainnet'")
        execute("DELETE FROM operator_settings WHERE key IN ('network', 'model_profile')")

    reset()
    yield
    reset()


def audited(action):
    return fetch_all("SELECT actor FROM audit_log WHERE action = :a ORDER BY id DESC LIMIT 1", {"a": action})


def test_mainnet_starts_locked():
    assert control.get_state("mainnet")["trading_unlocked"] is False
    assert control.get_state("mainnet")["mainnet_locked"] is True


def test_unlock_requires_exact_text():
    for bad in ("", "unlock mainnet", "UNLOCK MAINNET ", "yes"):
        with pytest.raises(control.ControlError):
            control.unlock_mainnet("operator:admin", bad)
    assert control.get_state("mainnet")["trading_unlocked"] is False
    s = control.unlock_mainnet("operator:admin", "UNLOCK MAINNET")
    assert s["trading_unlocked"] is True and s["mode"] == "approval"
    assert audited("control.unlock_mainnet")[0]["actor"] == "operator:admin"
    assert control.lock_mainnet("operator:admin")["trading_unlocked"] is False
    assert audited("control.lock_mainnet")


def test_auto_refused_on_mainnet():
    with pytest.raises(control.ControlError):
        control.set_mode("mainnet", "auto", "operator:admin")
    assert control.get_state("mainnet")["mode"] == "approval"
    assert control.set_mode("testnet", "auto", "operator:admin")["mode"] == "auto"
    with pytest.raises(control.ControlError):
        control.set_mode("testnet", "yolo", "operator:admin")


def test_switch_to_mainnet_relocks():
    control.unlock_mainnet("operator:admin", "UNLOCK MAINNET")
    control.set_network("testnet", "operator:admin", "testnet")
    assert control.get_state("mainnet")["trading_unlocked"] is True  # leaving does not touch it
    control.set_network("mainnet", "operator:admin", "mainnet")
    assert control.get_state("mainnet")["trading_unlocked"] is False
    assert fetch_one("SELECT value FROM operator_settings WHERE key = 'network'")["value"] == "mainnet"
    assert audited("control.set_network")


def test_set_network_needs_confirmation():
    with pytest.raises(control.ControlError):
        control.set_network("mainnet", "operator:admin", "nope")
    with pytest.raises(control.ControlError):
        control.set_network("bogus", "operator:admin", "bogus")


def test_set_model_profile():
    assert control.set_model_profile("paid", "operator:admin")["model_profile"] == "paid"
    with pytest.raises(control.ControlError):
        control.set_model_profile("nope", "operator:admin")
    assert audited("control.set_model_profile")
