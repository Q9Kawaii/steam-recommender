import json
import math
import re

import httpx
import respx
from fastapi.testclient import TestClient

from app import config, recommender as rec, steam
from app.main import app

SID = "76561198000000001"
OWNED = "https://api.steampowered.com/IPlayerService/GetOwnedGames/v1/"
ITEMS = "https://api.steampowered.com/IStoreBrowseService/GetItems/v1/"
TAGLIST = "https://api.steampowered.com/IStoreService/GetTagList/v1/"
SEARCH = "https://store.steampowered.com/search/results/"
FEATURED = "https://store.steampowered.com/api/featuredcategories"
OPENID = "https://steamcommunity.com/openid/login"


# ---------- pure functions ----------

def test_game_weight_is_log_scaled():
    assert rec.game_weight(0) == 0
    assert math.isclose(rec.game_weight(1000) / rec.game_weight(10), math.log1p(1000) / math.log1p(10))
    assert rec.game_weight(1000) < 4 * rec.game_weight(10)  # a 1000h game does not dominate


def test_taste_profile_weights_and_normalization():
    tags = {1: {"RPG": 3, "Action": 1}, 2: {"Puzzle": 5}, 3: {"Horror": 5}}
    played = [{"appid": 1, "hours": 100}, {"appid": 2, "hours": 1}, {"appid": 3, "hours": 0}]
    p = rec.build_taste_profile(played, tags)
    assert math.isclose(math.sqrt(sum(v * v for v in p.values())), 1.0)
    assert p["RPG"] > p["Action"] > p["Puzzle"] > 0
    assert "Horror" not in p  # zero playtime ignored


def test_empty_profile():
    assert rec.build_taste_profile([], {}) == {}
    assert rec.cosine({}, {"a": 1}) == 0.0


def test_cosine():
    assert math.isclose(rec.cosine({"a": 1, "b": 1}, {"a": 2, "b": 2}), 1.0)
    assert rec.cosine({"a": 1}, {"b": 1}) == 0.0


def test_review_score_shrinks_for_low_counts():
    assert rec.review_score(100, 50) < rec.review_score(100, 50000)
    assert math.isclose(rec.review_score(70, 10), 0.70)
    assert rec.review_score(None, 0) == 0.70
    assert rec.review_score(97, 288000) > 0.96


def test_match_percent_fallback_scale():
    assert rec.match_percent(0.0) == 0
    assert rec.match_percent(0.10) == 0
    assert rec.match_percent(0.45) == 50
    assert rec.match_percent(0.95) == 99


def test_match_percent_calibrated_to_owned_games():
    cal = rec.build_calibration([0.10, 0.20, 0.30, 0.35, 0.40, 0.45, 0.50, 0.70, 0.40])  # 9 games
    assert cal == (0.10, 0.40, 0.70)
    assert rec.match_percent(0.10, cal) == 0
    assert rec.match_percent(0.05, cal) == 0
    assert rec.match_percent(0.40, cal) == 85          # median owned game ~85%
    assert rec.match_percent(0.70, cal) == 99
    assert rec.match_percent(0.95, cal) == 99          # clamped
    assert 0 < rec.match_percent(0.25, cal) < 85
    assert rec.build_calibration([0.1, 0.2]) is None   # too few games -> fallback scale


def test_build_idf():
    docs = [{"Action": 5, "Roguelike": 3}, {"Action": 5, "Cooking": 3}, {"Action": 2}, {"Action": 1, "Puzzle": 9}]
    idf = rec.build_idf(docs)
    assert idf["Action"] == 0.0                        # in every doc
    assert math.isclose(idf["Roguelike"], math.log(4))
    assert idf["Roguelike"] > idf["Action"]
    assert rec.build_idf([]) == {}


def test_idf_and_stoplist_shape_vectors():
    idf = {"Roguelike": 2.0, "Singleplayer": 2.0, "Action": 0.1}
    v = rec.item_tag_vector({"Roguelike": 5, "Singleplayer": 5, "Action": 5}, idf)
    assert v["Roguelike"] > v["Singleplayer"] * 4      # stoplist damps to 0.2x
    assert v["Roguelike"] > v["Action"]
    assert "Singleplayer" in v and rec.STOP_WEIGHT == 0.2


