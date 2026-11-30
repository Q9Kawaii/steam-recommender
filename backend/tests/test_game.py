"""Game pages: news parsing, history snapshots, player polling + budget, /api/game, /game/{appid}, /api/patches."""
import json
import time

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from app import cache, config, game, history, main, news, recommender, sales, steam
from tests.test_recommender import ITEMS, SID, TAGLIST, _login

PLAYERS = "https://api.steampowered.com/ISteamUserStats/GetNumberOfCurrentPlayers/v1/"
NEWS = "https://api.steampowered.com/ISteamNews/GetNewsForApp/v2/"


def item(appid=10, name="Hades", type_=0, final=275.0, orig=1100.0, pct=75, reviews=1000, **kw):
    d = {"appid": appid, "name": name, "type": type_, "visible": True, "tags": {1: 100, 2: 50},
         "review_count": reviews, "percent_positive": 97, "review_label": "Overwhelmingly Positive",
         "is_free": False, "short_description": "Defy the god of the dead.", "has_price": True,
         "price_final": final, "price_original": orig, "discount_pct": pct,
         "header_image": "https://shared.akamai.steamstatic.com/h.jpg"}
    d.update(kw)
    return d


def raw_news(title, ts, tags=None, contents="body", url="https://steamstore-a.akamaihd.net/news/x/1"):
    d = {"gid": str(ts), "title": title, "url": url, "contents": contents, "date": ts, "feedname": "steam_community_announcements"}
    if tags is not None:
        d["tags"] = tags
    return d


# ---------- news parsing ----------

def test_is_patch_by_tag_or_title():
    assert news.is_patch({"title": "Anything", "tags": ["patchnotes"]})
    assert news.is_patch({"title": "Hotfix 2", "tags": None})
    assert news.is_patch({"title": "Big UPDATE out now"})
    assert news.is_patch({"title": "Version v1.25 released"})
    assert news.is_patch({"title": "Patch 3"})
    assert not news.is_patch({"title": "Merch drop", "tags": ["mod_reviewed"]})
    assert not news.is_patch({"title": "Rev2.3 art book", "tags": []})  # no word boundary before v-number


def test_plain_text_strips_bbcode_and_keeps_text():
    t = news.plain_text("[h1]Big [b]Patch[/b][/h1]\n[list][*]Fixed [Bug Fixes] crash [url=https://x.y]link[/url][/list]"
                        "[img]{STEAM_CLAN_IMAGE}/1/a.png[/img] done")
    assert t == "Big Patch Fixed [Bug Fixes] crash link done"


def test_plain_text_never_emits_markup():
    evil = ('<script>alert(1)</script><b onclick="x()">hi</b> &lt;script&gt;alert(2)&lt;/script&gt; '
            '[url=javascript:alert(3)]click[/url] &lt;img src=x onerror=alert(4)&gt; 5 &amp; 6')
    t = news.plain_text(evil)
    assert "<" not in t and ">" not in t
    assert "script" not in t.replace("alert", "")  # tags gone (decoded ones too)
    assert "click" in t and "5 & 6" in t


def test_plain_text_truncates_on_word_boundary():
    t = news.plain_text("word " * 200, 50)
    assert len(t) <= 51 and t.endswith("…")
    assert news.plain_text(None) == ""


def test_safe_url_only_https():
    assert news.safe_url("https://store.steampowered.com/x") == "https://store.steampowered.com/x"
    for bad in ("javascript:alert(1)", "http://x.y", "//x.y", "data:text/html,x", "", None, "/relative"):
        assert news.safe_url(bad) == ""


