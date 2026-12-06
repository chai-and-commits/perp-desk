"""Alert channel (Discord webhook). OWNER: api agent.
  desk.alerts.send(kind, message, network, **fields)   # fills, gate rejections, kill switch, pipeline failures
Never raises: alert failure must not break trading.
"""
