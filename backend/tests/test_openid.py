import httpx
import respx
from fastapi.testclient import TestClient

from app import config, openid
from app.main import app

SID = "76561198000000001"
OWNED = "https://api.steampowered.com/IPlayerService/GetOwnedGames/v1/"
SUMMARIES = "https://api.steampowered.com/ISteamUser/GetPlayerSummaries/v2/"


def params(**over):
    p = {
        "openid.ns": openid.NS,
        "openid.mode": "id_res",
        "openid.op_endpoint": openid.STEAM_OPENID,
        "openid.claimed_id": f"https://steamcommunity.com/openid/id/{SID}",
        "openid.identity": f"https://steamcommunity.com/openid/id/{SID}",
        "openid.return_to": "http://localhost:8000/auth/callback",
        "openid.signed": "signed,op_endpoint",
        "openid.sig": "abc",
    }
    p.update(over)
    return p


def valid_steam():
    return respx.post(openid.STEAM_OPENID).mock(
        return_value=httpx.Response(200, text="ns:http://specs.openid.net/auth/2.0\nis_valid:true\n"))


def test_login_redirect():
    c = TestClient(app, follow_redirects=False)
    r = c.get("/auth/login")
    assert r.status_code == 302
    loc = r.headers["location"]
    assert loc.startswith("https://steamcommunity.com/openid/login?")
    assert "checkid_setup" in loc and "auth%2Fcallback" in loc


@respx.mock
def test_callback_valid_sets_cookie():
    route = valid_steam()
    c = TestClient(app, follow_redirects=False)
    r = c.get("/auth/callback", params=params())
    assert r.status_code == 302 and r.headers["location"] == "/"
    assert b"openid.mode=check_authentication" in route.calls[0].request.content
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie


@respx.mock
def test_callback_forged_rejected():
    respx.post(openid.STEAM_OPENID).mock(return_value=httpx.Response(200, text="is_valid:false\n"))
    c = TestClient(app, follow_redirects=False)
    r = c.get("/auth/callback", params=params())
    assert r.status_code == 400 and "set-cookie" not in r.headers


@respx.mock
def test_callback_bad_params_never_hit_steam():
    route = valid_steam()
    c = TestClient(app, follow_redirects=False)
    for bad in ["https://evil.com/openid/id/" + SID, "https://steamcommunity.com/openid/id/123", SID]:
        assert c.get("/auth/callback", params=params(**{"openid.claimed_id": bad})).status_code == 400
    assert c.get("/auth/callback", params=params(**{"openid.return_to": "http://evil.com/auth/callback"})).status_code == 400
    assert c.get("/auth/callback", params=params(**{"openid.mode": "cancel"})).status_code == 400
    assert not route.called


@respx.mock
def test_me_and_library_flow():
    valid_steam()
    respx.get(SUMMARIES).mock(return_value=httpx.Response(200, json={"response": {"players": [
        {"personaname": "Tester", "avatarfull": "http://a/x.jpg"}]}}))
    respx.get(OWNED).mock(return_value=httpx.Response(200, json={"response": {"game_count": 1, "games": [
        {"appid": 10, "name": "CS", "playtime_forever": 90}]}}))
    c = TestClient(app)
    assert c.get("/api/me").status_code == 401
    assert c.get("/api/library").status_code == 401
    c.get("/auth/callback", params=params(), follow_redirects=False)
    assert c.get("/api/me").json() == {"steamid": SID, "name": "Tester", "avatar": "http://a/x.jpg"}
    lib = c.get("/api/library").json()
    assert lib["count"] == 1 and lib["games"][0]["hours"] == 1.5
    assert c.get("/auth/logout", follow_redirects=False).status_code == 302


@respx.mock
def test_tampered_cookie_is_401():
    c = TestClient(app)
    c.cookies.set(config.COOKIE_NAME, "garbage")
    assert c.get("/api/me").status_code == 401


@respx.mock
def test_library_private_is_403():
    valid_steam()
    respx.get(OWNED).mock(return_value=httpx.Response(200, json={"response": {}}))
    c = TestClient(app)
    c.get("/auth/callback", params=params(), follow_redirects=False)
    r = c.get("/api/library")
    assert r.status_code == 403 and r.json() == {"error": "private_profile"}


@respx.mock
def test_missing_key_gives_503(monkeypatch):
    monkeypatch.setattr(config, "STEAM_API_KEY", "")
    valid_steam()
    c = TestClient(app)
    c.get("/auth/callback", params=params(), follow_redirects=False)
    r = c.get("/api/library")
    assert r.status_code == 503 and r.json()["error"] == "missing_api_key"


def test_health():
    assert TestClient(app).get("/api/health").json()["status"] == "ok"
