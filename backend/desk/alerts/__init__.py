"""Alert channel (Discord webhook).
  desk.alerts.send(kind, message, network, **fields)   # fills, gate rejections, kill switch, pipeline failures
Never raises: alert failure must not break trading.
"""
from desk.alerts.discord import KINDS, flush, redact, send

__all__ = ["send", "flush", "redact", "KINDS"]
