"""C1 market data. OWNER: data agent.

Public contract used by agents/chat/risk (implement in desk/data/tools.py):
  get_candles(symbol, interval, as_of, lookback) -> list[dict]
  get_funding_history(symbol, as_of, lookback) -> list[dict]
  get_snapshot(symbol, as_of) -> dict | None        # latest market_snapshots row <= as_of
  get_book(symbol, as_of) -> dict | None
  get_news(as_of, limit, symbol=None) -> list[dict] # untrusted text, published_at <= as_of
  feed_health() -> list[dict]                       # feed_status + open data_gaps
Every function takes as_of and NEVER returns rows stamped after it.
"""
