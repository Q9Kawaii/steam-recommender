"""Stale-while-revalidate plumbing and the background cache warmer.

- `flight(name, builder)`: single-flight; concurrent callers share one build task.
- `schedule()`: called when stale data was just served; starts ONE background refresh (specials -> catalog ->
  deals), with a cooldown after a failure so a broken Steam doesn't get hammered.
- `warmer_loop()`: started from the app lifespan (single uvicorn worker); refreshes before the 6h TTL expires.
"""
import asyncio
import logging
import time

from . import cache, history

log = logging.getLogger("warm")

WARM_INTERVAL = 5 * 3600     # proactive refresh cadence (TTL is 6h)
WARM_MARGIN = 3600           # the warmer treats entries with < 1h left as due
FAIL_COOLDOWN = 600          # request-triggered refreshes pause this long after a failure
BACKOFF_START, BACKOFF_MAX = 60, 1800

_flights: dict[str, tuple[asyncio.AbstractEventLoop, asyncio.Task]] = {}
_refresh: dict = {"task": None, "failed_at": -1e9}


def reset() -> None:
    _flights.clear()
    _refresh.update(task=None, failed_at=-1e9)


async def flight(name: str, builder):
    """Run `builder()` once even if many callers ask at the same time; all of them get its result/exception."""
    loop = asyncio.get_running_loop()
    cur = _flights.get(name)
    if cur is None or cur[0] is not loop or cur[1].done():
        cur = (loop, loop.create_task(builder()))
        _flights[name] = cur
    return await asyncio.shield(cur[1])


def _due(key: str, margin: float) -> bool:
    return cache.seconds_left(key) <= margin


async def _adue(key: str, margin: float) -> bool:
    return await asyncio.to_thread(_due, key, margin)


async def refresh_all(margin: float = 0.0) -> dict:
    """Single-flight wrapper: the warmer and request-triggered refreshes never run two chains at once."""
    return await flight("refresh_all", lambda: _refresh_all(margin))


async def _refresh_all(margin: float) -> dict:
    """Rebuild whatever is missing/stale (or has < margin seconds left): specials -> catalog -> deals.
    Same cached/batched code paths and API-budget guard as normal requests. Logs the calls used."""
    from . import recommender, sales, steam
    api0, req0, t0 = cache.api_calls_today(), steam.REQUESTS_MADE[0], time.monotonic()
    rebuilt = []
    try:
        specials_new = await _adue(steam.SPECIALS_KEY, margin)
        if specials_new:
            await flight("specials", steam.build_specials)
            rebuilt.append("specials")
        if specials_new or await _adue(sales.CATALOG_KEY, margin):
            await flight("catalog", sales.build_catalog)
            rebuilt.append("catalog")
        if specials_new or await _adue(recommender.DEALS_KEY, margin):
            await flight("deals", recommender.build_deals)
            rebuilt.append("deals")
        sales.reset_memo()
        try:  # price snapshots come from cached items: no Steam calls, and must never fail a refresh
            changed = await asyncio.to_thread(history.snapshot_prices)
            if changed:
                log.info("price snapshot: %d rows written/updated", changed)
        except Exception as e:
            log.warning("price snapshot failed (%s: %s)", type(e).__name__, e)
    finally:
        log.info("refresh %s: %d HTTP requests, %d Steam API calls, %.1fs (api calls today: %d)",
                 rebuilt or "nothing due", steam.REQUESTS_MADE[0] - req0, cache.api_calls_today() - api0,
                 time.monotonic() - t0, cache.api_calls_today())
    return {"rebuilt": rebuilt}


def schedule():
    """Start one background refresh if none is running and we are not cooling down after a failure."""
    loop = asyncio.get_running_loop()
    t = _refresh["task"]
    if t is not None and not t.done() and t.get_loop() is loop:
        return t
    if time.monotonic() - _refresh["failed_at"] < FAIL_COOLDOWN:
        return None

    async def run():
        try:
            await refresh_all()
        except asyncio.CancelledError:
            raise
        except Exception as e:  # never let a refresh crash the app
            _refresh["failed_at"] = time.monotonic()
            log.warning("background refresh failed (%s: %s); retrying after cooldown", type(e).__name__, e)

    _refresh["task"] = loop.create_task(run())
    return _refresh["task"]


def next_wake() -> float:
    from . import recommender, sales, steam
    left = min(cache.seconds_left(k) for k in (steam.SPECIALS_KEY, sales.CATALOG_KEY, recommender.DEALS_KEY))
    return max(60.0, min(WARM_INTERVAL, left - WARM_MARGIN))


async def warmer_loop() -> None:
    delay = 0.0
    fails = 0
    while True:
        if delay:
            await asyncio.sleep(delay)
        try:
            await refresh_all(margin=WARM_MARGIN)
            fails = 0
            delay = await asyncio.to_thread(next_wake)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            fails += 1
            delay = min(BACKOFF_MAX, BACKOFF_START * 2 ** (fails - 1))
            log.warning("warmer refresh failed (%s: %s); retry in %ds", type(e).__name__, e, delay)


LAG_WARN = 0.3


async def lag_monitor(interval: float = 0.5) -> None:
    """Logs a WARNING whenever the event loop was blocked for > LAG_WARN seconds (cheap: one sleep per 0.5s)."""
    loop = asyncio.get_running_loop()
    last = loop.time()
    while True:
        await asyncio.sleep(interval)
        now = loop.time()
        lag = now - last - interval
        last = now
        if lag > LAG_WARN:
            log.warning("event loop lag: %.0f ms", lag * 1000)


PLAYER_POLL_FIRST_DELAY = 60   # let the first catalog build finish before polling
PLAYER_POLL_INTERVAL = 3600


async def players_loop() -> None:
    """Hourly: sample current players for the tracked apps (see game.poll_players), aligned to the clock hour."""
    from . import game
    delay = PLAYER_POLL_FIRST_DELAY
    while True:
        await asyncio.sleep(delay)
        try:
            await game.poll_players()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("player poll failed (%s: %s)", type(e).__name__, e)
        delay = PLAYER_POLL_INTERVAL - (time.time() % PLAYER_POLL_INTERVAL) + 30