def test_parse_news_splits_sorts_and_limits():
    items = [raw_news(f"Patch {i}", 1_700_000_000 + i, ["patchnotes"]) for i in range(14)]
    items += [raw_news(f"Story {i}", 1_700_000_100 + i, []) for i in range(8)]
    items.append(raw_news("Bad url update", 1_700_000_500, None, url="javascript:alert(1)"))
    out = news.parse_news({"appnews": {"newsitems": items}})
    assert len(out["patches"]) == 10 and len(out["news"]) == 5
    assert out["patches"][0]["title"] == "Bad url update" and out["patches"][0]["url"] == ""
    assert [p["ts"] for p in out["patches"]] == sorted((p["ts"] for p in out["patches"]), reverse=True)
    assert out["news"][0]["title"] == "Story 7"
    assert out["patches"][0]["date"] == "2023-11-14"
    assert news.parse_news({}) == {"patches": [], "news": []}
    assert news.parse_news({"appnews": {"newsitems": [{"title": "x"}, "junk", {"title": "", "date": 5}]}})["news"] == []


# ---------- history: prices ----------

def test_price_snapshot_one_row_per_day():
    it = item()
    assert history.record_prices([it], "2026-01-01") == 1
    assert history.record_prices([it], "2026-01-01") == 0           # identical: nothing written
    assert history.record_prices([item(final=200.0, pct=82)], "2026-01-01") == 1   # same day: row updated, not added
    assert history.record_prices([item(final=200.0, pct=82)], "2026-01-02") == 1
    rows = history.get_price_history(10)
    assert [(r["date"], r["price_final"], r["discount_pct"]) for r in rows] == [("2026-01-01", 200.0, 82), ("2026-01-02", 200.0, 82)]
    assert history.tracking_since(10)["price"] == "2026-01-01"


def test_price_snapshot_skips_unpriced_and_records_free():
    assert history.record_prices([item(has_price=False, is_free=False)], "2026-01-01") == 0
    assert history.record_prices([item(appid=11, has_price=False, is_free=True, price_final=0, price_original=0, pct=0)], "2026-01-01") == 1
    assert history.record_prices([{"name": "no appid"}, None], "2026-01-01") == 0


def test_snapshot_prices_covers_pool_and_bundles_without_http():
    cache.set(sales.CATALOG_KEY, [{"appid": 1}, {"appid": 2}], 3600)
    cache.set(f"recs:{recommender.CACHE_VERSION}:{SID}", {"recs": [{"appid": 3}], "profile": {"top_games": [{"appid": 4}]}}, 3600)
    for a in (1, 2, 3, 4, 5):
        cache.set(history.ITEM_KEY.format(a), item(appid=a, name=f"G{a}", pct=0, final=500.0, orig=500.0), 3600)  # 5 is untracked
    cache.set(history.ITEM_KEY.format(6), None, 3600)
    with respx.mock:  # any HTTP call would raise
        assert history.snapshot_prices() == 4
    assert {a for a in range(1, 7) if history.get_price_history(a)} == {1, 2, 3, 4}
    assert history.get_price_history(1)[0]["discount_pct"] == 0   # non-sale price recorded too
    assert history.snapshot_prices() == 0                         # same day again: nothing changes


# ---------- history: players ----------

def test_downsample_caps_points_and_keeps_short_series():
    pts = [{"ts": i, "players": i} for i in range(720)]
    out = history.downsample(pts, 500)
    assert len(out) == 500 and out[0]["ts"] == 0
    assert all("peak" in p for p in out) and out[-1]["peak"] == 719
    assert [p["ts"] for p in out] == sorted(p["ts"] for p in out)
    short = pts[:10]
    assert history.downsample(short, 500) is short
    assert len(history.downsample([{"ts": i, "players": 1} for i in range(5000)], 500)) == 500


def test_player_history_30_days_hourly_and_downsampled():
    now = history.hour_bucket()
    history.record_players([(7, 100)], now - 40 * 86400)          # older than 30 days: not charted
    c = cache._conn()
    with c:
        c.executemany("INSERT INTO player_history VALUES (7,?,?)", [(now - h * 3600, 1000 + h) for h in range(30 * 24 + 5)])
    c.close()
    out = history.get_player_history(7)
    assert 0 < len(out) <= history.MAX_POINTS
    assert out[0]["ts"] >= now - 30 * 86400 and out[-1]["ts"] <= now


