"""Kill switch and admin controls. Operator only: this router is never exposed to agents or chat tools."""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from desk import settings
from desk.api.auth import require_user
from desk.api.deps import actor_for, audit_api, call, jsonable, need_attr, network

router = APIRouter(prefix="/api", tags=["control"])


class KillBody(BaseModel):
    flatten: bool = False
    reason: str = Field(default="", max_length=2000)


@router.post("/kill")
def kill(body: KillBody | None = None, user: str = Depends(require_user)) -> dict:
    body = body or KillBody()
    net = network()
    fn = need_attr("desk.risk.kill", "engage")
    result = call(fn, net, actor_for(user), flatten=body.flatten, reason=body.reason or "operator kill via API")
    audit_api("kill", user, {"flatten": body.flatten, "reason": body.reason}, net=net)
    return _out(result, net, kill_engaged=True)


@router.post("/kill/rearm")
def rearm(user: str = Depends(require_user)) -> dict:
    net = network()
    result = call(need_attr("desk.risk.kill", "rearm"), net, actor_for(user))
    audit_api("kill_rearm", user, {}, net=net)
    return _out(result, net, kill_engaged=False)


class ModeBody(BaseModel):
    mode: Literal["approval", "auto"]


class NetworkBody(BaseModel):
    network: Literal["paper", "testnet", "mainnet"]
    confirm: str


class UnlockBody(BaseModel):
    confirm: str


class ProfileBody(BaseModel):
    profile: str = Field(min_length=1, max_length=100)


@router.post("/admin/mode")
def set_mode(body: ModeBody, user: str = Depends(require_user)) -> dict:
    net = network()
    if net == "mainnet" and body.mode == "auto" and settings.network_config("mainnet").force_approval_mode:
        audit_api("admin_mode_refused", user, {"mode": body.mode}, net=net)
        raise HTTPException(status_code=400, detail="mainnet is forced into approval mode")
    result = call(need_attr("desk.risk.control", "set_mode"), net, body.mode, actor_for(user))
    audit_api("admin_mode", user, {"mode": body.mode}, net=net)
    return _out(result, net, mode=body.mode)


@router.post("/admin/network")
def set_network(body: NetworkBody, user: str = Depends(require_user)) -> dict:
    if body.confirm.strip() != body.network:
        audit_api("admin_network_refused", user, {"network": body.network})
        raise HTTPException(status_code=400, detail=f"type the network name '{body.network}' to confirm")
    if body.network != "paper":
        problems = settings.insecure_credentials(settings.env())
        if problems:
            audit_api("admin_network_refused", user, {"network": body.network, "reason": "insecure_credentials"})
            raise HTTPException(status_code=409, detail=f"set real operator credentials before leaving paper: "
                                                        f"{'; '.join(problems)}")
    previous = network()
    result = call(need_attr("desk.risk.control", "set_network"), body.network, actor_for(user), body.confirm)
    audit_api("admin_network", user, {"from": previous, "to": body.network}, net=body.network)
    return _out(result, body.network, previous=previous)


UNLOCK_PHRASE = "UNLOCK MAINNET"


@router.post("/admin/unlock-mainnet")
def unlock_mainnet(body: UnlockBody, user: str = Depends(require_user)) -> dict:
    if body.confirm != UNLOCK_PHRASE:
        audit_api("admin_unlock_refused", user, {}, net="mainnet")
        raise HTTPException(status_code=400, detail=f"type '{UNLOCK_PHRASE}' to confirm")
    result = call(need_attr("desk.risk.control", "unlock_mainnet"), actor_for(user), body.confirm)
    audit_api("admin_unlock_mainnet", user, {}, net="mainnet")
    return _out(result, "mainnet", mainnet_locked=False)


@router.post("/admin/model-profile")
def set_model_profile(body: ProfileBody, user: str = Depends(require_user)) -> dict:
    profiles = list(settings.models_yaml().get("profiles", {}))
    if body.profile not in profiles:
        raise HTTPException(status_code=400, detail=f"unknown profile; choose one of {profiles}")
    net = network()
    result = call(need_attr("desk.risk.control", "set_model_profile"), body.profile, actor_for(user))
    audit_api("admin_model_profile", user, {"profile": body.profile}, net=net)
    return _out(result, net, model_profile=body.profile)


def _out(result, net: str, **defaults) -> dict:
    out = jsonable(result) if isinstance(result, dict) else {"result": jsonable(result)} if result is not None else {}
    out.setdefault("ok", True)
    out.setdefault("network", net)
    for k, v in defaults.items():
        out.setdefault(k, v)
    return out
