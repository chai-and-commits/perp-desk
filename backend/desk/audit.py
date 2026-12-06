"""Append-only audit trail (DB trigger forbids UPDATE/DELETE)."""
from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from desk.db import execute


def audit(network: str, actor: str, action: str, payload: dict[str, Any] | None = None,
          run_id: UUID | None = None, order_id: UUID | None = None, conn=None) -> None:
    execute(
        "INSERT INTO audit_log (network, actor, action, run_id, order_id, payload) "
        "VALUES (:n, :a, :act, :r, :o, CAST(:p AS JSONB))",
        {"n": network, "a": actor, "act": action, "r": run_id, "o": order_id,
         "p": json.dumps(payload or {}, default=str)},
        conn=conn,
    )
