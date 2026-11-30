"""Tests for /api/deals, /api/profile, and the extended /api/recommendations."""
import json

import httpx
import respx
from fastapi.testclient import TestClient

from app import recommender as rec
from app.main import app
from tests.test_recommender import FEATURED, ITEMS, OWNED, SEARCH, TAGLIST, _login, item

NAMES = ["Roguelike", "Action", "RPG", "Puzzle", "Singleplayer"] + [f"G{i}" for i in range(18)]
TAGIDS = {n: 100 + i for i, n in enumerate(NAMES)}


def raw(appid, name, tags, *, pct=50, reviews=1000, positive=90, final=10000, orig=20000, type_=0, visible=True):
    return {"appid": appid, "id": appid, "success": 1, "visible": visible, "name": name, "type": type_,
            "tags": [{"tagid": TAGIDS[t], "weight": w} for t, w in tags.items()],
            "reviews": {"summary_filtered": {"review_count": reviews, "percent_positive": positive,
                                             "review_score_label": "Very Positive"}},
            "best_purchase_option": {"final_price_in_cents": str(final), "original_price_in_cents": str(orig),
                                     "discount_pct": pct}}


def mock(owned, store_items, specials_ids=None):
    respx.post("https://steamcommunity.com/openid/login").mock(return_value=httpx.Response(200, text="is_valid:true\n"))
    respx.get(OWNED).mock(return_value=httpx.Response(200, json={"response": {"games": owned}}))
    ids = specials_ids or [s["appid"] for s in store_items]
    respx.get(FEATURED).mock(return_value=httpx.Response(200, json={"specials": {"items": [
        {"id": a, "type": 0, "name": f"S{a}", "discounted": True, "discount_percent": 50,
         "final_price": 100, "original_price": 200} for a in ids]}}))
    respx.get(SEARCH).mock(return_value=httpx.Response(200, json={"results_html": "", "total_count": 0}))
    respx.get(TAGLIST).mock(return_value=httpx.Response(200, json={"response": {"tags": [
        {"tagid": v, "name": k} for k, v in TAGIDS.items()]}}))
    by_id = {s["appid"]: s for s in store_items}

    def items(req):
        want = [a["appid"] for a in json.loads(req.url.params["input_json"])["ids"]]
        return httpx.Response(200, json={"response": {"store_items": [by_id[a] for a in want if a in by_id]}})
    respx.get(ITEMS).mock(side_effect=items)


# ---------- deals ----------

@respx.mock
def test_deals_public_ranked_and_filtered():
    rog = {"Roguelike": 10, "Action": 8, "RPG": 5, "Puzzle": 3}
    store = [
        raw(1, "Great", rog, pct=80, reviews=50000, positive=96),
        raw(2, "Okay", rog, pct=30, reviews=5000, positive=80),
        raw(3, "FewReviews", rog, pct=90, reviews=499, positive=99),    # < 500 reviews
        raw(4, "SomeDLC", rog, pct=90, reviews=9000, positive=99, type_=4),
        raw(5, "Hidden", rog, pct=90, reviews=9000, positive=99, visible=False),
        raw(6, "NoDiscount", rog, pct=0, reviews=9000, positive=99),
        raw(7, "Mid", rog, pct=60, reviews=3000, positive=90),
    ]
    mock([], store)
    c = TestClient(app)
    r = c.get("/api/deals")  # no cookie
    assert r.status_code == 200
    j = r.json()
    assert [d["name"] for d in j["deals"]] == ["Great", "Mid", "Okay"] and j["count"] == 3
    d = j["deals"][0]
    assert set(d) == {"appid", "name", "header_image", "store_url", "price_final", "price_original",
                      "discount_pct", "review_percent", "review_label", "tags"}
    assert d["tags"] == ["Roguelike", "Action", "RPG"] and d["price_final"] == 100.0
    n = len(respx.calls)
    assert c.get("/api/deals").json() == j and len(respx.calls) == n  # 6h cache


@respx.mock
def test_deals_capped_at_24():
    store = [raw(i, f"G{i}", {"Action": 5}, pct=10 + i % 80, reviews=1000 + i) for i in range(1, 41)]
    mock([], store)
    assert TestClient(app).get("/api/deals").json()["count"] == 24


