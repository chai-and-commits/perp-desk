"""Background worker: python -m desk.cli.worker

Runs the WS feed, RSS ingestion, feed-health refresh (10s), candle + funding refresh (10 min), and (when
importable) decision scoring (5 min) and execution sync (5s). The execution sync reads the active
network on every tick, so an operator network switch takes effect without a restart. Graceful shutdown on SIGINT/SIGTERM.
"""
from __future__ import annotations

import asyncio
import inspect
import signal
from typing import Any, Callable

from desk.log import configure, get_logger

log = get_logger("desk.worker")


async def periodic(name: str, interval_s: float, fn: Callable[[], Any], stop: asyncio.Event) -> None:
    """Call fn every interval_s until stop. Sync fns run in a thread; errors are logged, never fatal."""
    while not stop.is_set():
        try:
            if inspect.iscoroutinefunction(fn):
                await fn()
            else:
                res = await asyncio.to_thread(fn)
                if inspect.isawaitable(res):
                    await res
        except Exception as e:
            log.warning("worker.task_failed", task=name, error=repr(e))
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval_s)
        except asyncio.TimeoutError:
            pass


def _sync_active_network() -> Any:
    from desk.execution.sync import sync_loop_once
    from desk.settings import active_network

    return sync_loop_once(active_network())


def _optional_tasks() -> list[tuple[str, float, Callable[[], Any]]]:
    tasks: list[tuple[str, float, Callable[[], Any]]] = []
    try:
        from desk.agents.scoring import score_decisions
        tasks.append(("score_decisions", 300, lambda: score_decisions(horizon_hours=4)))
    except ImportError:
        log.info("worker.skip", task="score_decisions", reason="desk.agents.scoring not importable")
    try:
        from desk.execution.sync import sync_loop_once  # noqa: F401  (import check only)
        tasks.append(("sync_loop_once", 5, _sync_active_network))
    except ImportError:
        log.info("worker.skip", task="sync_loop_once", reason="desk.execution.sync not importable")
    return tasks


async def main() -> None:
    from desk.data.backfill import refresh_recent
    from desk.data.health import refresh_feed_health, run_gap_detection
    from desk.data.news import news_loop
    from desk.data.ws_feed import WsFeed
    from desk.db import migrate
    from desk.settings import symbols

    configure()
    migrate()
    coins = symbols()
    log.info("worker.start", coins=coins)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    feed = WsFeed(coins)

    def request_stop() -> None:
        stop.set()
        feed.stop()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, request_stop)
        except NotImplementedError:  # pragma: no cover (windows)
            signal.signal(sig, lambda *_: request_stop())

    tasks = [
        asyncio.create_task(feed.run(), name="ws_feed"),
        asyncio.create_task(news_loop(stop), name="news"),
        asyncio.create_task(periodic("feed_health", 10, refresh_feed_health, stop), name="health"),
        asyncio.create_task(periodic("gap_detection", 600, lambda: run_gap_detection(coins), stop), name="gaps"),
        asyncio.create_task(periodic("history_refresh", 600, lambda: refresh_recent(coins), stop),
                            name="history_refresh"),
    ]
    for name, every, fn in _optional_tasks():
        tasks.append(asyncio.create_task(periodic(name, every, fn, stop), name=name))

    await stop.wait()
    log.info("worker.stopping")
    done, pending = await asyncio.wait(tasks, timeout=10)
    for t in pending:
        t.cancel()
    await asyncio.gather(*pending, return_exceptions=True)
    log.info("worker.stopped")


if __name__ == "__main__":
    asyncio.run(main())
