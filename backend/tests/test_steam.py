import time

import httpx
import pytest
import respx

from app import cache, config, steam

OWNED = "https://api.steampowered.com/IPlayerService/GetOwnedGames/v1/"
APPD = "https://store.steampowered.com/api/appdetails"
SEARCH = "https://store.steampowered.com/search/results/"
FEATURED = "https://store.steampowered.com/api/featuredcategories"


@respx.mock
async def test_owned_games_parsing_and_cache():
    route = respx.get(OWNED).mock(return_value=httpx.Response(200, json={"response": {"game_count": 2, "games": [
        {"appid": 1, "name": "A", "playtime_forever": 120, "img_icon_url": "x"},
        {"appid": 2, "name": "B", "playtime_forever": 0}]}}))
    g = await steam.get_owned_games("76561198000000001")
    assert [(x["appid"], x["hours"]) for x in g] == [(1, 2.0), (2, 0.0)]
    assert "include_appinfo=1" in str(route.calls[0].request.url)
    assert "include_played_free_games=1" in str(route.calls[0].request.url)
    await steam.get_owned_games("76561198000000001")
    assert route.call_count == 1  # cached


@respx.mock
async def test_private_profile_detected():
    route = respx.get(OWNED).mock(return_value=httpx.Response(200, json={"response": {}}))
    with pytest.raises(steam.PrivateProfile):
        await steam.get_owned_games("76561198000000002")
    with pytest.raises(steam.PrivateProfile):  # negative cached
        await steam.get_owned_games("76561198000000002")
    assert route.call_count == 1


async def test_missing_key(monkeypatch):
    monkeypatch.setattr(config, "STEAM_API_KEY", "")
    with pytest.raises(steam.MissingApiKey):
        await steam.get_owned_games("76561198000000003")


@respx.mock
async def test_appdetails_parsing():
    respx.get(APPD).mock(return_value=httpx.Response(200, json={"1145360": {"success": True, "data": {
        "name": "Hades", "type": "game", "is_free": False, "header_image": "h.jpg",
        "genres": [{"id": "1", "description": "Action"}, {"id": "2", "description": "RPG"}],
        "price_overview": {"initial": 110000, "final": 27500, "discount_percent": 75}}}}))
    d = await steam.get_app_details(1145360)
    assert d["name"] == "Hades" and d["genres"] == ["Action", "RPG"]
    assert d["price_inr"] == 275.0 and d["initial_price_inr"] == 1100.0 and d["discount_percent"] == 75


@respx.mock
async def test_appdetails_failure_negative_cached():
    route = respx.get(APPD).mock(return_value=httpx.Response(200, json={"9": {"success": False}}))
    assert await steam.get_app_details(9) is None
    assert await steam.get_app_details(9) is None
    assert route.call_count == 1


@respx.mock
async def test_appdetails_free_game_no_price():
    respx.get(APPD).mock(return_value=httpx.Response(200, json={"5": {"success": True, "data": {
        "name": "F", "type": "game", "is_free": True, "genres": []}}}))
    d = await steam.get_app_details(5)
    assert d["is_free"] and d["price_inr"] == 0 and d["discount_percent"] == 0


@respx.mock
async def test_reviews_parsing():
    respx.get("https://store.steampowered.com/appreviews/1145360").mock(return_value=httpx.Response(200, json={
        "success": 1, "query_summary": {"review_score_desc": "Overwhelmingly Positive",
                                        "total_positive": 94, "total_negative": 6, "total_reviews": 100}}))
    r = await steam.get_review_summary(1145360)
    assert r["percent_positive"] == 94.0 and r["review_score_desc"] == "Overwhelmingly Positive"


@respx.mock
async def test_reviews_redirect_is_steam_error():
    respx.get("https://store.steampowered.com/appreviews/1").mock(
        return_value=httpx.Response(302, headers={"Location": "/"}))
    with pytest.raises(steam.SteamError):
        await steam.get_review_summary(1)


@respx.mock
async def test_tags_parsing_and_empty_list():
    respx.get("https://steamspy.com/api.php").mock(side_effect=[
        httpx.Response(200, json={"appid": 1, "tags": {"Roguelike": 100, "Indie": 50}}),
        httpx.Response(200, json={"appid": 2, "tags": []})])
    assert await steam.get_tags(1) == {"Roguelike": 100, "Indie": 50}
    assert await steam.get_tags(2) == {}