def test_record_players_one_sample_per_hour_and_retention():
    ts = history.hour_bucket()
    assert history.record_players([(1, 10), (2, 20)], ts) == 2
    assert history.record_players([(1, 99)], ts) == 0              # ignored: that hour already has a sample
    assert history.apps_sampled(ts) == {1, 2}
    assert history.record_players([(1, 99)], ts, replace=True) == 1
    history.record_players([(1, 5)], ts - 91 * 86400)
    history.record_players([(1, 6)], ts - 89 * 86400)
    assert history.prune_players() == 1                             # only the 91-day-old row goes
    c = cache._conn()
    assert c.execute("SELECT COUNT(*) FROM player_history WHERE appid=1").fetchone()[0] == 2
    c.close()
    history.record_prices([item()], "2020-01-01")
    history.prune_players()
    assert history.get_price_history(10)                            # price history is never pruned


def test_pick_tracked_caps_and_prioritises_views():
    catalog = [{"appid": a, "review_count": a} for a in range(1, 400)]
    out = history.pick_tracked(catalog, [900, 901, 902], 150)
    assert len(out) == 150 and len(set(out)) == 150
    assert out[:3] == [900, 901, 902]
    assert 399 - 1 in out and 1 not in out                          # most reviewed sale games fill the rest
    assert len(history.pick_tracked(catalog, list(range(1000, 1100)), 30)) == 30
    assert len(history.pick_tracked(catalog, list(range(1000, 1100)), 30)[:10]) == 10 and \
        sum(1 for a in history.pick_tracked(catalog, list(range(1000, 1100)), 30) if a >= 1000) == 10  # views <= 1/3
    assert history.pick_tracked(catalog, [5], 0) == []


def test_recently_viewed_window():
    history.note_view(1)
    history.note_view(2)
    c = cache._conn()
    with c:
        c.execute("UPDATE game_views SET last_view=? WHERE appid=1", (time.time() - 8 * 86400,))
    c.close()
    assert history.recently_viewed(10) == [2]


# ---------- hourly poll + budget accounting ----------

def _players_route(counts):
    def handler(req):
        a = int(req.url.params["appid"])
        n = counts.get(a)
        return httpx.Response(200, json={"response": {"player_count": n, "result": 1} if n is not None else {"result": 42}})
    respx.get(PLAYERS).mock(side_effect=handler)


@respx.mock
async def test_poll_counts_each_call_and_skips_sampled_apps(monkeypatch):
    monkeypatch.setattr(config, "TRACK_PLAYERS_MAX", 5)
    cache.set(sales.CATALOG_KEY, [{"appid": a, "review_count": a} for a in range(1, 9)], 3600)   # tracks 8,7,6,5,4
    _players_route({8: 800, 7: 700, 6: 600, 5: 500})                                             # 4 has no count (result 42)
    before = cache.api_calls_today()
    r = await game.poll_players()
    assert r["tracked"] == 5 and r["sampled"] == 4 and r["calls"] == 5
    assert cache.api_calls_today() - before == 5
    assert history.get_player_history(8)[0]["players"] == 800
    r2 = await game.poll_players()                                                               # same hour: only app 4 retried
    assert r2["tracked"] == 1 and r2["calls"] == 1
    assert cache.api_calls_today() - before == 6


@respx.mock
async def test_poll_stops_at_budget_guard(monkeypatch):
    monkeypatch.setattr(config, "DAILY_API_LIMIT", 3)
    monkeypatch.setattr(config, "TRACK_PLAYERS_MAX", 10)
    cache.set(sales.CATALOG_KEY, [{"appid": a, "review_count": a} for a in range(1, 9)], 3600)
    _players_route({a: a for a in range(1, 9)})
    r = await game.poll_players()
    assert r["stopped"] and cache.api_calls_today() == 3 and r["sampled"] == 3


