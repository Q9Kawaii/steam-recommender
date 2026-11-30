"""Per-game pages: live player count, patch notes / news, our own history, and the /api/game payload.

Steam calls (all keyless, api.steampowered.com, so each counts in the daily budget):
- ISteamUserStats/GetNumberOfCurrentPlayers/v1  live count: cached 10 min; polled hourly for tracked apps
- ISteamNews/GetNewsForApp/v2                   news + patch notes: cached 3 h
"""
import asyncio
import logging
import time

from . import cache, config, history, news, recommender, sales, steam

log = logging.getLogger("game")

TTL_PLAYERS_LIVE = 600
TTL_NEWS = 3 * 3600
NEWS_KEY = "news:v3:{}"
PLAYERS_KEY = "players:now:{}"
MIN_BUDGET_FRACTION = 0.2     # below this share of the daily guard left, skip optional live lookups
MAX_APPID = 2_147_483_647
POLL_CONCURRENCY = 3


class GameNotFound(Exception):
    pass


# ---------- fetchers ----------

def parse_player_count(payload: dict) -> int | None:
    r = (payload or {}).get("response") or {}
    n = r.get("player_count")
    return int(n) if r.get("result") == 1 and isinstance(n, int) and n >= 0 else None


async def fetch_player_count(appid: int) -> int | None:
    """One GetNumberOfCurrentPlayers call (counted in the budget). None if Steam has no count for the app."""
    r = await steam._get(f"https://{steam.API_HOST}/ISteamUserStats/GetNumberOfCurrentPlayers/v1/", {"appid": appid})
    return parse_player_count(steam._json(r))


async def current_players(appid: int) -> int | None:
    """Live player count, cached 10 min. Never raises for Steam trouble: None means 'unknown right now'."""
    key = PLAYERS_KEY.format(appid)
    hit, val = cache.get(key)
    if hit:
        return val
    if cache.budget_left_fraction() < MIN_BUDGET_FRACTION:
        return None
    try:
        n = await fetch_player_count(appid)
    except (steam.SteamError, cache.ApiBudgetExceeded) as e:
        log.warning("player count for %s failed (%s)", appid, type(e).__name__)
        return None
    cache.set(key, n, TTL_PLAYERS_LIVE if n is not None else config.TTL_NEGATIVE)
    if n is not None:
        history.record_players([(appid, n)])  # only fills an empty hour; the hourly poll never double-writes
    return n


async def get_news(appid: int) -> dict:
    """{"patches": [...], "news": [...]}; cached 3 h. On Steam errors an empty result is cached briefly."""
    key = NEWS_KEY.format(appid)
    hit, val = cache.get(key)
    if hit:
        return val
    try:
        r = await steam._get(f"https://{steam.API_HOST}/ISteamNews/GetNewsForApp/v2/",
                             {"appid": appid, "count": 20, "maxlength": 0, "feeds": "steam_community_announcements"})
        out = news.parse_news(steam._json(r))
        ttl = TTL_NEWS
    except (steam.SteamError, cache.ApiBudgetExceeded) as e:
        log.warning("news for %s failed (%s)", appid, type(e).__name__)
        out, ttl = {"patches": [], "news": [], "error": True}, config.TTL_NEGATIVE
    cache.set(key, out, ttl)
    return out


# ---------- hourly player poll ----------

def tracked_players() -> list[int]:
    catalog = cache.get_any(sales.CATALOG_KEY)[1] or []
    return history.pick_tracked(catalog, history.recently_viewed(config.TRACK_PLAYERS_MAX), config.TRACK_PLAYERS_MAX)


def _tracked_blocking() -> list[int]:
    return tracked_players()


async def poll_players(now: float | None = None) -> dict:
    """Sample current players for every tracked app that has no sample for this hour yet, store them, prune old
    rows and log the API calls used. Stops cleanly if the daily budget guard is reached."""
    ts = history.hour_bucket(now)
    api0 = cache.api_calls_today()
    tracked = await asyncio.to_thread(_tracked_blocking)
    if not tracked:  # catalog row missing/empty at poll time: build or wait for it once, then retry
        try:
            await sales.catalog()
        except Exception as e:
            log.warning("player poll: catalog unavailable (%s)", type(e).__name__)
        tracked = await asyncio.to_thread(_tracked_blocking)
    sampled = await asyncio.to_thread(history.apps_sampled, ts)
    ids = [a for a in tracked if a not in sampled]
    got, failed = [], 0
    sem = asyncio.Semaphore(POLL_CONCURRENCY)  # leave most of steam._get's 8 slots free for page requests

    async def one(a: int):
        nonlocal failed
        try:
            async with sem:
                n = await fetch_player_count(a)
        except cache.ApiBudgetExceeded:
            raise
        except steam.SteamError:
            failed += 1
            return
        if n is not None:
            got.append((a, n))

    stopped = False
    try:
        await asyncio.gather(*(one(a) for a in ids))
    except cache.ApiBudgetExceeded:
        stopped = True
    await asyncio.to_thread(history.record_players, got, ts)
    pruned = await asyncio.to_thread(history.prune_players)
    used = cache.api_calls_today() - api0
    log.info("player poll: %d tracked (%d due), %d sampled, %d failed, %d Steam API calls%s, pruned %d rows (api calls today: %d/%d)",
             len(tracked), len(ids), len(got), failed, used, " (STOPPED: budget guard)" if stopped else "", pruned,
             cache.api_calls_today(), config.DAILY_API_LIMIT)
    return {"tracked": len(ids), "sampled": len(got), "failed": failed, "calls": used, "stopped": stopped}


