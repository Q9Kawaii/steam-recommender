"""Cold-login performance: callback prewarm, two-stage bundle + SWR, cookie persona, to_thread."""
import asyncio
import time

import pytest
from fastapi.testclient import TestClient

from app import cache, config, main, recommender, steam

SID = "76561198000000001"
PROFILE = {"games_owned": 1, "top_games": [], "top_tags": [], "value": {}}


@pytest.fixture
def fake(monkeypatch):
    """Stub the I/O + CPU stages; count builds and let tests gate the slow recs stage."""
    st = {"owned": 0, "recs": 0, "gate": None}

    async def owned(sid):
        st["owned"] += 1
        return [{"appid": 1, "hours": 2.0, "name": "G"}]

    async def ctx(games):
        return {}

    def prof(games, c):
        return {"profile": dict(PROFILE), "library": {"games": [], "totals": {}, "by_tag": []}, "owned_ids": [1]}

    def recs(games, c):
        st["recs"] += 1
        return {"recs": [{"appid": 9}], "match_all": {"9": 50}}

    monkeypatch.setattr(steam, "get_owned_games", owned)
    monkeypatch.setattr(recommender, "_context", ctx)
    monkeypatch.setattr(recommender, "_profile_part", prof)
    monkeypatch.setattr(recommender, "_recs_part", recs)
    return st


def _store(version, built_ago, complete=True, steamid=SID):
    b = {"profile": dict(PROFILE, marker=version), "library": {"games": []}, "owned_ids": [1],
         "built_at": time.time() - built_ago}
    if complete:
        b.update(recs=[{"appid": 5}], match_all={"5": 10})
    cache.set(f"recs:{version}:{steamid}", b, 86400)
    return b


def test_callback_kicks_off_build_and_sets_persona_cookie(monkeypatch):
    started = []
    monkeypatch.setattr(recommender, "prewarm", lambda sid: started.append(sid))

    async def verify(params):
        return SID

    async def summary(sid):
        return {"steamid": sid, "name": "Gabe", "avatar": "https://avatars.steamstatic.com/x.jpg"}

    monkeypatch.setattr(main.openid, "verify", verify)
    monkeypatch.setattr(steam, "get_player_summary", summary)
    c = TestClient(main.app)
    r = c.get("/auth/callback", follow_redirects=False)
    assert r.status_code == 302 and started == [SID]
    assert "sr_hint=1" in "".join(r.headers.get_list("set-cookie"))
    sess = main._read_session(r.cookies.get(config.COOKIE_NAME))
    assert sess["n"] == "Gabe" and sess["a"].endswith("x.jpg")


def test_callback_survives_persona_failure(monkeypatch):
    monkeypatch.setattr(recommender, "prewarm", lambda sid: None)

    async def verify(params):
        return SID

    async def boom(sid):
        raise steam.SteamError("down")

    monkeypatch.setattr(main.openid, "verify", verify)
    monkeypatch.setattr(steam, "get_player_summary", boom)
    r = TestClient(main.app).get("/auth/callback", follow_redirects=False)
    assert r.status_code == 302 and main._read_session(r.cookies.get(config.COOKIE_NAME)) == {"s": SID}


async def test_prewarm_starts_one_build_in_background(fake):
    recommender.prewarm(SID)
    recommender.prewarm(SID)
    await asyncio.sleep(0.2)
    assert fake["owned"] == 1 and fake["recs"] == 1  # single flight
    assert cache.get(f"recs:{recommender.CACHE_VERSION}:{SID}")[1]["recs"] == [{"appid": 9}]


async def test_profile_returns_before_recs_finish(fake, monkeypatch):
    gate = asyncio.Event()
    real = asyncio.to_thread

    async def slow_thread(fn, *a, **k):
        if fn is recommender._recs_part:
            await gate.wait()
        return await real(fn, *a, **k)

    monkeypatch.setattr(asyncio, "to_thread", slow_thread)
    prof = await asyncio.wait_for(recommender.profile_for_user(SID), 2)  # recs stage is still blocked
    assert prof["games_owned"] == 1 and fake["recs"] == 0
    waiter = asyncio.create_task(recommender.recommend_for_user(SID))
    await asyncio.sleep(0.05)
    assert not waiter.done()  # recs wait for their own stage
    gate.set()
    assert await asyncio.wait_for(waiter, 2) == [{"appid": 9}]
    assert fake["owned"] == 1  # one shared build