@respx.mock
async def test_poll_survives_steam_errors():
    cache.set(sales.CATALOG_KEY, [{"appid": 1, "review_count": 1}], 3600)
    respx.get(PLAYERS).mock(return_value=httpx.Response(500))
    r = await game.poll_players()
    assert r["failed"] == 1 and r["sampled"] == 0


@respx.mock
async def test_poll_disabled_when_max_is_zero(monkeypatch):
    monkeypatch.setattr(config, "TRACK_PLAYERS_MAX", 0)
    cache.set(sales.CATALOG_KEY, [{"appid": 1, "review_count": 1}], 3600)
    assert (await game.poll_players())["tracked"] == 0


def test_parse_player_count():
    assert game.parse_player_count({"response": {"player_count": 5, "result": 1}}) == 5
    assert game.parse_player_count({"response": {"result": 42}}) is None
    assert game.parse_player_count({}) is None


# ---------- /api/game ----------

def _mock_game(store_items, news_items=None, players=1234, tags=None):
    respx.get(TAGLIST).mock(return_value=httpx.Response(200, json={"response": {"tags": [
        {"tagid": 1, "name": "Roguelike"}, {"tagid": 2, "name": "Action"}]}}))
    by_id = {s["appid"]: s for s in store_items}

    def items(req):
        want = [a["appid"] for a in json.loads(req.url.params["input_json"])["ids"]]
        out = []
        for a in want:
            if a in by_id:
                s = by_id[a]
                out.append({"appid": a, "id": a, "success": 1, "visible": True, "name": s["name"], "type": s["type"],
                            "tags": [{"tagid": 1, "weight": 90}, {"tagid": 2, "weight": 40}],
                            "basic_info": {"short_description": s["short_description"]},
                            "reviews": {"summary_filtered": {"review_count": 1000, "percent_positive": 97,
                                                             "review_score_label": "Overwhelmingly Positive"}},
                            "best_purchase_option": {"final_price_in_cents": "27500", "original_price_in_cents": "110000", "discount_pct": 75}})
            else:
                out.append({"id": a, "success": 2})
        return httpx.Response(200, json={"response": {"store_items": out}})
    respx.get(ITEMS).mock(side_effect=items)
    respx.get(PLAYERS).mock(return_value=httpx.Response(200, json={"response": {"player_count": players, "result": 1}}))
    respx.get(NEWS).mock(return_value=httpx.Response(200, json={"appnews": {"newsitems": news_items or []}}))


@respx.mock
def test_api_game_full_payload():
    _mock_game([item(10, "Hades")], [
        raw_news("Patch 1.2 <b>notes</b>", 1_700_000_000, ["patchnotes"], contents="[b]Fixed[/b] &lt;script&gt;x&lt;/script&gt; bug"),
        raw_news("Merch", 1_700_000_100, [])])
    c = TestClient(main.app)
    j = c.get("/api/game/10").json()
    assert j["name"] == "Hades" and j["price_final"] == 275 and j["price_original"] == 1100 and j["discount_pct"] == 75
    assert j["review_percent"] == 97 and j["review_count"] == 1000 and j["review_label"] == "Overwhelmingly Positive"
    assert j["tags"] == ["Roguelike", "Action"] and j["short_description"] == "Defy the god of the dead."
    assert j["store_url"] == "https://store.steampowered.com/app/10/"
    assert j["players"] == {"current": 1234, "source": "live"}
    assert [p["title"] for p in j["patches"]] == ["Patch 1.2 notes"] and [n["title"] for n in j["news"]] == ["Merch"]
    assert j["patches"][0]["excerpt"] == "Fixed x bug" and "<" not in json.dumps(j["patches"])
    assert len(j["price_history"]) == 1 and j["lowest_price"]["price_final"] == 275
    assert j["tracking_since"]["price"] == history.today() and j["tracking_since"]["players"] == history.iso_date(history.hour_bucket())
    assert "owned" not in j and "logged_in" not in j
    assert history.recently_viewed(5) == [10]                      # now tracked for hourly player polling