# ---------- profile ----------

@respx.mock
def test_profile_numbers():
    owned = [
        {"appid": 10, "name": "Hades", "playtime_forever": 6000},     # 100h
        {"appid": 11, "name": "Celeste", "playtime_forever": 1200},   # 20h
        {"appid": 12, "name": "Untouched1", "playtime_forever": 0},
        {"appid": 13, "name": "Untouched2", "playtime_forever": 0},
    ]
    store = [raw(10, "Hades", {"Roguelike": 10, "Action": 8}), raw(11, "Celeste", {"Puzzle": 9, "Action": 3}),
             raw(1, "Cand", {"Roguelike": 10, "Action": 8})]
    mock(owned, store, specials_ids=[1])
    c = TestClient(app)
    assert c.get("/api/profile").status_code == 401
    _login(c)
    r = c.get("/api/profile")
    assert r.status_code == 200
    p = r.json()
    assert (p["games_owned"], p["games_played"], p["total_hours"], p["backlog_percent"]) == (4, 2, 120.0, 50)
    assert [g["name"] for g in p["top_games"]] == ["Hades", "Celeste"]
    assert p["top_games"][0]["hours"] == 100.0 and p["top_games"][0]["header_image"]
    tags = p["top_tags"]
    assert tags[0]["weight"] == 100 and all(0 <= t["weight"] <= 100 for t in tags)
    assert [t["weight"] for t in tags] == sorted((t["weight"] for t in tags), reverse=True)
    assert {t["name"] for t in tags} <= set(NAMES)
    n = len(respx.calls)
    c.get("/api/recommendations")
    c.get("/api/profile")
    assert len(respx.calls) == n  # shares the per-user cache, no extra Steam calls


def test_summarize_profile_empty_library():
    p = rec.summarize_profile([], {}, {}, {})
    assert p == {"games_owned": 0, "games_played": 0, "total_hours": 0, "backlog_percent": 0,
                 "top_games": [], "top_tags": []}


def test_summarize_profile_caps_lists():
    games = [{"appid": i, "hours": float(i)} for i in range(1, 12)]
    prof = {f"t{i}": float(i) for i in range(1, 15)}
    p = rec.summarize_profile(games, prof, {}, {})
    assert len(p["top_games"]) == 5 and len(p["top_tags"]) == 8
    assert p["top_games"][0]["appid"] == 11 and p["top_tags"][0] == {"name": "t14", "weight": 100}


# ---------- recommendations ----------

def _recs_setup():
    rog = {"Roguelike": 10, "Action": 8, "RPG": 5, "Singleplayer": 4}
    owned = [{"appid": 10, "name": "Hades", "playtime_forever": 6000},
             {"appid": 11, "name": "Celeste", "playtime_forever": 600}]  # gives the tags a non-zero IDF
    store = [raw(10, "Hades", rog), raw(11, "Celeste", {"Puzzle": 9, "G0": 5})]
    prices = [(1, 300, 80, 97), (2, 100, 20, 85), (3, 200, 50, 91), (4, 50, 70, 70)]
    for a, price, pct, pos in prices:
        store.append(raw(a, f"C{a}", rog, pct=pct, positive=pos, final=price * 100, orig=price * 200))
    mock(owned, store, specials_ids=[a for a, *_ in prices])
    c = TestClient(app)
    _login(c)
    return c


@respx.mock
def test_recs_fields_filters_sort_validation():
    c = _recs_setup()
    base = c.get("/api/recommendations").json()["recommendations"]
    assert len(base) == 4
    x = base[0]
    assert x["tags"] == ["Roguelike", "Action", "RPG", "Singleplayer"]
    assert x["shared_tags"] == ["Roguelike", "Action", "RPG"]  # up to 3, no meta tags like Singleplayer
    n = len(respx.calls)

    def ids(**q):
        r = c.get("/api/recommendations", params=q)
        assert r.status_code == 200
        return [x["appid"] for x in r.json()["recommendations"]]

    assert ids(max_price=200) == [x["appid"] for x in base if x["price_final"] <= 200] and ids(max_price=0) == []
    assert set(ids(min_discount=50)) == {1, 3, 4}
    assert ids(sort="price") == [4, 2, 3, 1]
    assert ids(sort="discount") == [1, 4, 3, 2]
    assert ids(sort="reviews") == [1, 3, 2, 4]
    assert ids(sort="match") == [x["appid"] for x in base]
    assert ids(max_price=250, min_discount=30, sort="price") == [4, 3]
    assert len(respx.calls) == n  # filters apply to the cached list: no recompute / no Steam calls

    for bad in ({"max_price": "abc"}, {"max_price": -1}, {"min_discount": "x"}, {"min_discount": 101},
                {"min_discount": -5}, {"sort": "random"}):
        assert c.get("/api/recommendations", params=bad).status_code == 422, bad


