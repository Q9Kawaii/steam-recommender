"""Async clients for the Steam Web API, Steam store, and SteamSpy (all cached)."""
import asyncio
import html
import re
import time

import httpx

from . import cache, config

API_HOST = "api.steampowered.com"
TIMEOUT = httpx.Timeout(15.0, connect=8.0)
MAX_ATTEMPTS = 4
BACKOFF_BASE = 0.5  # seconds; tests set to 0
SPY_INTERVAL = 1.0  # SteamSpy: ~1 req/sec
MAX_CONCURRENCY = 8


class SteamError(Exception):
    pass


class PrivateProfile(Exception):
    pass


class MissingApiKey(Exception):
    pass


_sems: dict[int, asyncio.Semaphore] = {}
_spy_state: dict[int, tuple[asyncio.Lock, list[float]]] = {}


def _loop_id() -> int:
    return id(asyncio.get_running_loop())


def _sem() -> asyncio.Semaphore:
    return _sems.setdefault(_loop_id(), asyncio.Semaphore(MAX_CONCURRENCY))


async def _spy_wait() -> None:
    lock, last = _spy_state.setdefault(_loop_id(), (asyncio.Lock(), [0.0]))
    async with lock:
        delay = last[0] + SPY_INTERVAL - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)
        last[0] = time.monotonic()


def require_key() -> str:
    if not config.STEAM_API_KEY:
        raise MissingApiKey("STEAM_API_KEY is not configured on the server")
    return config.STEAM_API_KEY


def _json(r: httpx.Response):
    try:
        return r.json()
    except ValueError:
        raise SteamError(f"Non-JSON response from {r.url.host}")


REQUESTS_MADE = [0]  # all outbound HTTP attempts (store + API + SteamSpy); the warmer logs the delta per refresh


_ssl: list = []


def _ssl_ctx():
    """One shared SSL context: building it per client loads the CA bundle (tens of ms of blocking work each time)."""
    if not _ssl:
        _ssl.append(httpx.create_ssl_context())
    return _ssl[0]


async def _get(url: str, params: dict | None = None, *, spy: bool = False) -> httpx.Response:
    """GET with semaphore, retries (429/5xx/network), and API-budget accounting."""
    is_api = httpx.URL(url).host == API_HOST
    last_exc: Exception | None = None
    async with _sem():
        async with httpx.AsyncClient(timeout=TIMEOUT, verify=_ssl_ctx(),
                                     headers={"User-Agent": "steam-recommender/0.1"}) as client:
            for attempt in range(MAX_ATTEMPTS):
                if is_api:
                    await asyncio.to_thread(cache.count_api_call)  # raises ApiBudgetExceeded
                if spy:
                    await _spy_wait()
                REQUESTS_MADE[0] += 1
                try:
                    r = await client.get(url, params=params)
                except httpx.HTTPError as e:
                    last_exc = e
                else:
                    if r.status_code == 429 or r.status_code >= 500:
                        last_exc = SteamError(f"HTTP {r.status_code} from {httpx.URL(url).host}")
                        ra = r.headers.get("Retry-After")
                        if ra and ra.isdigit() and attempt < MAX_ATTEMPTS - 1:
                            await asyncio.sleep(min(int(ra), 10) if BACKOFF_BASE else 0)
                            continue
                    elif r.status_code >= 300:  # redirects are not followed; treat as failure
                        raise SteamError(f"HTTP {r.status_code} from {httpx.URL(url).host}")
                    else:
                        return r
                if attempt < MAX_ATTEMPTS - 1:
                    await asyncio.sleep(BACKOFF_BASE * (2 ** attempt))
    raise SteamError(f"Request to {httpx.URL(url).host} failed: {type(last_exc).__name__}")


# ---------- Steam Web API ----------

async def get_owned_games(steamid: str) -> list[dict]:
    key = f"owned:{steamid}"
    hit, val = cache.get(key)
    if hit:
        if val is None:
            raise PrivateProfile()
        return val
    r = await _get(
        f"https://{API_HOST}/IPlayerService/GetOwnedGames/v1/",
        {"key": require_key(), "steamid": steamid, "include_appinfo": 1,
         "include_played_free_games": 1, "format": "json"},
    )
    data = _json(r).get("response", {})
    if "games" not in data:
        cache.set(key, None, config.TTL_NEGATIVE)
        raise PrivateProfile()
    games = [
        {
            "appid": g["appid"],
            "name": g.get("name", ""),
            "playtime_minutes": g.get("playtime_forever", 0),
            "hours": round(g.get("playtime_forever", 0) / 60, 1),
            "img_icon_url": g.get("img_icon_url", ""),
        }
        for g in data["games"]
    ]
    cache.set(key, games, config.TTL_OWNED)
    return games


