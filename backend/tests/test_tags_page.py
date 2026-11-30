from fastapi.testclient import TestClient

from app import sales
from app.main import app

G = [
    {"appid": 1, "name": "A", "header_image": "x", "discount_pct": 50, "review_percent": 90, "review_count": 10, "tags": ["RPG", "Indie"], "order": 0},
    {"appid": 2, "name": "B", "header_image": "y", "discount_pct": 70, "review_percent": 80, "review_count": 5, "tags": ["RPG"], "order": 1},
]


def test_api_tags_shape(monkeypatch):
    async def cat():
        return G
    monkeypatch.setattr(sales, "catalog", cat)
    d = TestClient(app).get("/api/tags").json()
    assert d["signed_in"] is False
    rpg = d["tags"][0]
    assert rpg["name"] == "RPG" and rpg["count"] == 2 and rpg["avg_discount"] == 60 and rpg["avg_review"] == 85
    assert len(rpg["top"]) == 2 and rpg["yours"] is False


def test_tags_page_seo():
    c = TestClient(app)
    h = c.get("/tags").text
    assert h.count("<h1") == 1 and 'rel="canonical" href="http://localhost:8000/tags"' in h
    assert 'name="description"' in h and "{{" not in h and 'href="/tags"' in h
    assert "/tags" in c.get("/sitemap.xml").text