@respx.mock
def test_recs_returns_up_to_30():
    # 6 owned games, each with its own tag triple; 7 candidates per group -> cap of 5 per "Similar to" -> 30.
    owned, store, ids = [], [], []
    for g in range(6):
        t = {f"G{3 * g}": 10, f"G{3 * g + 1}": 8, f"G{3 * g + 2}": 6}
        owned.append({"appid": 100 + g, "name": f"Own{g}", "playtime_forever": 6000})
        store.append(raw(100 + g, f"Own{g}", t))
        for k in range(7):
            a = 1 + g * 7 + k
            store.append(raw(a, f"C{a}", t, pct=20 + k))
            ids.append(a)
    mock(owned, store, specials_ids=ids)
    c = TestClient(app)
    _login(c)
    j = c.get("/api/recommendations").json()
    assert j["count"] == 30 == len(j["recommendations"])
    leads = [r["why"].split(" · ")[0] for r in j["recommendations"]]
    assert all(leads.count(x) == 5 for x in set(leads)) and len(set(leads)) == 6


def test_diversity_cap_at_30():
    ranked = [(100 - i, i, "ABCDEFGH"[i % 8]) for i in range(40)]
    out = rec.diversify(ranked, rec.TOP_N)
    keys = [r[-1] for r in out]
    assert rec.TOP_N == 30 and rec.MAX_PER_SIMILAR == 5
    assert len(out) == 30 and all(keys.count(k) <= 5 for k in set(keys))


def test_rank_diversity_at_30_via_why_lines():
    tags = {100: {"Roguelike": 10, "Action": 8, "RPG": 6}, 200: {"Roguelike": 9, "Action": 5, "RPG": 7}}
    cands = []
    for i in range(1, 41):
        tags[i] = {"Roguelike": 10, "Action": 8, "RPG": 6 - i * 0.01}
        cands.append(item(i))
    played = [{"appid": 100, "hours": 80}, {"appid": 200, "hours": 30}]
    names = {100: "Hades", 200: "Dead Cells"}
    idf = rec.build_idf(list(tags.values()))
    out = rec.rank_candidates(rec.build_taste_profile(played, tags, idf), cands, tags, played, names, idf=idf)
    leads = [r["why"].split(" · ")[0] for r in out]
    assert len(out) <= 30 and all(leads.count(x) <= 5 for x in set(leads))
    assert all("tags" in r and "shared_tags" in r for r in out)


def test_named_tags_handles_json_roundtripped_keys():
    # cached items come back from SQLite JSON with string tag ids
    assert rec._named_tags({"tags": {"5": 3, 6: 2}}, {5: "A", 6: "B"}) == {"A": 3.0, "B": 2.0}


def test_summarize_profile_excludes_meta_tags():
    prof = {"Free to Play": 99.0, "Early Access": 98.0, "Roguelike": 5.0, "RPG": 4.0}
    names = [t["name"] for t in rec.summarize_profile([], prof, {}, {})["top_tags"]]
    assert names == ["Roguelike", "RPG"]
    assert {"free to play", "early access", "massively multiplayer", "remake", "sequel", "addictive",
            "replay value", "fast-paced", "moddable", "family friendly", "great for beginners"} <= rec.STOP_TAGS
    assert not {"pvp", "pve", "competitive", "difficult"} & rec.STOP_TAGS


# ---------- calculator ----------