def test_profile_caps_games_and_tags():
    tags = {i: {f"T{i}": 1} for i in range(1, 41)}
    played = [{"appid": i, "hours": 1000 - i} for i in range(1, 41)]
    p = rec.build_taste_profile(played, tags)
    assert len(p) == rec.PROFILE_GAMES                 # only top 30 games contribute
    many = {f"X{i}": 100 - i for i in range(40)}
    assert len(rec.item_tag_vector(many)) == rec.TAGS_PER_GAME


def test_similar_game_prefers_distinctive_shared_tags():
    idf = {"Open World": 0.1, "Action": 0.1, "Adventure": 0.1, "Souls-like": 3.0, "Dark Fantasy": 3.0, "Boss": 2.0}
    tags = {
        10: {"Open World": 9, "Action": 8, "Adventure": 7, "Souls-like": 1},      # generic overlap, huge playtime
        11: {"Souls-like": 9, "Dark Fantasy": 8, "Boss": 7},                      # distinctive overlap
        1: {"Open World": 9, "Action": 8, "Adventure": 7, "Souls-like": 6, "Dark Fantasy": 5, "Boss": 4},
    }
    played = [{"appid": 10, "hours": 500}, {"appid": 11, "hours": 5}]
    assert rec.similar_game(tags[1], played, tags, idf) == 11


def test_diversify_caps_similar_to():
    ranked = [(10 - i, i, "A" if i < 6 else "B" if i < 8 else None) for i in range(10)]
    out = rec.diversify(ranked, 5, cap=3)
    keys = [r[-1] for r in out]
    assert keys.count("A") == 3 and len(out) == 5
    assert [r[1] for r in out] == [0, 1, 2, 6, 7]      # greedy: skipped A's, took next best
    assert len(rec.diversify(ranked, 10, cap=3)) == 7        # strict cap: A x3 + B x2 + None x2, no backfill


def test_rank_cutoff_and_diversity_end_to_end():
    # 12 candidates: half share Hades-like tags, half are unrelated but hugely discounted.
    tags = {100: {"Roguelike": 10, "Action": 8, "Dungeon Crawler": 6}, 200: {"Roguelike": 9, "Action": 5, "Dungeon Crawler": 7}}
    cands = []
    for i in range(1, 7):
        tags[i] = {"Roguelike": 10, "Action": 8, "Dungeon Crawler": 6 - i * 0.1}
        cands.append(item(i, discount_pct=10))
    for i in range(7, 13):
        tags[i] = {"Cooking": 10, "Casual": 9, "Cute": 5}
        cands.append(item(i, discount_pct=90))
    played = [{"appid": 100, "hours": 80}, {"appid": 200, "hours": 30}]
    names = {100: "Hades", 200: "Dead Cells"}
    idf = rec.build_idf([tags[a] for a in tags])
    profile = rec.build_taste_profile(played, tags, idf)
    out = rec.rank_candidates(profile, cands, tags, played, names, top_n=10, idf=idf)
    assert all(r["appid"] <= 6 for r in out)           # unrelated 90%-off games excluded by min-similarity cutoff
    assert all(r["match_percent"] <= 99 for r in out)
    leads = [r["why"].split(" · ")[0] for r in out]
    for lead in set(leads):
        if lead.startswith("Similar to"):
            assert leads.count(lead) <= rec.MAX_PER_SIMILAR


def test_final_score_weights():
    s = rec.final_score(1.0, 100, 10 ** 9, 100)
    assert math.isclose(s, 0.70 + 0.20 * (100 * 10 ** 9 + 7000) / ((10 ** 9 + 100) * 100) + 0.10)
    assert rec.final_score(0.5, 90, 1000, 0) < rec.final_score(0.5, 90, 1000, 50)


def test_cache_version_in_key():
    assert rec.CACHE_VERSION != "" and rec.CACHE_VERSION != "v1"


def item(appid, **kw):
    d = {"appid": appid, "name": f"G{appid}", "type": 0, "visible": True, "discount_pct": 50,
         "review_count": 500, "percent_positive": 90, "review_label": "Very Positive",
         "price_final": 100.0, "price_original": 200.0, "header_image": "h.jpg", "tags": {}}
    d.update(kw)
    return d