async def get_player_summary(steamid: str) -> dict | None:
    key = f"profile:{steamid}"
    hit, val = cache.get(key)
    if hit:
        return val
    r = await _get(
        f"https://{API_HOST}/ISteamUser/GetPlayerSummaries/v2/",
        {"key": require_key(), "steamids": steamid},
    )
    players = _json(r).get("response", {}).get("players", [])
    out = None
    if players:
        p = players[0]
        out = {"steamid": steamid, "name": p.get("personaname", ""),
               "avatar": p.get("avatarfull") or p.get("avatarmedium") or p.get("avatar", "")}
    cache.set(key, out, config.TTL_PROFILE if out else config.TTL_NEGATIVE)
    return out


# ---------- Store ----------

async def get_app_details(appid: int) -> dict | None:
    key = f"app:{appid}"
    hit, val = cache.get(key)
    if hit:
        return val
    r = await _get("https://store.steampowered.com/api/appdetails",
                   {"appids": appid, "cc": "in", "l": "english"})
    entry = (_json(r) or {}).get(str(appid)) or {}
    if not entry.get("success"):
        cache.set(key, None, config.TTL_NEGATIVE)
        return None
    d = entry.get("data") or {}
    po = d.get("price_overview") or {}
    out = {
        "appid": appid,
        "name": d.get("name", ""),
        "type": d.get("type", ""),
        "genres": [g.get("description", "") for g in d.get("genres", [])],
        "header_image": d.get("header_image", ""),
        "is_free": bool(d.get("is_free")),
        "price_inr": po.get("final", 0) / 100 if po else 0,
        "initial_price_inr": po.get("initial", 0) / 100 if po else 0,
        "discount_percent": po.get("discount_percent", 0) if po else 0,
    }
    cache.set(key, out, config.TTL_APPDETAILS)
    return out


async def get_review_summary(appid: int) -> dict | None:
    key = f"rev:{appid}"
    hit, val = cache.get(key)
    if hit:
        return val
    r = await _get(f"https://store.steampowered.com/appreviews/{appid}",
                   {"json": 1, "language": "all", "purchase_type": "all", "num_per_page": 0})
    j = _json(r)
    qs = j.get("query_summary") if j.get("success") == 1 else None
    if not qs:
        cache.set(key, None, config.TTL_NEGATIVE)
        return None
    total = qs.get("total_reviews", 0)
    pos = qs.get("total_positive", 0)
    out = {
        "appid": appid,
        "total_positive": pos,
        "total_reviews": total,
        "percent_positive": round(100 * pos / total, 1) if total else None,
        "review_score_desc": qs.get("review_score_desc", ""),
    }
    cache.set(key, out, config.TTL_REVIEWS)
    return out


_ROW_SPLIT = re.compile(r'(?=<a [^>]*data-ds-appid=)')
_APPID = re.compile(r'data-ds-appid="([\d,]+)"')
_ITEMKEY = re.compile(r'data-ds-itemkey="([^"]*)"')
_TITLE = re.compile(r'<span class="title">(.*?)</span>', re.S)
_DISCOUNT = re.compile(r'data-discount="(\d+)"')
_FINAL = re.compile(r'data-price-final="(\d+)"')
_ORIG = re.compile(r'class="discount_original_price">([^<]*)<')


def _rupees(text: str) -> float:
    digits = re.sub(r"[^\d.]", "", text.replace(",", ""))
    try:
        return float(digits)
    except ValueError:
        return 0.0


def parse_search_html(markup: str) -> list[dict]:
    """Parse store search `results_html` rows. Skips bundles/subs; robust to missing fields."""
    out = []
    for row in _ROW_SPLIT.split(markup):
        m = _APPID.search(row)
        if not m:
            continue
        ik = _ITEMKEY.search(row)
        if ik and not ik.group(1).startswith("App_"):
            continue
        if "," in m.group(1):
            continue
        d, f, o, t = _DISCOUNT.search(row), _FINAL.search(row), _ORIG.search(row), _TITLE.search(row)
        pct = int(d.group(1)) if d else 0
        if pct <= 0:
            continue
        out.append({
            "appid": int(m.group(1)),
            "name": html.unescape(t.group(1).strip()) if t else "",
            "discount_percent": pct,
            "price_inr": int(f.group(1)) / 100 if f else 0.0,
            "initial_price_inr": _rupees(o.group(1)) if o else 0.0,
        })
    return out


