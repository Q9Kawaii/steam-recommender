"""/patches page SEO, /api/patch-feed shape, patch classification."""
import httpx
import respx
from fastapi.testclient import TestClient

from app import cache, game, news, sales
from app.main import app


def test_classification():
    p = lambda title, tags=None: news.is_patch({"title": title, "tags": tags or []})  # noqa: E731
    assert not p("Hades II v1.0 Is Now Available!")
    assert p("Hotfix 1.2 is live")
    assert p("Patch Notes 0.9.3")
    assert p("Update v1.4.2 changelog")
    assert p("Big news", ["patchnotes"])
    assert p("Launch day fixes", ["patchnotes"])
    assert not p("Summer Sale 50% off")
    assert not p("Version 2.0 trailer")


def test_page_seo():
    r = TestClient(app).get("/patches")
    assert r.status_code == 200
    t = r.text
    assert t.count("<h1") == 1 and '<link rel="canonical" href="http://localhost:8000/patches">' in t
    assert 'name="description"' in t and "<title>" in t and 'href="/patches"' in t and "style=" not in t
    assert "/patches" in TestClient(app).get("/sitemap.xml").text


def test_feed_logged_out(monkeypatch):
    cat = [{"appid": i, "name": f"G{i}", "review_count": i} for i in range(1, 30)]

    async def fake_catalog():
        return cat

    async def fake_news(appid):
        return {"patches": [{"title": "Patch", "date": "2026-01-01", "ts": 1000 + appid, "url": "https://x.y/z", "excerpt": "e"}], "news": []}
    monkeypatch.setattr(sales, "catalog", fake_catalog)
    monkeypatch.setattr(game, "get_news", fake_news)
    j = TestClient(app).get("/api/patch-feed").json()
    assert j["personal"] is False and len(j["games"]) == 12 and j["games"][0]["appid"] == 29
    assert j["patches"][0]["ts"] > j["patches"][-1]["ts"]
    assert {"appid", "game", "title", "date", "url", "excerpt"} <= set(j["patches"][0])