@respx.mock
def test_api_game_caches_players_and_news():
    _mock_game([item(10, "Hades")])
    c = TestClient(main.app)
    c.get("/api/game/10")
    n = len(respx.calls)
    c.get("/api/game/10")
    assert len(respx.calls) == n                                    # items, players (10 min) and news (3 h) all cached


@respx.mock
def test_api_game_404_for_unknown_and_non_games_with_negative_cache():
    _mock_game([item(20, "Some DLC", type_=4)])
    c = TestClient(main.app)
    assert c.get("/api/game/999").status_code == 404
    n = len(respx.calls)
    assert c.get("/api/game/999").status_code == 404
    assert len(respx.calls) == n                                    # negative answer cached
    assert c.get("/api/game/20").status_code == 404                 # DLC is not a game
    assert c.get("/api/game/0").status_code == 404
    assert c.get("/api/game/99999999999").status_code == 404
    assert c.get("/api/game/abc").status_code == 422
    assert history.recently_viewed(5) == []                         # 404s are never tracked


@respx.mock
def test_api_game_survives_news_and_player_failures():
    _mock_game([item(10, "Hades")])
    respx.get(PLAYERS).mock(return_value=httpx.Response(500))
    respx.get(NEWS).mock(return_value=httpx.Response(500))
    j = TestClient(main.app).get("/api/game/10").json()
    assert j["players"] is None and j["patches"] == [] and j["news_error"] is True and j["name"] == "Hades"


@respx.mock
def test_api_game_uses_snapshot_when_live_count_missing_and_downsamples():
    _mock_game([item(10, "Hades")])
    respx.get(PLAYERS).mock(return_value=httpx.Response(200, json={"response": {"result": 42}}))
    now = history.hour_bucket()
    c0 = cache._conn()
    with c0:
        c0.executemany("INSERT INTO player_history VALUES (10,?,?)", [(now - h * 3600 - 7200, 50 + h) for h in range(2000)])
    c0.close()
    j = TestClient(main.app).get("/api/game/10").json()
    assert len(j["player_history"]) <= 500
    assert j["players"]["source"] == "snapshot" and j["players"]["current"] > 0


@respx.mock
def test_api_game_personal_fields_from_cached_bundle_only():
    _mock_game([item(10, "Hades"), item(11, "Other")])
    c = TestClient(main.app)
    _login_mock()
    _login(c)
    assert c.get("/api/game/10").json()["logged_in"] is True and "owned" not in c.get("/api/game/10").json()   # no bundle yet
    cache.set(f"recs:{recommender.CACHE_VERSION}:{SID}", {
        "owned_ids": [11], "match_all": {"10": 83}, "recs": [],
        "library": {"games": [{"appid": 11, "hours": 42.5}]}, "profile": {"top_games": []}}, 3600)
    a = c.get("/api/game/10").json()
    assert a["owned"] is False and a["match_percent"] == 83 and "hours" not in a
    b = c.get("/api/game/11").json()
    assert b["owned"] is True and b["hours"] == 42.5 and "match_percent" not in b


def _login_mock():
    respx.post("https://steamcommunity.com/openid/login").mock(return_value=httpx.Response(200, text="is_valid:true\n"))


def test_api_game_rate_limit_60_per_minute(monkeypatch):
    assert main.GAME_RATE_LIMIT == 60
    async def boom(appid, steamid=None):
        return {"appid": appid}
    monkeypatch.setattr(game, "game_payload", boom)
    c = TestClient(main.app)
    codes = [c.get("/api/game/5").status_code for _ in range(62)]
    assert codes[:60] == [200] * 60 and codes[60:] == [429, 429]
    cache.set(sales.CATALOG_KEY, [], 3600)
    assert c.get("/api/sales?per_page=1").status_code == 200       # separate bucket


