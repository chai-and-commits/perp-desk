"""Discord webhook alerts. send() never raises and never blocks the caller for long.

Delivery happens on a single daemon worker thread fed by a bounded queue (drops when full).
"""
from __future__ import annotations

import queue
import re
import threading
import time
from typing import Any

import httpx

from desk.log import get_logger

KINDS = ("fill", "gate_rejected", "kill_switch", "rearm", "pipeline_failed",
         "reconcile_diff", "mainnet_unlock", "alert")
_COLORS = {"mainnet": 0xE74C3C, "testnet": 0xF1C40F, "paper": 0x95A5A6}
_KEY_RE = re.compile(r"0x[a-fA-F0-9]{64}")
TIMEOUT_S = 5.0
QUEUE_MAX = 200
_MAX_FIELD = 1000

log = get_logger("desk.alerts")
_q: queue.Queue = queue.Queue(maxsize=QUEUE_MAX)
_worker: threading.Thread | None = None
_worker_lock = threading.Lock()


def redact(text: Any) -> str:
    return _KEY_RE.sub("[REDACTED]", str(text))


def build_payload(kind: str, message: str, network: str, fields: dict[str, Any]) -> dict:
    title = f"[{network.upper()}] {kind}"
    embed_fields = [
        {"name": str(k)[:100], "value": redact(v)[:_MAX_FIELD] or "-", "inline": True}
        for k, v in fields.items() if v is not None
    ]
    embed_fields.insert(0, {"name": "network", "value": network, "inline": True})
    return {"embeds": [{
        "title": title[:250],
        "description": redact(message)[:2000],
        "color": _COLORS.get(network, 0x95A5A6),
        "fields": embed_fields[:25],
    }]}


def _webhook_url() -> str | None:
    try:
        from desk.settings import env
        s = env().discord_webhook_url
        v = s.get_secret_value() if s else None
        return v or None
    except Exception:
        return None


def _post(url: str, payload: dict) -> bool:
    for attempt in (0, 1):
        try:
            r = httpx.post(url, json=payload, timeout=TIMEOUT_S)
        except Exception as e:  # network error / timeout
            log.warning("alert.delivery_failed", error=type(e).__name__)
            return False
        if r.status_code == 429 and attempt == 0:
            try:
                wait = float(r.json().get("retry_after", 1))
            except Exception:
                wait = 1.0
            time.sleep(min(max(wait, 0.0), TIMEOUT_S))
            continue
        if r.status_code >= 300:
            log.warning("alert.delivery_failed", status=r.status_code)
            return False
        return True
    return False


def _audit(kind: str, network: str, message: str, fields: dict, run_id, order_id) -> None:
    try:
        from desk.audit import audit
        audit(network, "system", f"alert.{kind}",
              {"message": message, **{k: redact(v) for k, v in fields.items()}},
              run_id=run_id, order_id=order_id)
    except Exception as e:
        log.warning("alert.audit_failed", error=type(e).__name__)


def _run() -> None:
    while True:
        job = _q.get()
        try:
            if job["url"]:
                _post(job["url"], job["payload"])
            _audit(job["kind"], job["network"], job["message"], job["fields"],
                   job["run_id"], job["order_id"])
        except Exception as e:  # never die
            log.warning("alert.worker_error", error=type(e).__name__)
        finally:
            _q.task_done()


def _ensure_worker() -> None:
    global _worker
    with _worker_lock:
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=_run, name="alerts", daemon=True)
            _worker.start()


def flush(timeout: float = 10.0) -> None:
    """Block until queued alerts are processed (tests / shutdown)."""
    end = time.time() + timeout
    while _q.unfinished_tasks and time.time() < end:
        time.sleep(0.01)


def _uuid(v):
    from uuid import UUID
    try:
        return v if v is None or isinstance(v, UUID) else UUID(str(v))
    except Exception:
        return None


def send(kind: str, message: str, network: str, **fields: Any) -> bool:
    """Queue an alert. Returns True if queued for Discord delivery, False if no webhook / dropped."""
    try:
        message = redact(message)
        fields = {k: redact(v) if isinstance(v, str) else v for k, v in fields.items()}
        run_id, order_id = _uuid(fields.get("run_id")), _uuid(fields.get("order_id"))
        log.info("alert", kind=kind, message=message, network=network,
                 **{k: v for k, v in fields.items() if k not in ("kind", "message", "network")})
        try:
            from desk.events import publish
            from desk.types import DeskEvent
            publish(DeskEvent(type="alert", network=network, run_id=run_id, order_id=order_id,
                              data={"kind": kind, "message": message,
                                    **{k: str(v) for k, v in fields.items()}}))
        except Exception as e:
            log.warning("alert.publish_failed", error=type(e).__name__)
        url = _webhook_url()
        job = {"url": url, "payload": build_payload(kind, message, network, fields) if url else None,
               "kind": kind, "network": network, "message": message, "fields": fields,
               "run_id": run_id, "order_id": order_id}
        _ensure_worker()
        try:
            _q.put_nowait(job)
        except queue.Full:
            log.warning("alert.dropped", kind=kind, network=network)
            return False
        return url is not None
    except Exception:
        return False
