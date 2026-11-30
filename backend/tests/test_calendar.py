import httpx
import respx
from fastapi.testclient import TestClient

from app import cache, calendar_page, main, steam
from tests.test_game import item
from tests.test_recommender import SID, _login

FEAT = "https://store.steampowered.com/api/featuredcategories"
WISH = "https://api.steampowered.com/IWishlistService/GetWishlist/v1/"


def test_calendar_public_and_page():
    c = TestClient(main.app)
    with respx.mock:
        respx.get(FEAT).mock(return_value=httpx.Response(200, json={"coming_soon": {"items": [
            {"id": 5, "name": "Soon", "header_image": "h", "final_price": 49900, "discount_percent": 0}]}}))
        r = c.get("/api/calendar")
    assert r.status_code == 200 and r.json()["coming_soon"][0]["name"] == "Soon"
    assert r.json()["source"].startswith("https://partner.steamgames.com")
    p = c.get("/calendar")
    assert p.status_code == 200 and p.text.count("<h1") == 1 and "{{" not in p.text and 'href="/calendar"' in p.text
    assert "/calendar" in c.get("/sitemap.xml").text


def test_wishlist_requires_login():
    assert TestClient(main.app).get("/api/wishlist").status_code == 401


def test_wishlist_sale_and_empty(monkeypatch):
    async def fake_items(ids):
        return {10: item(10, "Hades"), 11: item(11, "Soon", has_price=False, discount_pct=0, price_final=0, price_original=0)}

    async def fake_rel(ids):
        return {11: 4102444800}

    monkeypatch.setattr(steam, "get_items", fake_items)
    monkeypatch.setattr(calendar_page, "release_dates", fake_rel)
    c = _login(TestClient(main.app))
    with respx.mock:
        respx.get(WISH).mock(return_value=httpx.Response(200, json={"response": {"items": [{"appid": 10}, {"appid": 11}]}}))
        j = c.get("/api/wishlist").json()
    assert j["available"] and j["on_sale"][0]["name"] == "Hades" and j["releasing"][0]["release"] == "2100-01-01"
    cache.set(f"cal:wish:{SID}", None, 60)
    assert c.get("/api/wishlist").json()["available"] is False