async def _specials_featured() -> list[dict]:
    r = await _get("https://store.steampowered.com/api/featuredcategories", {"cc": "in", "l": "english"})
    items = ((_json(r) or {}).get("specials") or {}).get("items", [])
    out = []
    for it in items:
        if it.get("discounted") and it.get("id") and it.get("type", 0) == 0:
            out.append({
                "appid": int(it["id"]),
                "name": it.get("name", ""),
                "discount_percent": it.get("discount_percent", 0),
                "price_inr": it.get("final_price", 0) / 100,
                "initial_price_inr": it.get("original_price", 0) / 100,
            })
    return out


SPECIALS_KEY = "specials:in"


async def get_specials() -> list[dict]:
    """Specials pool, stale-while-revalidate: fresh copy -> return; stale copy -> return it and schedule ONE
    background refresh; nothing cached (first ever boot) -> build now (single-flight)."""
    from . import warm
    found, val, fresh = await asyncio.to_thread(cache.get_any, SPECIALS_KEY)
    if fresh:
        return val
    if found and val:
        warm.schedule()
        return val
    await warm.flight("specials", build_specials)
    hit, val = await asyncio.to_thread(cache.get, SPECIALS_KEY)
    return val if hit else []


async def build_specials() -> list[dict]:
    """Discounted apps for India (cc=in), in Steam's specials order, up to config.SALES_POOL_MAX.
    Pages through the store search (100 per page) until exhausted or the cap is hit. Cached 6h.
    Always hits Steam; a worse (cut-short) result never replaces a good older copy."""
    key = SPECIALS_KEY
    cap = config.SALES_POOL_MAX
    found: dict[int, dict] = {}  # insertion order = order of appearance in Steam's specials

    async def page(start: int) -> dict:
        r = await _get("https://store.steampowered.com/search/results/",
                       {"specials": 1, "cc": "in", "l": "english", "infinite": 1, "count": 100, "start": start})
        return _json(r)

    start, stride, total, failed = 0, 0, 0, False
    # First page alone (learns page size + total), then waves of concurrent pages (bounded by _get's semaphore).
    while len(found) < cap and not failed:
        if stride == 0:
            starts = [0]
        else:
            want = -(-(cap - len(found)) // stride)  # pages still needed, rounded up
            starts = [st for st in range(start, total, stride)][:max(1, want)]
            if not starts:
                break
        res = await asyncio.gather(*(page(st) for st in starts), return_exceptions=True)
        for j in res:  # merged in page order; stop at the first failed page so the pool stays contiguous
            if isinstance(j, Exception):
                if not isinstance(j, SteamError):
                    raise j
                failed = True
                break
            rows = j.get("results_html", "")
            n_rows = len(_APPID.findall(rows))
            for s in parse_search_html(rows):
                found.setdefault(s["appid"], s)
            if stride == 0:
                stride, total = n_rows, j.get("total_count", 0)
                if stride == 0:
                    failed = True
                    break
            start += stride
        if stride and start >= total:
            break
    try:
        for s in await _specials_featured():
            if s["appid"] in found:
                found[s["appid"]] = s  # featured data wins on duplicates; position is kept
            elif len(found) < cap:
                found[s["appid"]] = s
    except SteamError:
        if not found:
            raise
    result = list(found.values())[:cap]
    if failed or not result:
        _, old, _ = await asyncio.to_thread(cache.get_any, key)
        if old and len(old) >= len(result):
            raise SteamError("Specials refresh incomplete; keeping the previous pool")
    # A pool cut short by a failed page is cached only briefly so the next request retries.
    await asyncio.to_thread(cache.set, key, result, config.TTL_SPECIALS if result and not failed else config.TTL_NEGATIVE)
    return result


# ---------- SteamSpy ----------

async def get_tags(appid: int) -> dict[str, int]:
    key = f"tags:{appid}"
    hit, val = cache.get(key)
    if hit:
        return val
    r = await _get("https://steamspy.com/api.php", {"request": "appdetails", "appid": appid}, spy=True)
    tags = _json(r).get("tags") or {}
    if not isinstance(tags, dict):  # SteamSpy returns [] when empty
        tags = {}
    cache.set(key, tags, config.TTL_TAGS if tags else config.TTL_NEGATIVE)
    return tags


# ---------- IStoreBrowseService (keyless batch metadata) ----------

ITEMS_BATCH = 50
ASSET_BASE = "https://shared.akamai.steamstatic.com/store_item_assets/"


async def get_tag_names() -> dict[int, str]:
    """tagid -> English name. Cached 7 days."""
    key = "tagnames:en"
    hit, val = await asyncio.to_thread(cache.get, key)
    if hit:
        return {int(k): v for k, v in val.items()}
    r = await _get(f"https://{API_HOST}/IStoreService/GetTagList/v1/", {"language": "english"})
    tags = (_json(r).get("response") or {}).get("tags") or []
    out = {t["tagid"]: t["name"] for t in tags if "tagid" in t and "name" in t}
    if not out:
        raise SteamError("Empty tag list from Steam")
    await asyncio.to_thread(cache.set, key, {str(k): v for k, v in out.items()}, 7 * 24 * 3600)
    return out


def _cents(v) -> float:
    try:
        return int(v) / 100
    except (TypeError, ValueError):
        return 0.0


def parse_store_item(raw: dict) -> dict | None:
    """Reduce a GetItems store_item to the fields we use. None if unusable."""
    appid = raw.get("appid") or raw.get("id")
    if not appid or raw.get("success", 1) != 1:
        return None
    rev = ((raw.get("reviews") or {}).get("summary_filtered")) or {}
    bpo = raw.get("best_purchase_option") or {}
    assets = raw.get("assets") or {}
    fmt, header = assets.get("asset_url_format"), assets.get("header")
    if fmt and header:
        image = ASSET_BASE + fmt.replace("${FILENAME}", header)
    else:
        image = f"https://cdn.akamai.steamstatic.com/steam/apps/{appid}/header.jpg"
    return {
        "appid": int(appid),
        "name": raw.get("name", ""),
        "type": raw.get("type", -1),  # 0 = game, 4 = DLC, ...
        "visible": bool(raw.get("visible")),
        "tags": {int(t["tagid"]): int(t.get("weight", 0)) for t in raw.get("tags") or [] if "tagid" in t},
        "review_count": int(rev.get("review_count") or 0),
        "percent_positive": rev.get("percent_positive"),
        "review_label": rev.get("review_score_label", ""),
        "is_free": bool(raw.get("is_free")),
        "short_description": ((raw.get("basic_info") or {}).get("short_description") or "")[:600],
        "has_price": bpo.get("final_price_in_cents") is not None,
        "price_final": _cents(bpo.get("final_price_in_cents")),
        "price_original": _cents(bpo.get("original_price_in_cents")),
        "discount_pct": int(bpo.get("discount_pct") or 0),
        "header_image": image,
    }


async def get_items(appids: list[int]) -> dict[int, dict]:
    """Batch metadata via IStoreBrowseService/GetItems (cached 24h per appid).
    Returns {appid: parsed item}; unknown/failed apps are omitted."""
    import json as _json_mod
    out: dict[int, dict] = {}
    missing: list[int] = []
    ids = list(dict.fromkeys(appids))
    # One batched SQLite read (not one connection per appid), off the event loop: ~2,000 ids per cold user bundle.
    cached = await asyncio.to_thread(cache.get_many, [f"item:v2:{a}" for a in ids])
    for a in ids:
        k = f"item:v2:{a}"
        if k in cached:
            if cached[k]:
                out[a] = cached[k]
        else:
            missing.append(a)
    async def fetch(batch: list[int]) -> None:
        payload = {
            "ids": [{"appid": a} for a in batch],
            "context": {"language": "english", "country_code": "IN"},
            "data_request": {"include_tag_count": 20, "include_reviews": True, "include_basic_info": True,
                             "include_assets": True, "include_all_purchase_options": True},
        }
        r = await _get(f"https://{API_HOST}/IStoreBrowseService/GetItems/v1/",
                       {"input_json": _json_mod.dumps(payload, separators=(",", ":"))})
        raws = (_json(r).get("response") or {}).get("store_items") or []
        seen = set()
        for raw in raws:  # cache per batch as it lands, so a later failure does not waste finished batches
            it = parse_store_item(raw)
            if it:
                seen.add(it["appid"])
                out[it["appid"]] = it
                cache.set(f"item:v2:{it['appid']}", it, config.TTL_APPDETAILS)
        for a in batch:
            if a not in seen:
                cache.set(f"item:v2:{a}", None, config.TTL_NEGATIVE)

    # _get's semaphore bounds real concurrency; each batch counts as one API call in the daily budget.
    await asyncio.gather(*(fetch(missing[i:i + ITEMS_BATCH]) for i in range(0, len(missing), ITEMS_BATCH)))
    return out
