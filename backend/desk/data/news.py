"""RSS news ingestion. News text is UNTRUSTED: stored raw, never executed or interpreted as instructions."""
from __future__ import annotations

import asyncio
import calendar
import re
from datetime import datetime, timezone

import feedparser
import httpx

from desk.log import get_logger

log = get_logger(__name__)

FEEDS = {
    "coindesk": "https://www.coindesk.com/arc/outboundfeeds/rss/",
    "cointelegraph": "https://cointelegraph.com/rss",
}
SYMBOL_KEYWORDS = {
    "BTC": re.compile(r"\b(btc|bitcoin)\b", re.I),
    "ETH": re.compile(r"\b(eth|ether|ethereum)\b", re.I),
    "SOL": re.compile(r"\b(sol|solana)\b", re.I),
}
USER_AGENT = "perp-desk-news/0.1"


def tag_symbols(text_: str) -> list[str]:
    return [s for s, rx in SYMBOL_KEYWORDS.items() if rx.search(text_ or "")]


def parse_feed(source: str, body: str | bytes) -> list[dict]:
    """Parse RSS text into news rows. Items without a publication date or guid/link are skipped."""
    parsed = feedparser.parse(body)
    rows: list[dict] = []
    for e in parsed.entries:
        tm = e.get("published_parsed") or e.get("updated_parsed")
        guid = e.get("id") or e.get("guid") or e.get("link")
        title = (e.get("title") or "").strip()
        if not tm or not guid or not title:
            continue
        summary = e.get("summary") or None
        rows.append({
            "source": source, "guid": f"{source}:{guid}", "title": title, "url": e.get("link"),
            "summary": summary,
            "symbols": tag_symbols(f"{title} {summary or ''}"),
            "published_at": datetime.fromtimestamp(calendar.timegm(tm), tz=timezone.utc),
        })
    return rows


def store_news(rows: list[dict]) -> int:
    """Insert rows, dedupe on guid. Returns number newly inserted."""
    from desk.db import execute, tx
    n = 0
    with tx() as c:
        for r in rows:
            n += execute(
                "INSERT INTO news (source, guid, title, url, summary, symbols, published_at) "
                "VALUES (:source,:guid,:title,:url,:summary,:symbols,:published_at) "
                "ON CONFLICT (guid) DO NOTHING", r, conn=c)
    return n


def _set_status(source: str, status: str, detail: str | None, ok_at: datetime | None) -> None:
    from desk.data.ws_feed import DbSink
    DbSink().set_status(f"rss:{source}", "*", status, ok_at, detail)


async def fetch_text(client: httpx.AsyncClient, url: str, attempts: int = 3, base_delay: float = 1.0,
                     sleep=asyncio.sleep) -> str:
    last: Exception | None = None
    for i in range(attempts):
        try:
            r = await client.get(url, timeout=15.0, headers={"User-Agent": USER_AGENT}, follow_redirects=True)
            r.raise_for_status()
            return r.text
        except httpx.HTTPError as e:
            last = e
            if i < attempts - 1:
                await sleep(base_delay * 2 ** i)
    raise last  # type: ignore[misc]


async def ingest_once(client: httpx.AsyncClient | None = None, feeds: dict[str, str] | None = None) -> dict[str, int]:
    """Fetch every feed once; returns {source: new_rows}. A failing feed never blocks the others."""
    feeds = feeds or FEEDS
    own = client is None
    client = client or httpx.AsyncClient()
    out: dict[str, int] = {}
    try:
        for source, url in feeds.items():
            try:
                body = await fetch_text(client, url)
                n = store_news(parse_feed(source, body))
                out[source] = n
                _set_status(source, "ok", None, datetime.now(timezone.utc))
            except Exception as e:
                log.warning("news.fetch_failed", source=source, error=repr(e))
                out[source] = 0
                try:
                    _set_status(source, "disconnected", repr(e)[:200], None)
                except Exception:
                    pass
    finally:
        if own:
            await client.aclose()
    return out


async def news_loop(stop: asyncio.Event, interval_s: float = 300.0) -> None:
    while not stop.is_set():
        await ingest_once()
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval_s)
        except asyncio.TimeoutError:
            pass
