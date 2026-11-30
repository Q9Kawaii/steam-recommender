"""Tests for the specials pool expansion and the public /api/sales + /sales page."""
import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from app import config, sales, steam
from app.main import app
from tests.test_features import raw, mock
from tests.test_recommender import FEATURED, SEARCH, _login


def rows(ids, pct=50):
    return "".join(
        f'<a href="x" data-ds-appid="{a}" data-ds-itemkey="App_{a}"><span class="title">G{a}</span>'
        f'<div data-price-final="10000" data-discount="{pct}"><div class="discount_original_price">Rs 200</div></div></a>\n'
        for a in ids)


# ---------- pool expansion ----------

@respx.mock
async def test_pool_pages_until_exhausted():
    respx.get(FEATURED).mock(return_value=httpx.Response(500))
    route = respx.get(SEARCH).mock(side_effect=[
        httpx.Response(200, json={"results_html": rows(range(1, 101)), "total_count": 250}),
        httpx.Response(200, json={"results_html": rows(range(101, 201)), "total_count": 250}),
        httpx.Response(200, json={"results_html": rows(range(201, 251)), "total_count": 250}),
        httpx.Response(200, json={"results_html": "", "total_count": 250}),
    ])
    s = await steam.get_specials()
    assert [x["appid"] for x in s] == list(range(1, 251))  # order of appearance preserved
    assert route.call_count == 3  # stopped at total_count, no extra page
    assert route.calls[1].request.url.params["start"] == "100"


@respx.mock
async def test_pool_stops_at_cap(monkeypatch):
    monkeypatch.setattr(config, "SALES_POOL_MAX", 150)
    respx.get(FEATURED).mock(return_value=httpx.Response(200, json={"specials": {"items": [
        {"id": 9000, "type": 0, "name": "Feat", "discounted": True, "discount_percent": 10,
         "final_price": 100, "original_price": 200}]}}))
    route = respx.get(SEARCH).mock(side_effect=lambda req: httpx.Response(200, json={
        "results_html": rows(range(int(req.url.params["start"]) + 1, int(req.url.params["start"]) + 101)),
        "total_count": 5000}))
    s = await steam.get_specials()
    assert len(s) == 150 and route.call_count == 2
    assert 9000 not in {x["appid"] for x in s}  # cap is hard, featured only fills spare room


@respx.mock
async def test_pool_uses_featured_when_search_fails_and_is_cached():
    respx.get(FEATURED).mock(return_value=httpx.Response(200, json={"specials": {"items": [
        {"id": 5, "type": 0, "name": "F", "discounted": True, "discount_percent": 10,
         "final_price": 100, "original_price": 200}]}}))
    respx.get(SEARCH).mock(return_value=httpx.Response(500))
    assert [x["appid"] for x in await steam.get_specials()] == [5]
    n = len(respx.calls)
    await steam.get_specials()
    assert len(respx.calls) == n


@respx.mock
async def test_pool_partial_failure_keeps_pages_and_is_not_cached_long():
    from app import cache
    respx.get(FEATURED).mock(return_value=httpx.Response(500))
    respx.get(SEARCH).mock(side_effect=lambda req: httpx.Response(500) if req.url.params["start"] != "0" else
                           httpx.Response(200, json={"results_html": rows(range(1, 101)), "total_count": 300}))
    s = await steam.get_specials()
    assert [x["appid"] for x in s] == list(range(1, 101))
    import sqlite3
    exp = sqlite3.connect(config.DB_PATH).execute("select expires from cache where key='specials:in'").fetchone()[0]
    import time
    assert exp - time.time() <= config.TTL_NEGATIVE + 5  # short TTL, retried soon


def test_pool_max_default_and_env(monkeypatch):
    assert config._int_env("SR_NOPE", 2000, 100, 10_000) == 2000
    monkeypatch.setenv("SR_X", "abc")
    assert config._int_env("SR_X", 2000, 100, 10_000) == 2000
    monkeypatch.setenv("SR_X", "99999")
    assert config._int_env("SR_X", 2000, 100, 10_000) == 10_000


@respx.mock
async def test_get_items_batches_count_in_budget():
    from app import cache
    from tests.test_recommender import ITEMS, TAGLIST  # noqa: F401
    respx.get(ITEMS).mock(return_value=httpx.Response(200, json={"response": {"store_items": []}}))
    await steam.get_items(list(range(1, 121)))  # 120 apps -> 3 batches of <=50
    assert respx.calls.call_count == 3 and cache.api_calls_today() == 3


# ---------- /api/sales ----------

TAGS = {"Action": 10, "RPG": 8, "Puzzle": 5}


