"""Optional IsThereAnyDeal historical-low lookup. No-op without ITAD_API_KEY."""
import httpx

from . import cache, config

BASE = "https://api.isthereanydeal.com"


def enabled() -> bool:
    return bool(config.ITAD_API_KEY)


async def historical_low(appid: int, country: str = "IN") -> dict | None:
    """Return {'low': float, 'currency': str} or None. Never raises."""
    if not enabled():
        return None
    key = f"itad:low:{appid}"
    hit, val = cache.get(key)
    if hit:
        return val
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.post(f"{BASE}/lookup/id/shop/61/v1", params={"key": config.ITAD_API_KEY},
                             json=[f"app/{appid}"])
            gid = (r.json() or {}).get(f"app/{appid}")
            if not gid:
                cache.set(key, None, config.TTL_NEGATIVE)
                return None
            r = await c.post(f"{BASE}/games/storelow/v2",
                             params={"key": config.ITAD_API_KEY, "country": country, "shops": "61"},
                             json=[gid])
            data = r.json()
            low = None
            if data and data[0].get("lows"):
                p = data[0]["lows"][0]["price"]
                low = {"low": p["amount"], "currency": p["currency"]}
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError):
        return None
    cache.set(key, low, config.TTL_APPDETAILS if low else config.TTL_NEGATIVE)
    return low