# ---------- /api/game ----------

def valid_appid(appid: int) -> bool:
    return 0 < appid <= MAX_APPID


async def load_item(appid: int) -> dict:
    """The GetItems entry for a real, visible game; GameNotFound otherwise (negative answers are cached)."""
    if not valid_appid(appid):
        raise GameNotFound()
    it = (await steam.get_items([appid])).get(appid)
    if it and "short_description" not in it:  # cached before we kept descriptions: refetch once
        cache.set(history.ITEM_KEY.format(appid), it, -1)
        it = (await steam.get_items([appid])).get(appid)
    if not it or it.get("type") != 0:
        raise GameNotFound()
    return it


def personal(steamid: str | None, appid: int) -> dict:
    """owned / hours / match_percent from the cached per-user bundle only (never triggers a rebuild)."""
    if not steamid:
        return {}
    hit, b = cache.get(f"recs:{recommender.CACHE_VERSION}:{steamid}")
    if not hit or not b:
        return {"logged_in": True}
    out: dict = {"logged_in": True, "owned": appid in set(b.get("owned_ids", []))}
    if out["owned"]:
        for g in (b.get("library") or {}).get("games", []):
            if g["appid"] == appid:
                out["hours"] = g["hours"]
                break
    else:
        m = (b.get("match_all") or {}).get(str(appid))
        if m is None:
            m = next((r["match_percent"] for r in b.get("recs", []) if r["appid"] == appid), None)
        if m is not None:
            out["match_percent"] = m
    return out


async def game_payload(appid: int, steamid: str | None = None) -> dict:
    it = await load_item(appid)
    history.note_view(appid)
    history.record_prices([it])
    tag_names = await steam.get_tag_names()
    tags = recommender.top_tags(recommender._named_tags(it, tag_names), 10)
    n, nw = await asyncio.gather(current_players(appid), get_news(appid))
    ph = history.get_price_history(appid)
    plh = history.get_player_history(appid)
    low = min(ph, key=lambda r: (r["price_final"], r["date"]), default=None)
    now = None
    if n is not None:
        now = {"current": n, "source": "live"}
    elif plh:
        now = {"current": plh[-1]["players"], "source": "snapshot", "as_of": history.iso_date(plh[-1]["ts"])}
    out = {
        "appid": appid,
        "name": it["name"],
        "header_image": it["header_image"],
        "store_url": f"https://store.steampowered.com/app/{appid}/",
        "short_description": it.get("short_description", ""),
        "price_final": it["price_final"],
        "price_original": it["price_original"],
        "discount_pct": it["discount_pct"],
        "is_free": bool(it.get("is_free")) or (bool(it.get("has_price")) and it["price_final"] == 0),
        "has_price": bool(it.get("has_price")),
        "review_percent": it.get("percent_positive"),
        "review_label": it.get("review_label", ""),
        "review_count": it.get("review_count", 0),
        "tags": tags,
        "players": now,
        "price_history": ph,
        "lowest_price": {"price_final": low["price_final"], "date": low["date"]} if low else None,
        "player_history": plh,
        "patches": nw.get("patches", [])[:news.MAX_PATCHES],
        "news": nw.get("news", [])[:news.MAX_NEWS],
        "news_error": bool(nw.get("error")),
        "tracking_since": history.tracking_since(appid),
        "today": history.today(),
    }
    out.update(personal(steamid, appid))
    return out


# ---------- dashboard: latest patches for games you play ----------

MINE_GAMES = 5
MINE_PATCHES = 5
TTL_MINE = 1800


async def latest_patches_for(steamid: str) -> dict:
    """Newest patch notes across the user's most-played games (top 5 by hours, from the cached bundle)."""
    key = f"patches:mine:{steamid}"
    hit, val = cache.get(key)
    if hit:
        return val
    b = await recommender.bundle_for_user(steamid, full=False)  # profile stage only; normally cached already (the dashboard just loaded it)
    top = (b.get("profile") or {}).get("top_games", [])[:MINE_GAMES]
    results = await asyncio.gather(*(get_news(g["appid"]) for g in top))
    rows = []
    for g, r in zip(top, results):
        for p in r.get("patches", []):
            rows.append({**p, "appid": g["appid"], "game": g["name"]})
    rows.sort(key=lambda p: -p["ts"])
    out = {"games": len(top), "patches": rows[:MINE_PATCHES]}
    cache.set(key, out, TTL_MINE)
    return out
