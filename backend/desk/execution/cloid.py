"""Client order ids (HL "cloid": 0x + 32 hex chars = 16 bytes).

`cloid_for(intent_id, kind)` is deterministic, so a retry after a timeout reuses the SAME cloid and the
venue rejects/ignores the duplicate instead of opening a second position. OMS should always derive cloids
with cloid_for; new_cloid is for ad-hoc orders that have no intent.
"""
from __future__ import annotations

import hashlib
import re
import secrets
from uuid import UUID

_CLOID_RE = re.compile(r"^0x[0-9a-f]{32}$")


def new_cloid() -> str:
    return "0x" + secrets.token_hex(16)


def cloid_for(intent_id: UUID | str, kind: str) -> str:
    """Deterministic cloid from an intent UUID and an order kind (entry | stop | tp | close | ...)."""
    if not kind:
        raise ValueError("kind is required")
    uid = UUID(str(intent_id))  # normalises case / braces / dashes and validates
    digest = hashlib.sha256(f"perp-desk:{uid}:{kind}".encode()).hexdigest()
    return "0x" + digest[:32]


def is_cloid(value: str) -> bool:
    return bool(_CLOID_RE.match(value or ""))
