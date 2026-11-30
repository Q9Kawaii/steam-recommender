"""Stale-while-revalidate, background warmer gating, and the /api/sales rate limit."""
import asyncio

import pytest
from fastapi.testclient import TestClient

from app import cache, config, main, recommender, sales, steam, warm

GAME = {"appid": 1, "name": "G", "header_image": "", "store_url": "", "price_final": 10, "price_original": 20,
        "discount_pct": 50, "review_percent": 90, "review_label": "", "review_count": 5, "tags": [], "order": 0}


def _expire(key, value):
    cache.set(key, value, -10)  # stored, but already expired


@pytest.fixture
def counter(monkeypatch):
    """Replace the background refresh with a slow counting stub."""
    calls = []
    gate = asyncio.Event()

    async def fake_refresh(margin=0.0):
        calls.append(1)
        await gate.wait()

    monkeypatch.setattr(warm, "refresh_all", fake_refresh)
    return calls, gate


async def test_stale_catalog_served_immediately_and_refreshed_once(counter):
    calls, gate = counter
    _expire(sales.CATALOG_KEY, [GAME])
    for _ in range(5):
        sales.reset_memo()
        assert await asyncio.wait_for(sales.catalog(), 1) == [GAME]  # no blocking on the (stuck) refresh
    await asyncio.sleep(0)
    assert len(calls) == 1  # one background refresh despite 5 stale reads
    gate.set()
    await asyncio.sleep(0.05)


async def test_stale_specials_and_deals_served_and_refresh_scheduled_once(counter):
    calls, gate = counter
    _expire(steam.SPECIALS_KEY, [{"appid": 1}])
    _expire(recommender.DEALS_KEY, [{"appid": 1, "name": "G"}])
    assert await steam.get_specials() == [{"appid": 1}]
    assert await recommender.deals() == [{"appid": 1, "name": "G"}]
    await asyncio.sleep(0)
    assert len(calls) == 1
    gate.set()
    await asyncio.sleep(0.05)


async def test_failed_refresh_cools_down(monkeypatch):
    n = []

    async def boom(margin=0.0):
        n.append(1)
        raise steam.SteamError("down")

    monkeypatch.setattr(warm, "refresh_all", boom)
    _expire(sales.CATALOG_KEY, [GAME])
    sales.reset_memo()
    await sales.catalog()
    await asyncio.sleep(0.05)
    sales.reset_memo()
    assert await sales.catalog() == [GAME]  # still serves stale
    await asyncio.sleep(0.05)
    assert len(n) == 1  # no retry inside the cooldown


async def test_empty_cache_builds_once_for_concurrent_callers(monkeypatch):
    n = []

    async def build():
        n.append(1)
        await asyncio.sleep(0.05)
        cache.set(sales.CATALOG_KEY, [GAME], 3600)
        return [GAME]

    monkeypatch.setattr(sales, "build_catalog", build)
    res = await asyncio.gather(*(sales.catalog() for _ in range(4)))
    assert all(r == [GAME] for r in res) and len(n) == 1


async def test_fresh_catalog_does_not_refresh(counter):
    calls, _ = counter
    cache.set(sales.CATALOG_KEY, [GAME], 3600)
    assert await sales.catalog() == [GAME]
    await asyncio.sleep(0)
    assert not calls


async def test_incomplete_specials_refresh_keeps_old_pool(monkeypatch):
    _expire(steam.SPECIALS_KEY, [{"appid": i} for i in range(1, 50)])

    async def fail(*a, **k):
        raise steam.SteamError("x")

    monkeypatch.setattr(steam, "_get", fail)
    monkeypatch.setattr(steam, "_specials_featured", lambda: fail())
    with pytest.raises(steam.SteamError):
        await steam.build_specials()
    assert len(cache.get_any(steam.SPECIALS_KEY)[1]) == 49  # old copy untouched


def test_warmer_disabled_under_tests(monkeypatch):
    assert config.WARMER_ENABLED is False
    started = []
    monkeypatch.setattr(warm, "warmer_loop", lambda: started.append(1))
    with TestClient(main.app) as c:  # runs the lifespan
        assert c.get("/api/health").status_code == 200
    assert not started


def test_warmer_starts_in_lifespan_without_blocking_health(monkeypatch):
    monkeypatch.setattr(config, "WARMER_ENABLED", True)
    started = []

    async def slow_loop():
        started.append(1)
        await asyncio.sleep(3600)

    monkeypatch.setattr(warm, "warmer_loop", slow_loop)
    with TestClient(main.app) as c:
        assert c.get("/api/health").status_code == 200
    assert started == [1]


def test_sales_rate_limit_is_looser_and_separate():
    assert main.SALES_RATE_LIMIT > main.RATE_LIMIT
    c = TestClient(main.app)
    cache.set(sales.CATALOG_KEY, [GAME], 3600)
    codes = [c.get("/api/sales?per_page=1").status_code for _ in range(main.SALES_RATE_LIMIT + 2)]
    assert codes[:main.SALES_RATE_LIMIT] == [200] * main.SALES_RATE_LIMIT
    assert codes[-2:] == [429, 429]
    # the strict bucket is independent: recs still answer (401 = not logged in, not 429)
    assert c.get("/api/recommendations").status_code == 401
