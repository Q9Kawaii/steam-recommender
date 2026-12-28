from fastapi.testclient import TestClient

from app import main, visitors


def test_ping_cookie_and_counts():
    visitors._stats.clear()
    c = TestClient(main.app)
    r = c.post("/api/ping")
    assert r.status_code == 204 and "sr_vid" in r.headers["set-cookie"] and "HttpOnly" in r.headers["set-cookie"]
    r2 = c.post("/api/ping")  # cookie reused: no new Set-Cookie
    assert r2.status_code == 204 and "set-cookie" not in r2.headers
    assert c.get("/api/visitors").json() == {"live": 1, "week": 1, "month": 1, "year": 1, "unique": 1}
    # Counts are hidden for now (see FOOTER in main.py). Restore this check when they come back.
    # assert "visitors.js" in c.get("/privacy").text
    assert "visitors.js" not in c.get("/privacy").text


def test_bot_not_counted():
    visitors._stats.clear()
    c = TestClient(main.app)
    r = c.post("/api/ping", headers={"user-agent": "Googlebot/2.1"})
    assert r.status_code == 204 and "set-cookie" not in r.headers
    assert c.get("/api/visitors").json()["year"] == 0
