from fastapi.testclient import TestClient

from app import main
from app.main import app


def test_rate_limit_returns_429():
    c = TestClient(app)
    codes = [c.get("/api/recommendations").status_code for _ in range(main.RATE_LIMIT + 3)]
    assert codes[: main.RATE_LIMIT] == [401] * main.RATE_LIMIT
    r = c.get("/api/recommendations")
    assert r.status_code == 429 and r.json()["error"] == "rate_limited" and "retry-after" in r.headers
    assert c.get("/auth/login", follow_redirects=False).status_code == 429
    assert c.get("/api/health").status_code == 200  # not limited


def test_security_headers_and_static_cache():
    c = TestClient(app)
    r = c.get("/")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["referrer-policy"] == "strict-origin-when-cross-origin"
    assert "shared.akamai.steamstatic.com" in r.headers["content-security-policy"]
    s = c.get("/static/style.css")
    assert s.headers["cache-control"] == "public, max-age=86400"


def test_gzip():
    r = TestClient(app).get("/static/app.js", headers={"accept-encoding": "gzip"})
    assert r.headers.get("content-encoding") == "gzip"