def catalog_store():
    return [
        raw(1, "Alpha Quest", {"Action": 10, "RPG": 8}, pct=80, reviews=900, positive=95, final=20000, orig=100000),
        raw(2, "Beta Blocks", {"Puzzle": 9, "Singleplayer": 3}, pct=30, reviews=300, positive=75, final=70000, orig=100000),
        raw(3, "Gamma Gun", {"Action": 9, "Puzzle": 2}, pct=60, reviews=5000, positive=85, final=40000, orig=100000),
        raw(4, "Delta DLC", {"Action": 9}, pct=90, type_=4),                       # DLC: excluded
        raw(5, "Hidden", {"Action": 9}, pct=90, visible=False),                    # not visible: excluded
        raw(6, "NoDiscount", {"Action": 9}, pct=0),                                # not discounted: excluded
        raw(7, "Epsilon Edge", {"RPG": 9, "Action": 1}, pct=90, reviews=20, positive=60, final=5000, orig=50000),
    ]


def setup_api(owned=None):
    store = catalog_store()
    mock(owned or [], store, specials_ids=[1, 2, 3, 4, 5, 6, 7])
    return TestClient(app)


def names(r):
    return [i["name"] for i in r.json()["items"]]


@respx.mock
def test_sales_public_shape_and_games_only():
    c = setup_api()
    r = c.get("/api/sales")  # no cookie
    assert r.status_code == 200
    j = r.json()
    assert j["total"] == 4 and j["page"] == 1 and j["per_page"] == 48 and j["personalized"] is False
    assert j["sort"] == "discount"
    assert names(r) == ["Epsilon Edge", "Alpha Quest", "Gamma Gun", "Beta Blocks"]  # discount desc, no DLC/hidden/0%
    it = j["items"][1]
    assert set(it) == {"appid", "name", "header_image", "store_url", "price_final", "price_original", "discount_pct",
                       "review_percent", "review_label", "review_count", "tags"}  # no owned/match when anonymous
    assert it["price_final"] == 200.0 and it["price_original"] == 1000.0 and it["tags"] == ["Action", "RPG"]
    assert it["store_url"].endswith("/app/1/")
    n = len(respx.calls)
    c.get("/api/sales?sort=price")
    assert len(respx.calls) == n  # served from cache, no extra Steam calls


@respx.mock
def test_sales_filters():
    c = setup_api()
    assert names(c.get("/api/sales?q=quest")) == ["Alpha Quest"]
    assert names(c.get("/api/sales?q=GAMMA gun")) == ["Gamma Gun"]
    assert names(c.get("/api/sales?max_price=400")) == ["Epsilon Edge", "Alpha Quest", "Gamma Gun"]
    assert names(c.get("/api/sales?max_price=50")) == ["Epsilon Edge"]
    assert names(c.get("/api/sales?min_discount=60")) == ["Epsilon Edge", "Alpha Quest", "Gamma Gun"]
    assert names(c.get("/api/sales?min_discount=90")) == ["Epsilon Edge"]
    assert names(c.get("/api/sales?min_reviews_pct=80")) == ["Alpha Quest", "Gamma Gun"]
    assert names(c.get("/api/sales?tag=puzzle")) == ["Gamma Gun", "Beta Blocks"]  # case-insensitive
    assert names(c.get("/api/sales?tag=RPG&max_price=300")) == ["Epsilon Edge", "Alpha Quest"]
    r = c.get("/api/sales?q=zzz")
    assert r.json()["total"] == 0 and r.json()["items"] == [] and r.json()["facets"] == []


@respx.mock
def test_sales_sorts():
    c = setup_api()
    assert names(c.get("/api/sales?sort=price")) == ["Epsilon Edge", "Alpha Quest", "Gamma Gun", "Beta Blocks"]
    assert names(c.get("/api/sales?sort=reviews")) == ["Alpha Quest", "Gamma Gun", "Beta Blocks", "Epsilon Edge"]
    # newest = order of appearance in the specials listing
    assert names(c.get("/api/sales?sort=newest")) == ["Alpha Quest", "Beta Blocks", "Gamma Gun", "Epsilon Edge"]
    r = c.get("/api/sales?sort=match")  # anonymous: falls back to discount
    assert r.status_code == 200 and r.json()["sort"] == "discount"
    assert names(r)[0] == "Epsilon Edge"


@respx.mock
def test_sales_tag_facets():
    c = setup_api()
    f = c.get("/api/sales").json()["facets"]
    assert f[0] == {"name": "Action", "count": 3}  # Alpha, Gamma, Epsilon
    assert {"name": "Puzzle", "count": 2} in f and {"name": "RPG", "count": 2} in f
    assert all(set(x) == {"name", "count"} for x in f) and len(f) <= 30
    # facets honour the other filters but not the tag itself
    f2 = c.get("/api/sales?tag=Puzzle&max_price=300").json()["facets"]
    assert {"name": "Action", "count": 2} in f2 and {"name": "Puzzle", "count": 0} not in f2