# ---------- /game/{appid} shell ----------

def test_game_page_uses_cached_item_and_escapes():
    cache.set(history.ITEM_KEY.format(10), item(10, name='Evil <script>alert(1)</script> & "Co"', short_description="A <b>game</b>."), 3600)
    r = TestClient(main.app).get("/game/10")
    h = r.text
    assert r.status_code == 200
    assert "<script>alert(1)" not in h and "&lt;script&gt;alert(1)&lt;/script&gt;" in h
    assert h.count("<h1") == 1 and '<link rel="canonical" href="http://localhost:8000/game/10">' in h
    assert "<title>Evil" in h and 'property="og:image"' in h and "noindex" not in h
    assert "{{" not in h and "A &lt;b&gt;game&lt;/b&gt;." in h
    assert 'data-appid="10"' in h and "noopener" in h


def test_game_page_generic_when_not_cached_and_no_steam_call():
    with respx.mock:
        r = TestClient(main.app).get("/game/777")
    assert r.status_code == 200 and "<title>Game details" in r.text and "noindex" not in r.text and 'og:image' not in r.text
    assert 'href="http://localhost:8000/game/777"' in r.text


def test_game_page_noindex_for_unknown():
    cache.set(history.ITEM_KEY.format(5), None, 600)               # cached negative
    cache.set(history.ITEM_KEY.format(6), item(6, type_=4), 600)   # not a game
    c = TestClient(main.app)
    for path in ("/game/5", "/game/6", "/game/abc", "/game/0"):
        r = c.get(path)
        assert r.status_code == 404 and '<meta name="robots" content="noindex">' in r.text, path
    assert "/game/" not in c.get("/sitemap.xml").text               # not in the sitemap yet


def test_game_page_security_headers_and_assets():
    r = TestClient(main.app).get("/game/10")
    assert "script-src 'self'" in r.headers["content-security-policy"]
    assert "<script>" not in r.text.replace('<script src=', '')    # no inline scripts
    assert 'style="' not in r.text


# ---------- /api/patches (dashboard) ----------

@respx.mock
def test_api_patches_requires_login():
    assert TestClient(main.app).get("/api/patches").status_code == 401


@respx.mock
async def test_latest_patches_for_user_top5_games_newest_5(monkeypatch):
    bundle = {"profile": {"top_games": [{"appid": a, "name": f"G{a}", "hours": 10} for a in range(1, 8)]}}  # 7 games; only 5 used
    async def fake_bundle(steamid, full=True):
        return bundle
    monkeypatch.setattr(recommender, "bundle_for_user", fake_bundle)

    def handler(req):
        a = int(req.url.params["appid"])
        return httpx.Response(200, json={"appnews": {"newsitems": [
            raw_news(f"Patch {a}.{i}", 1_700_000_000 + a * 1000 + i, ["patchnotes"]) for i in range(3)]}})
    route = respx.get(NEWS).mock(side_effect=handler)
    out = await game.latest_patches_for(SID)
    assert route.call_count == 5                                    # top 5 games only
    assert len(out["patches"]) == 5 and out["patches"][0]["game"] == "G5"
    assert [p["ts"] for p in out["patches"]] == sorted((p["ts"] for p in out["patches"]), reverse=True)
    await game.latest_patches_for(SID)
    assert route.call_count == 5                                    # cached


def test_plain_text_unescapes_steam_brackets():
    assert news.plain_text(r"\[ MAPS ] Fixed a spot") == "[ MAPS ] Fixed a spot"


@respx.mock
def test_old_cached_item_without_description_is_refetched_once():
    _mock_game([item(10, "Hades")])
    old = item(10, "Hades"); old.pop("short_description")
    cache.set(history.ITEM_KEY.format(10), old, 3600)
    assert TestClient(main.app).get("/api/game/10").json()["short_description"] == "Defy the god of the dead."
