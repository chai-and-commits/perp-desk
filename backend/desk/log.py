"""Structured JSON logs. Every line carries the active network; bind run_id / order_id where known.

Usage:
    from desk.log import get_logger
    log = get_logger(__name__).bind(run_id=str(run_id))
    log.info("agent.done", agent="bull")
"""
from __future__ import annotations

import logging
import re

import structlog

_SECRET_RE = re.compile(r"(0x[a-fA-F0-9]{64}|sk-[A-Za-z0-9_\-]{10,}|gsk_[A-Za-z0-9]{10,})")


def _add_network(_, __, event_dict):
    if "network" not in event_dict:
        try:
            from desk.settings import active_network
            event_dict["network"] = active_network()
        except Exception:
            event_dict["network"] = "unknown"
    return event_dict


def _redact(_, __, event_dict):
    for k, v in list(event_dict.items()):
        if isinstance(v, str) and _SECRET_RE.search(v):
            event_dict[k] = _SECRET_RE.sub("[REDACTED]", v)
    return event_dict


def configure() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            _add_network,
            _redact,
            structlog.processors.JSONRenderer(),
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
    )


def get_logger(name: str = "desk"):
    return structlog.get_logger(name)
