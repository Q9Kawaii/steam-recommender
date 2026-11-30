"""Steam OpenID 2.0 login helpers."""
import re
from urllib.parse import urlencode, urlparse

import httpx

from . import config

STEAM_OPENID = "https://steamcommunity.com/openid/login"
CLAIMED_RE = re.compile(r"^https://steamcommunity\.com/openid/id/(\d{17})$")
NS = "http://specs.openid.net/auth/2.0"


def return_to() -> str:
    return f"{config.BASE_URL}/auth/callback"


def login_url() -> str:
    params = {
        "openid.ns": NS,
        "openid.mode": "checkid_setup",
        "openid.return_to": return_to(),
        "openid.realm": config.BASE_URL,
        "openid.identity": f"{NS}/identifier_select",
        "openid.claimed_id": f"{NS}/identifier_select",
    }
    return f"{STEAM_OPENID}?{urlencode(params)}"


async def verify(params: dict[str, str]) -> str | None:
    """Verify callback params with Steam. Returns SteamID64 or None."""
    if params.get("openid.mode") != "id_res":
        return None
    m = CLAIMED_RE.match(params.get("openid.claimed_id", ""))
    if not m:
        return None
    # return_to must point at our callback (same origin + path)
    got, want = urlparse(params.get("openid.return_to", "")), urlparse(return_to())
    if (got.scheme, got.netloc, got.path) != (want.scheme, want.netloc, want.path):
        return None
    if params.get("openid.op_endpoint") != STEAM_OPENID:
        return None
    body = {k: v for k, v in params.items() if k.startswith("openid.")}
    body["openid.mode"] = "check_authentication"
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.post(STEAM_OPENID, data=body)
    except httpx.HTTPError:
        return None
    if r.status_code != 200:
        return None
    valid = any(line.strip() == "is_valid:true" for line in r.text.splitlines())
    return m.group(1) if valid else None