def test_is_candidate_filters():
    assert rec.is_candidate(item(1), set())
    assert not rec.is_candidate(item(1), {1})                       # owned
    assert not rec.is_candidate(item(1, type=4), set())             # DLC
    assert not rec.is_candidate(item(1, visible=False), set())
    assert not rec.is_candidate(item(1, discount_pct=0), set())
    assert not rec.is_candidate(item(1, review_count=49), set())


def test_ranking_and_why_line():
    tags = {
        100: {"Roguelike": 10, "Action": 8, "Indie": 6, "RPG": 5},      # owned Hades-like
        200: {"Cooking": 10, "Casual": 9},                              # owned, short
        1: {"Roguelike": 10, "Action": 9, "Indie": 7, "RPG": 4},        # strong match
        2: {"Cooking": 10, "Casual": 8},                                # weak match
    }
    played = [{"appid": 100, "hours": 80}, {"appid": 200, "hours": 1}]
    names = {100: "Hades", 200: "Cooking Sim"}
    profile = rec.build_taste_profile(played, tags)
    cands = [item(2), item(1)]
    out = rec.rank_candidates(profile, cands, tags, played, names, top_n=10)
    assert [r["appid"] for r in out] == [1, 2]
    top = out[0]
    assert top["match_percent"] > out[1]["match_percent"]
    assert top["why"] == "Similar to Hades · 50% off · 90% positive"
    assert top["store_url"] == "https://store.steampowered.com/app/1/"


def test_why_fallback_to_tags():
    line = rec.why_line({"Roguelike": 5, "Action": 3}, [], {}, {}, 80, 94.0)
    assert line == "Matches your taste for Roguelike, Action · 80% off · 94% positive"


def test_top_n_limit():
    tags = {i: {"A": 1} for i in range(1, 30)}
    out = rec.rank_candidates({"A": 1.0}, [item(i) for i in range(1, 30)], tags, [], {}, top_n=10)
    assert len(out) == 10


# ---------- GetItems parsing ----------

RAW_ITEM = {
    "item_type": 0, "id": 1145360, "success": 1, "visible": True, "name": "Hades", "appid": 1145360, "type": 0,
    "tags": [{"tagid": 42804, "weight": 1050}, {"tagid": 3959, "weight": 765}],
    "reviews": {"summary_filtered": {"review_count": 288223, "percent_positive": 97,
                                     "review_score_label": "Overwhelmingly Positive"}},
    "assets": {"asset_url_format": "steam/apps/1145360/${FILENAME}?t=1", "header": "header.jpg"},
    "best_purchase_option": {"final_price_in_cents": "27500", "original_price_in_cents": "110000",
                             "discount_pct": 75},
}


def test_parse_store_item():
    it = steam.parse_store_item(RAW_ITEM)
    assert it["appid"] == 1145360 and it["type"] == 0 and it["visible"] is True
    assert it["tags"] == {42804: 1050, 3959: 765}
    assert it["review_count"] == 288223 and it["percent_positive"] == 97
    assert it["price_final"] == 275.0 and it["price_original"] == 1100.0 and it["discount_pct"] == 75
    assert it["header_image"].endswith("/steam/apps/1145360/header.jpg?t=1")


def test_parse_store_item_sparse():
    it = steam.parse_store_item({"appid": 5, "success": 1, "name": "X"})
    assert it["tags"] == {} and it["discount_pct"] == 0 and it["review_count"] == 0
    assert it["header_image"].endswith("/steam/apps/5/header.jpg")
    assert steam.parse_store_item({"id": 5, "success": 2}) is None


@respx.mock
async def test_get_items_batches_and_caches():
    route = respx.get(ITEMS).mock(side_effect=lambda req: httpx.Response(200, json={"response": {"store_items": [
        {**RAW_ITEM, "appid": a["appid"], "id": a["appid"]}
        for a in json.loads(req.url.params["input_json"])["ids"] if a["appid"] != 999]}}))
    ids = list(range(1, 121)) + [999]
    out = await steam.get_items(ids)
    assert route.call_count == 3  # 121 ids / 50 per batch
    assert len(out) == 120 and 999 not in out
    await steam.get_items([1, 2, 999])
    assert route.call_count == 3  # served from cache (incl. negative cache)
    sent = json.loads(route.calls[0].request.url.params["input_json"])
    assert sent["context"]["country_code"] == "IN" and sent["data_request"]["include_tag_count"] == 20