async def test_stale_bundle_served_at_once_and_refreshed_once(fake):
    _store(recommender.CACHE_VERSION, built_ago=2 * 3600)
    for _ in range(4):
        assert (await recommender.profile_for_user(SID))["marker"] == recommender.CACHE_VERSION
        assert await recommender.recommend_for_user(SID) == [{"appid": 5}]  # stale copy, no waiting
    await asyncio.sleep(0.2)
    assert fake["owned"] == 1 and fake["recs"] == 1  # exactly one background rebuild
    assert await recommender.recommend_for_user(SID) == [{"appid": 9}]  # now fresh
    assert fake["owned"] == 1


async def test_fresh_bundle_does_not_rebuild(fake):
    _store(recommender.CACHE_VERSION, built_ago=60)
    await recommender.profile_for_user(SID)
    await recommender.recommend_for_user(SID)
    await asyncio.sleep(0.05)
    assert fake["owned"] == 0


async def test_older_cache_version_serves_old_profile_while_rebuilding(fake):
    _store("v0old", built_ago=600)
    prof = await asyncio.wait_for(recommender.profile_for_user(SID), 1)
    assert prof["marker"] == "v0old"  # no cold wait after a CACHE_VERSION bump
    await asyncio.sleep(0.2)
    assert fake["owned"] == 1
    assert (await recommender.profile_for_user(SID)).get("marker") is None  # new-version bundle now


async def test_bundle_older_than_24h_is_cold(fake):
    _store(recommender.CACHE_VERSION, built_ago=25 * 3600)
    assert (await recommender.profile_for_user(SID)).get("marker") is None
    assert fake["owned"] == 1


async def test_cpu_stages_run_via_to_thread(fake, monkeypatch):
    seen = []
    real = asyncio.to_thread

    async def spy(fn, *a, **k):
        seen.append(fn)
        return await real(fn, *a, **k)

    monkeypatch.setattr(asyncio, "to_thread", spy)
    await recommender.recommend_for_user(SID)
    assert recommender._profile_part in seen and recommender._recs_part in seen


async def test_context_cpu_runs_via_to_thread(monkeypatch):
    seen = []

    async def specials():
        return []

    async def tags():
        return {}

    async def items(ids):
        return {}

    real = asyncio.to_thread

    async def spy(fn, *a, **k):
        seen.append(fn)
        return await real(fn, *a, **k)

    monkeypatch.setattr(steam, "get_specials", specials)
    monkeypatch.setattr(steam, "get_tag_names", tags)
    monkeypatch.setattr(steam, "get_items", items)
    monkeypatch.setattr(asyncio, "to_thread", spy)
    await recommender._context([{"appid": 1, "hours": 1.0}])
    assert recommender._derive_context in seen


def test_me_uses_cookie_persona_without_steam_call(monkeypatch):
    async def boom(sid):
        raise AssertionError("Steam must not be called")

    monkeypatch.setattr(steam, "get_player_summary", boom)
    c = TestClient(main.app)
    c.cookies.set(config.COOKIE_NAME, main._session_value(SID, {"name": "Gabe", "avatar": "https://a/x.jpg"}))
    r = c.get("/api/me")
    assert r.json() == {"steamid": SID, "name": "Gabe", "avatar": "https://a/x.jpg"}


def test_me_refreshes_old_or_missing_persona_and_reissues_cookie(monkeypatch):
    calls = []

    async def summary(sid):
        calls.append(sid)
        return {"steamid": sid, "name": "New", "avatar": "https://a/n.jpg"}

    monkeypatch.setattr(steam, "get_player_summary", summary)
    c = TestClient(main.app)
    c.cookies.set(config.COOKIE_NAME, main._signer.dumps(SID))  # legacy cookie: bare steamid
    r = c.get("/api/me")
    assert r.json()["name"] == "New" and calls == [SID]
    assert main._read_session(r.cookies.get(config.COOKIE_NAME))["n"] == "New"
    r2 = c.get("/api/me")  # cookie now carries the persona
    assert r2.json()["name"] == "New" and calls == [SID]
    old = main._signer.dumps({"s": SID, "n": "Old", "a": "", "t": int(time.time()) - 2 * 86400})
    c.cookies.clear()
    c.cookies.set(config.COOKIE_NAME, old)
    assert c.get("/api/me").json()["name"] == "New" and len(calls) == 2
