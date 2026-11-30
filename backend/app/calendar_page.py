"""Sale calendar: Valve's announced events, store coming-soon list, and the user's wishlist (sale + releases)."""
import asyncio
import json
import time
from datetime import date, datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, Request

from . import cache, config, steam

router = APIRouter()
EVENTS_FILE = Path(__file__).parent / "data" / "steam_events.json"
COMING_KEY = "cal:coming:in"
COMING_TTL = 6 * 3600
WISH_TTL = 3600
REL_TTL = 6 * 3600
WISH_MAX = 400   # wishlist entries looked up per request
REL_MAX = 100    # unreleased wishlist entries whose release date we look up


def load_events() -> dict:
    try:
        d = json.loads(EVENTS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"source": "", "fetched": "", "note": "Event dates are unavailable right now.", "events": []}
    today = date.today().isoformat()
    d["events"] = [e for e in d.get("events", []) if e.get("end", "") >= today]  # drop finished events
    return d


async def coming_soon() -> list[dict]:
    hit, val = cache.get(COMING_KEY)
    if hit:
        return val
    r = await steam._get("https://store.steampowered.com/api/featuredcategories", {"cc": "in", "l": "english"})
    items = (steam._json(r).get("coming_soon") or {}).get("items") or []
    out = [{"appid": int(i["id"]), "name": i.get("name", ""), "image": i.get("header_image", ""),
            "price": (i.get("final_price") or 0) / 100, "discount_pct": int(i.get("discount_percent") or 0)}
           for i in items if i.get("id")]
    cache.set(COMING_KEY, out, COMING_TTL)
    return out


async def get_wishlist_ids(steamid: str) -> list[int] | None:
    """Wishlist appids; None when private/empty/unavailable. Cached 1h; one budget-counted API call."""
    key = f"cal:wish:{steamid}"
    hit, val = cache.get(key)
    if hit:
        return val
    r = await steam._get(f"https://{steam.API_HOST}/IWishlistService/GetWishlist/v1/", {"steamid": steamid})
    items = (steam._json(r).get("response") or {}).get("items") or []
    ids = [int(i["appid"]) for i in items if i.get("appid")] or None
    cache.set(key, ids, WISH_TTL)
    return ids


async def release_dates(appids: list[int]) -> dict[int, int]:
    """appid -> unix release timestamp for unreleased apps (cached 6h; batched GetItems, budget-counted)."""
    out: dict[int, int] = {}
    missing = []
    for a in appids:
        hit, val = cache.get(f"cal:rel:{a}")
        if hit:
            if val:
                out[a] = val
        else:
            missing.append(a)

    async def fetch(batch):
        payload = {"ids": [{"appid": a} for a in batch], "context": {"language": "english", "country_code": "IN"},
                   "data_request": {"include_release": True}}
        r = await steam._get(f"https://{steam.API_HOST}/IStoreBrowseService/GetItems/v1/",
                             {"input_json": json.dumps(payload, separators=(",", ":"))})
        seen = set()
        for raw in (steam._json(r).get("response") or {}).get("store_items") or []:
            a = raw.get("appid") or raw.get("id")
            ts = int((raw.get("release") or {}).get("steam_release_date") or 0)
            if a and ts:
                seen.add(int(a))
                out[int(a)] = ts
                cache.set(f"cal:rel:{a}", ts, REL_TTL)
        for a in batch:
            if a not in seen:
                cache.set(f"cal:rel:{a}", 0, REL_TTL)

    await asyncio.gather(*(fetch(missing[i:i + steam.ITEMS_BATCH]) for i in range(0, len(missing), steam.ITEMS_BATCH)))
    return out


async def wishlist_payload(steamid: str) -> dict:
    ids = await get_wishlist_ids(steamid)
    if not ids:
        return {"available": False, "count": 0, "on_sale": [], "releasing": []}
    items = await steam.get_items(ids[:WISH_MAX])
    on_sale, unreleased = [], []
    for a, it in items.items():
        if it.get("type") != 0:
            continue
        if it.get("has_price") and it.get("discount_pct", 0) > 0:
            on_sale.append({"appid": a, "name": it["name"], "image": it.get("header_image", ""),
                            "price": it["price_final"], "original": it["price_original"],
                            "discount_pct": it["discount_pct"]})
        elif not it.get("has_price") and not it.get("is_free"):
            unreleased.append(a)
    on_sale.sort(key=lambda x: -x["discount_pct"])
    now = time.time()
    rels = await release_dates(unreleased[:REL_MAX]) if unreleased else {}
    releasing = [{"appid": a, "name": items[a]["name"], "image": items[a].get("header_image", ""),
                  "release": datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")}
                 for a, ts in rels.items() if ts > now]
    releasing.sort(key=lambda x: x["release"])
    return {"available": True, "count": len(ids), "on_sale": on_sale[:40], "releasing": releasing[:40]}


@router.get("/api/calendar")
async def api_calendar():
    d = load_events()
    try:
        soon = await coming_soon()
    except (steam.SteamError, cache.ApiBudgetExceeded):
        soon = []
    return {"events": d["events"], "source": d.get("source", ""), "fetched": d.get("fetched", ""),
            "note": d.get("note", ""), "coming_soon": soon}


def register(app, current_steamid):
    """Wire both routes; /api/wishlist needs login."""
    app.include_router(router)

    @app.get("/api/wishlist")
    async def api_wishlist(steamid: str = Depends(current_steamid)):
        return await wishlist_payload(steamid)