def _lib_setup():
    owned = [
        {"appid": 10, "name": "Hades", "playtime_forever": 6000},        # 100h
        {"appid": 11, "name": "Celeste", "playtime_forever": 1200},      # 20h
        {"appid": 12, "name": "Untouched", "playtime_forever": 0},
        {"appid": 13, "name": "FreeGame", "playtime_forever": 60},
        {"appid": 14, "name": "Delisted", "playtime_forever": 120},
    ]
    store = [raw(10, "Hades", {"Roguelike": 10, "Action": 8}, final=10000, orig=20000, pct=50),
             raw(11, "Celeste", {"Puzzle": 9, "Action": 3}, final=40000, orig=40000, pct=0),
             raw(12, "Untouched", {"Roguelike": 5}, final=30000, orig=30000, pct=0),
             raw(13, "FreeGame", {"Action": 5}, final=0, orig=0, pct=0),
             raw(1, "Cand", {"Roguelike": 10, "Action": 8})]
    mock(owned, store, specials_ids=[1])


@respx.mock
def test_library_value_shape_and_totals():
    _lib_setup()
    c = TestClient(app)
    assert c.get("/api/library-value").status_code == 401
    _login(c)
    r = c.get("/api/library-value")
    assert r.status_code == 200
    j = r.json()
    by = {g["appid"]: g for g in j["games"]}
    assert len(j["games"]) == 5
    keys = {"appid", "name", "header_image", "store_url", "hours", "price_now", "price_full", "discount_pct",
            "is_free", "unpriced", "cost_per_hour", "tags"}
    assert all(keys <= set(g) for g in j["games"])
    assert (by[10]["price_now"], by[10]["price_full"], by[10]["discount_pct"]) == (100, 200, 50)
    assert by[10]["cost_per_hour"] == 2.0 and len(by[10]["tags"]) <= 3
    assert by[12]["hours"] == 0 and by[12]["cost_per_hour"] is None
    assert by[13]["is_free"] and not by[13]["unpriced"] and by[13]["price_full"] is None
    assert by[14]["unpriced"] and not by[14]["is_free"]
    t = j["totals"]
    assert (t["value_full"], t["value_now"]) == (900, 800)
    assert (t["games"], t["priced_games"], t["free_games"], t["unpriced_games"]) == (5, 3, 1, 1)
    assert t["total_hours"] == 123.0 and t["never_played"] == 1 and t["never_played_pct"] == 20
    assert t["avg_price"] == 300 and t["backlog_value"] == 300 and t["backlog_games"] == 1
    assert t["cost_per_hour"] == round(900 / 123)
    spent = sum(x["value"] for x in j["by_tag"])
    assert spent <= 900 and abs(spent - 900) <= len(j["by_tag"]) + 1 or len(j["by_tag"]) == 8
    assert [x["value"] for x in j["by_tag"]] == sorted((x["value"] for x in j["by_tag"]), reverse=True)
    n = len(respx.calls)
    c.get("/api/profile"); c.get("/api/library-value")
    assert len(respx.calls) == n  # same cached bundle


def test_library_value_pure_split_across_tags():
    items = {1: {"appid": 1, "has_price": True, "price_final": 600, "price_original": 600, "discount_pct": 0,
                 "header_image": "h"}}
    out = rec.library_value([{"appid": 1, "hours": 3}], items, {1: {"A": 3, "B": 2, "C": 1, "D": 1}}, {1: "G"})
    assert {t["name"]: t["value"] for t in out["by_tag"]} == {"A": 200, "B": 200, "C": 200}


# ---------- pages / nav ----------

def test_calculator_page_seo_and_sitemap():
    c = TestClient(app)
    r = c.get("/calculator")
    assert r.status_code == 200
    h = r.text
    assert h.count("<h1") == 1
    assert '<link rel="canonical" href="http://localhost:8000/calculator">' in h
    assert '<meta name="description"' in h and "<title>" in h
    assert "{{" not in h
    assert "/calculator</loc>" in c.get("/sitemap.xml").text


def test_nav_on_all_pages_with_current_marker():
    c = TestClient(app)
    for path in ("/", "/privacy", "/calculator"):
        h = c.get(path).text
        assert 'aria-label="Main"' in h and 'href="/calculator"' in h and 'href="/"' in h, path
        if path == "/privacy":  # not a nav item: nothing marked current
            assert 'aria-current="page"' not in h
        else:
            assert h.count('aria-current="page"') == 1 and f'<a href="{path}" aria-current="page">' in h, path
        assert "/calendar" not in h and "/tags" not in h