@respx.mock
async def test_get_items_counts_toward_budget():
    from app import cache
    respx.get(ITEMS).mock(return_value=httpx.Response(200, json={"response": {"store_items": []}}))
    before = cache.api_calls_today()
    await steam.get_items([1])
    assert cache.api_calls_today() == before + 1


@respx.mock
async def test_tag_names_cached():
    route = respx.get(TAGLIST).mock(return_value=httpx.Response(200, json={"response": {"tags": [
        {"tagid": 19, "name": "Action"}]}}))
    assert await steam.get_tag_names() == {19: "Action"}
    await steam.get_tag_names()
    assert route.call_count == 1


# ---------- endpoint ----------

def _mock_pipeline():
    respx.post(OPENID).mock(return_value=httpx.Response(200, text="is_valid:true\n"))
    respx.get(OWNED).mock(return_value=httpx.Response(200, json={"response": {"games": [
        {"appid": 100, "name": "Hades", "playtime_forever": 6000}]}}))
    respx.get(FEATURED).mock(return_value=httpx.Response(200, json={"specials": {"items": [
        {"id": 1, "type": 0, "name": "Cand", "discounted": True, "discount_percent": 50,
         "final_price": 10000, "original_price": 20000},
        {"id": 100, "type": 0, "name": "Hades", "discounted": True, "discount_percent": 50,
         "final_price": 10000, "original_price": 20000}]}}))
    respx.get(SEARCH).mock(return_value=httpx.Response(200, json={"results_html": "", "total_count": 0}))
    respx.get(TAGLIST).mock(return_value=httpx.Response(200, json={"response": {"tags": [
        {"tagid": 42804, "name": "Roguelike"}, {"tagid": 3959, "name": "Action"}]}}))

    def items(req):
        ids = [a["appid"] for a in json.loads(req.url.params["input_json"])["ids"]]
        return httpx.Response(200, json={"response": {"store_items": [
            {**RAW_ITEM, "appid": a, "id": a, "name": "Hades" if a == 100 else "Cand"} for a in ids]}})
    respx.get(ITEMS).mock(side_effect=items)


def _login(c):
    c.get("/auth/callback", params={
        "openid.ns": "http://specs.openid.net/auth/2.0", "openid.mode": "id_res",
        "openid.op_endpoint": "https://steamcommunity.com/openid/login",
        "openid.claimed_id": f"https://steamcommunity.com/openid/id/{SID}",
        "openid.identity": f"https://steamcommunity.com/openid/id/{SID}",
        "openid.return_to": "http://localhost:8000/auth/callback",
        "openid.signed": "signed", "openid.sig": "abc"}, follow_redirects=False)


@respx.mock
def test_recommendations_endpoint():
    _mock_pipeline()
    c = TestClient(app)
    assert c.get("/api/recommendations").status_code == 401
    _login(c)
    r = c.get("/api/recommendations")
    assert r.status_code == 200
    recs = r.json()["recommendations"]
    assert [x["appid"] for x in recs] == [1]  # owned Hades excluded
    x = recs[0]
    assert x["name"] == "Cand" and x["discount_pct"] == 75 and x["price_final"] == 275.0
    assert x["why"].startswith("Matches your taste for Roguelike") and 0 <= x["match_percent"] <= 100
    calls_before = len(respx.calls)
    assert c.get("/api/recommendations").status_code == 200  # served from 1h cache
    assert len(respx.calls) == calls_before


@respx.mock
def test_recommendations_private():
    respx.post(OPENID).mock(return_value=httpx.Response(200, text="is_valid:true\n"))
    respx.get(OWNED).mock(return_value=httpx.Response(200, json={"response": {}}))
    c = TestClient(app)
    _login(c)
    r = c.get("/api/recommendations")
    assert r.status_code == 403 and r.json() == {"error": "private_profile"}