@respx.mock
async def test_retry_on_429_then_success():
    route = respx.get(APPD).mock(side_effect=[
        httpx.Response(429), httpx.Response(503),
        httpx.Response(200, json={"7": {"success": True, "data": {"name": "R", "type": "game"}}})])
    d = await steam.get_app_details(7)
    assert d["name"] == "R" and route.call_count == 3


@respx.mock
async def test_retries_exhausted():
    respx.get(APPD).mock(return_value=httpx.Response(500))
    with pytest.raises(steam.SteamError):
        await steam.get_app_details(8)


SEARCH_HTML = (
    '<a href="x" data-ds-appid="111" data-ds-itemkey="App_111" class="r"><span class="title">Game &amp; One</span>'
    '<div class="discount_block" data-price-final="89900" data-discount="70">'
    '<div class="discount_original_price">Rs 2,999.00</div></div></a>\n'
    '<a href="x" data-ds-appid="222,333" data-ds-itemkey="Bundle_5"><span class="title">Bundle</span>'
    '<div data-price-final="100" data-discount="50"></div></a>\n'
    '<a href="x" data-ds-appid="444" data-ds-itemkey="App_444"><span class="title">NoDisc</span>'
    '<div data-price-final="100" data-discount="0"></div></a>\n'
)


def test_parse_search_html():
    assert steam.parse_search_html(SEARCH_HTML) == [
        {"appid": 111, "name": "Game & One", "discount_percent": 70, "price_inr": 899.0, "initial_price_inr": 2999.0}]


@respx.mock
async def test_specials_combines_and_paginates():
    respx.get(FEATURED).mock(return_value=httpx.Response(200, json={"specials": {"items": [
        {"id": 111, "type": 0, "name": "Dup", "discounted": True, "discount_percent": 60,
         "final_price": 100000, "original_price": 250000},
        {"id": 999, "type": 0, "name": "Feat", "discounted": True, "discount_percent": 10,
         "final_price": 9000, "original_price": 10000}]}}))
    page2 = SEARCH_HTML.replace("111", "555")
    respx.get(SEARCH).mock(side_effect=[
        httpx.Response(200, json={"success": 1, "results_html": SEARCH_HTML, "total_count": 6, "start": 0}),
        httpx.Response(200, json={"success": 1, "results_html": page2, "total_count": 6, "start": 3}),
        httpx.Response(200, json={"success": 1, "results_html": "", "total_count": 6, "start": 6})])
    s = await steam.get_specials()
    assert {x["appid"] for x in s} == {111, 999, 555}
    assert next(x for x in s if x["appid"] == 111)["name"] == "Dup"  # featured wins on dup


@respx.mock
async def test_specials_survives_featured_failure():
    respx.get(FEATURED).mock(return_value=httpx.Response(500))
    respx.get(SEARCH).mock(return_value=httpx.Response(200, json={
        "success": 1, "results_html": SEARCH_HTML, "total_count": 3}))
    assert [x["appid"] for x in await steam.get_specials()] == [111]


# ---- cache ----

def test_cache_ttl(monkeypatch):
    now = time.time()
    cache.set("k", {"a": 1}, 100)
    assert cache.get("k") == (True, {"a": 1})
    assert cache.get("missing") == (False, None)
    monkeypatch.setattr(cache.time, "time", lambda: now + 101)
    assert cache.get("k") == (False, None)


def test_cache_stores_none_value():
    cache.set("n", None, 100)
    assert cache.get("n") == (True, None)


def test_api_call_guard(monkeypatch):
    monkeypatch.setattr(config, "DAILY_API_LIMIT", 3)
    for _ in range(3):
        cache.count_api_call()
    assert cache.api_calls_today() == 3
    with pytest.raises(cache.ApiBudgetExceeded):
        cache.count_api_call()
    assert cache.api_calls_today() == 3


@respx.mock
async def test_guard_blocks_api_requests_but_not_store(monkeypatch):
    monkeypatch.setattr(config, "DAILY_API_LIMIT", 0)
    route = respx.get(OWNED).mock(return_value=httpx.Response(200, json={"response": {"games": []}}))
    with pytest.raises(cache.ApiBudgetExceeded):
        await steam.get_owned_games("76561198000000009")
    assert not route.called
    respx.get(APPD).mock(return_value=httpx.Response(200, json={"1": {"success": True, "data": {"name": "x"}}}))
    assert (await steam.get_app_details(1))["name"] == "x"
