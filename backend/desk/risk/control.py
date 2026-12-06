"""Operator-only desk control (mode, mainnet lock, network, model profile). Plain code, no LLM.

The API exposes these only to the logged-in operator, never to chat tools or agents.
"""
from __future__ import annotations

from desk.audit import audit
from desk.db import execute, fetch_one, tx

NETWORKS = ("paper", "testnet", "mainnet")
MODES = ("approval", "auto")
UNLOCK_TEXT = "UNLOCK MAINNET"


class ControlError(ValueError):
    pass


def _ensure_row(network: str, conn=None) -> None:
    if network not in NETWORKS:
        raise ControlError(f"unknown network {network!r}")
    execute("INSERT INTO desk_state (network, trading_unlocked) VALUES (:n, :u) ON CONFLICT (network) DO NOTHING",
            {"n": network, "u": network != "mainnet"}, conn=conn)


def _unlocked(network: str) -> bool:
    _ensure_row(network)
    row = fetch_one("SELECT trading_unlocked FROM desk_state WHERE network = :n", {"n": network})
    return bool(row and row["trading_unlocked"])


def get_state(network: str) -> dict:
    _ensure_row(network)
    row = fetch_one("SELECT kill_engaged, trading_unlocked, mode, updated_by, updated_at "
                    "FROM desk_state WHERE network = :n", {"n": network}) or {}
    from desk.settings import active_model_profile, active_network

    return {"network": network, "active_network": active_network(), "model_profile": active_model_profile(),
            "kill_engaged": bool(row.get("kill_engaged")), "trading_unlocked": bool(row.get("trading_unlocked")),
            "mode": row.get("mode", "approval"), "mainnet_locked": not _unlocked("mainnet"),
            "updated_by": row.get("updated_by"), "updated_at": row.get("updated_at")}


def set_mode(network: str, mode: str, actor: str) -> dict:
    if mode not in MODES:
        raise ControlError(f"mode must be one of {MODES}")
    if network == "mainnet" and mode == "auto":
        audit(network, actor, "control.set_mode.refused", {"mode": mode})
        raise ControlError("mainnet is forced into approval mode")
    _ensure_row(network)
    execute("UPDATE desk_state SET mode = :m, updated_by = :a, updated_at = now() WHERE network = :n",
            {"m": mode, "a": actor, "n": network})
    audit(network, actor, "control.set_mode", {"mode": mode})
    return get_state(network)


def unlock_mainnet(actor: str, confirm_text: str) -> dict:
    if confirm_text != UNLOCK_TEXT:
        audit("mainnet", actor, "control.unlock_mainnet.refused", {})
        raise ControlError(f'confirmation text must be exactly "{UNLOCK_TEXT}"')
    _ensure_row("mainnet")
    execute("UPDATE desk_state SET trading_unlocked = true, mode = 'approval', updated_by = :a, "
            "updated_at = now() WHERE network = 'mainnet'", {"a": actor})
    audit("mainnet", actor, "control.unlock_mainnet", {"mode": "approval"})
    return get_state("mainnet")


def lock_mainnet(actor: str) -> dict:
    _ensure_row("mainnet")
    execute("UPDATE desk_state SET trading_unlocked = false, updated_by = :a, updated_at = now() "
            "WHERE network = 'mainnet'", {"a": actor})
    audit("mainnet", actor, "control.lock_mainnet", {})
    return get_state("mainnet")


def set_network(network: str, actor: str, confirm_text: str) -> dict:
    if network not in NETWORKS:
        raise ControlError(f"unknown network {network!r}")
    if confirm_text != network:
        raise ControlError("confirmation text must equal the network name")
    from desk.settings import active_network

    previous = active_network()
    with tx() as c:
        if network == "mainnet":  # switching TO mainnet always re-locks it
            _ensure_row("mainnet", conn=c)
            execute("UPDATE desk_state SET trading_unlocked = false, mode = 'approval', updated_by = :a, "
                    "updated_at = now() WHERE network = 'mainnet'", {"a": actor}, conn=c)
        execute("INSERT INTO operator_settings (key, value, updated_by) VALUES ('network', :v, :a) "
                "ON CONFLICT (key) DO UPDATE SET value = :v, updated_by = :a, updated_at = now()",
                {"v": network, "a": actor}, conn=c)
    audit(network, actor, "control.set_network", {"from": previous, "to": network,
                                                   "mainnet_relocked": network == "mainnet"})
    return get_state(network)


def set_model_profile(profile: str, actor: str) -> dict:
    from desk.settings import active_network, models_yaml

    if profile not in (models_yaml().get("profiles") or {}):
        raise ControlError(f"unknown model profile {profile!r}")
    execute("INSERT INTO operator_settings (key, value, updated_by) VALUES ('model_profile', :v, :a) "
            "ON CONFLICT (key) DO UPDATE SET value = :v, updated_by = :a, updated_at = now()",
            {"v": profile, "a": actor})
    net = active_network()
    audit(net, actor, "control.set_model_profile", {"profile": profile})
    return get_state(net)
