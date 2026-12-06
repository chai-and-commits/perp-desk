"""In-process pub/sub for DeskEvents. API SSE endpoints subscribe; pipeline/OMS publish.

Thread-safe: publish() may be called from worker threads; subscribers are asyncio queues.
"""
from __future__ import annotations

import asyncio
import threading
from typing import AsyncIterator

from desk.types import DeskEvent

_subs: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = set()
_lock = threading.Lock()


def publish(event: DeskEvent) -> None:
    with _lock:
        subs = list(_subs)
    for loop, q in subs:
        try:
            loop.call_soon_threadsafe(q.put_nowait, event)
        except RuntimeError:
            pass  # loop closed


async def subscribe() -> AsyncIterator[DeskEvent]:
    loop = asyncio.get_running_loop()
    q: asyncio.Queue = asyncio.Queue(maxsize=1000)
    entry = (loop, q)
    with _lock:
        _subs.add(entry)
    try:
        while True:
            yield await q.get()
    finally:
        with _lock:
            _subs.discard(entry)