@respx.mock
def test_recommendations_missing_key(monkeypatch):
    respx.post(OPENID).mock(return_value=httpx.Response(200, text="is_valid:true"))
    monkeypatch.setattr(config, "STEAM_API_KEY", "")
    c = TestClient(app)
    _login(c)
    assert c.get("/api/recommendations").status_code == 503


# ---------- pages ----------

def test_pages_seo():
    c = TestClient(app)
    for path, canon in [("/", "http://localhost:8000/"), ("/privacy", "http://localhost:8000/privacy")]:
        r = c.get(path)
        assert r.status_code == 200
        h = r.text
        assert len(re.findall(r"<h1[ >]", h)) == 1
        assert f'<link rel="canonical" href="{canon}">' in h
        assert re.search(r'<meta name="description" content="[^"]{30,}"', h)
        assert "<title>" in h and 'lang="en"' in h and 'property="og:title"' in h
        assert "Powered by Steam" in h
        assert "Not affiliated with or endorsed by Valve Corporation" in h
        assert "{{" not in h
    titles = {re.search(r"<title>(.*?)</title>", c.get(p).text).group(1) for p in ("/", "/privacy")}
    assert len(titles) == 2


def test_privacy_contents():
    t = TestClient(app).get("/privacy").text
    assert "SteamID64" in t and "mailto:yashdingar17@gmail.com" in t and "example.com" not in t and "TODO" not in t


def test_sitemap_robots_static():
    c = TestClient(app)
    s = c.get("/sitemap.xml")
    assert s.status_code == 200 and "xml" in s.headers["content-type"]
    assert "<loc>http://localhost:8000/</loc>" in s.text and "<loc>http://localhost:8000/privacy</loc>" in s.text
    r = c.get("/robots.txt").text
    assert "Disallow: /api/" in r and "Disallow: /auth/" in r and "sitemap.xml" in r
    assert c.get("/favicon.svg").headers["content-type"].startswith("image/svg")
    assert c.get("/static/style.css").status_code == 200
    assert c.get("/static/app.js").status_code == 200


# ---------- account value ----------

def _it(final=None, orig=None, free=False):
    return {"is_free": free, "has_price": final is not None, "price_final": final or 0.0,
            "price_original": orig or 0.0}


def test_compute_value_sums_free_unpriced():
    games = [{"appid": 1, "hours": 10}, {"appid": 2, "hours": 5}, {"appid": 3, "hours": 0},
             {"appid": 4, "hours": 1}, {"appid": 5, "hours": 0}, {"appid": 6, "hours": 0}]
    items = {1: _it(275.0, 1100.0), 2: _it(500.0, 500.0), 3: _it(300.0),  # no original -> final
             4: _it(free=True), 5: _it()}  # 5: no price (delisted); 6: missing entirely
    v = rec.compute_value(games, items)
    assert v == {"value_now": 1075, "value_full": 1900, "priced_games": 3, "free_games": 1,
                 "unpriced_games": 2, "cost_per_hour": round(1900 / 16)}


def test_compute_value_zero_price_is_free_and_zero_hours():
    v = rec.compute_value([{"appid": 1, "hours": 0}], {1: _it(0.0, 0.0)})
    assert v["free_games"] == 1 and v["priced_games"] == 0 and v["cost_per_hour"] is None
    assert rec.compute_value([], {})["value_full"] == 0


def test_parse_store_item_price_flags():
    assert steam.parse_store_item(RAW_ITEM)["has_price"] is True
    sparse = steam.parse_store_item({"id": 5, "success": 1, "is_free": True})
    assert sparse["is_free"] is True and sparse["has_price"] is False


@respx.mock
def test_profile_endpoint_value_and_no_extra_calls():
    _mock_pipeline()
    c = TestClient(app)
    _login(c)
    r = c.get("/api/profile")
    assert r.status_code == 200
    assert r.json()["value"] == {"value_now": 275, "value_full": 1100, "priced_games": 1, "free_games": 0,
                                 "unpriced_games": 0, "cost_per_hour": 11}
    items_calls = [x for x in respx.calls if "GetItems" in str(x.request.url)]
    assert len(items_calls) == 1  # owned + candidates share a single batched GetItems
    n = len(respx.calls)
    assert c.get("/api/recommendations").status_code == 200  # same cached bundle
    assert len(respx.calls) == n