@respx.mock
def test_sales_pagination_and_facet_cap():
    store = [raw(i, f"G{i:03d}", {"Action": 5}, pct=1 + i % 90, reviews=100 + i) for i in range(1, 108)]
    mock([], store)
    c = TestClient(app)
    r1 = c.get("/api/sales?per_page=50&sort=newest").json()
    r3 = c.get("/api/sales?per_page=50&page=3&sort=newest").json()
    assert r1["total"] == 107 and len(r1["items"]) == 50 and len(r3["items"]) == 7
    assert r1["items"][0]["name"] == "G001" and r3["items"][0]["name"] == "G101"
    assert c.get("/api/sales?per_page=50&page=9").json()["items"] == []  # past the end: empty, not an error
    assert len(c.get("/api/sales").json()["items"]) == 48  # default per_page
    assert len(c.get("/api/sales?per_page=96").json()["items"]) == 96


@respx.mock
def test_sales_validation():
    c = setup_api()
    for bad in ("page=0", "per_page=0", "per_page=97", "max_price=-1", "min_discount=101", "min_discount=-5",
                "min_reviews_pct=101", "sort=bogus", "hide_owned=maybe", "page=abc", "q=" + "x" * 101):
        assert c.get("/api/sales?" + bad).status_code == 422, bad
    assert c.get("/api/sales?per_page=96&page=1&min_discount=0&max_price=0").status_code == 200


@respx.mock
def test_sales_logged_in_owned_and_match():
    owned = [{"appid": 1, "name": "Alpha Quest", "playtime_forever": 6000},
             {"appid": 2, "name": "Beta Blocks", "playtime_forever": 600}]
    c = setup_api(owned)
    _login(c)
    j = c.get("/api/sales").json()
    assert j["personalized"] is True
    by = {i["name"]: i for i in j["items"]}
    assert by["Alpha Quest"]["owned"] is True and by["Beta Blocks"]["owned"] is True
    assert by["Gamma Gun"]["owned"] is False and 0 <= by["Gamma Gun"]["match_percent"] <= 99
    assert "match_percent" not in by["Alpha Quest"]  # owned games have no match
    # hide_owned only for logged in users
    r = c.get("/api/sales?hide_owned=true")
    assert names(r) == ["Epsilon Edge", "Gamma Gun"] and r.json()["total"] == 2
    # match sort: Action/RPG taste -> Epsilon (RPG) and Gamma (Action) beat nothing-in-common games; descending order
    m = [i["match_percent"] for i in c.get("/api/sales?sort=match&hide_owned=true").json()["items"]]
    assert m == sorted(m, reverse=True) and c.get("/api/sales?sort=match").json()["sort"] == "match"
    # anonymous client on the same server still gets the public shape
    anon = TestClient(app).get("/api/sales?hide_owned=true")
    assert anon.json()["total"] == 4 and anon.json()["personalized"] is False and "owned" not in anon.json()["items"][0]


@respx.mock
def test_sales_private_profile_degrades_to_public():
    mock([], catalog_store(), specials_ids=[1, 2, 3])
    respx.get("https://api.steampowered.com/IPlayerService/GetOwnedGames/v1/").mock(
        return_value=httpx.Response(200, json={"response": {}}))
    c = TestClient(app)
    _login(c)
    r = c.get("/api/sales?sort=match")
    assert r.status_code == 200 and r.json()["personalized"] is False and r.json()["sort"] == "discount"


@respx.mock
def test_recommendations_still_work_with_larger_pool():
    owned = [{"appid": 1, "name": "Alpha Quest", "playtime_forever": 6000}]
    c = setup_api(owned)
    _login(c)
    r = c.get("/api/recommendations")
    assert r.status_code == 200 and all(x["appid"] != 1 for x in r.json()["recommendations"])


# ---------- /sales page ----------

def test_sales_page_seo_nav_and_sitemap():
    c = TestClient(app)
    r = c.get("/sales")
    assert r.status_code == 200
    h = r.text
    assert h.count("<h1") == 1 and "{{" not in h
    assert "<title>Steam Sale India" in h and "every game on sale right now" in h
    assert '<meta name="description"' in h
    assert '<link rel="canonical" href="http://localhost:8000/sales">' in h
    assert '<a href="/sales" aria-current="page">Sales</a>' in h
    assert h.index('>Picks<') < h.index('>Sales<') < h.index('>Calculator<')
    assert "/sales</loc>" in c.get("/sitemap.xml").text
    assert "style=" not in h  # CSP: no inline styles


def test_landing_links_to_sales():
    h = TestClient(app).get("/").text
    assert 'href="/sales"' in h and 'id="all-sales"' in h
