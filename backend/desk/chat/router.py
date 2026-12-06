"""Chat HTTP routes (C6). Mounted by the API app with prefix /api:
  POST /chat          {messages: [{role, content}]}  -> SSE stream of engine events
  POST /chat/confirm  {token} -> executes the pending write (same gate) -> {ok, action, result}
  POST /chat/cancel   {token}
"""
from __future__ import annotations

import json
from typing import Iterator

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from desk.log import get_logger

log = get_logger("desk.chat.router")


def _auth_dependency():
    try:
        from desk.api.auth import require_user

        return require_user
    except Exception:  # API area not merged yet; the API app should still gate /api with auth
        log.warning("chat.router.no_auth", detail="desk.api.auth.require_user unavailable; no-op dependency")

        def _noop() -> None:
            return None

        return _noop


router = APIRouter(tags=["chat"], dependencies=[Depends(_auth_dependency())])


class ChatMessage(BaseModel):
    role: str
    content: str


class ChatRequest(BaseModel):
    messages: list[ChatMessage] = Field(min_length=1)
    profile: str | None = None


class TokenRequest(BaseModel):
    token: str = Field(min_length=8, max_length=128)


def _sse(events: Iterator[dict]) -> Iterator[str]:
    for ev in events:
        yield f"data: {json.dumps(ev, default=str)}\n\n"


@router.post("/chat")
def chat(req: ChatRequest):
    from desk.chat.engine import chat_turn

    msgs = [m.model_dump() for m in req.messages]
    return StreamingResponse(_sse(chat_turn(msgs, profile=req.profile)), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def _actor(request: Request) -> str:
    user = getattr(request.state, "user", None)
    return f"chat:{user}" if user else "chat:operator"


@router.post("/chat/confirm")
def chat_confirm(req: TokenRequest, request: Request):
    from desk.chat import confirm

    try:
        return confirm.redeem(req.token, actor=_actor(request))
    except confirm.ConfirmError as e:
        status = 404 if e.code == "not_found" else 409
        raise HTTPException(status_code=status, detail={"code": e.code, "detail": e.detail})


@router.post("/chat/cancel")
def chat_cancel(req: TokenRequest, request: Request):
    from desk.chat import confirm

    return confirm.cancel(req.token, actor=_actor(request))
