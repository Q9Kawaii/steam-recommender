"""Public sales browser: every game on sale in India, filtered/sorted in memory from a cached catalog.

The catalog is built from the (6h cached) specials pool + GetItems metadata, so a request never calls Steam
once the caches are warm. For logged-in users the owned set and per-game match % come from the per-user
cached recommender bundle.

"newest" sorting = order of appearance in Steam's specials listing (a proxy for recently started sales).
"""
import asyncio
import time

from . import cache, config, recommender, steam, warm

CATALOG_VERSION = "v1"
CATALOG_TAGS = 10     # tags kept per game for filtering / facets
CARD_TAGS = 3
FACETS_N = 30
MEMO_SECONDS = 600
MEMO_STALE_SECONDS = 30  # re-check the cache soon after serving stale data

_memo: dict = {"value": None, "expires": 0.0}


def reset_memo() -> None:
    _memo["value"], _memo["expires"] = None, 0.0


def normalize(it: dict, order: int, tag_names: dict[int, str]) -> dict:
    tags = recommender.top_tags(recommender._named_tags(it, tag_names), CATALOG_TAGS)
    return {
        "appid": it["appid"],
        "name": it["name"],
        "header_image": it["header_image"],
        "store_url": f"https://store.steampowered.com/app/{it['appid']}/",
        "price_final": it["price_final"],
        "price_original": it["price_original"],
        "discount_pct": it["discount_pct"],
        "review_percent": it.get("percent_positive"),
        "review_label": it.get("review_label", ""),
        "review_count": it.get("review_count", 0),
        "tags": tags,
        "order": order,
    }


def is_sale_game(it: dict) -> bool:
    return bool(it.get("type") == 0 and it.get("visible") and it.get("discount_pct", 0) > 0 and it.get("name"))


CATALOG_KEY = f"sales:catalog:{CATALOG_VERSION}"


async def build_catalog() -> list[dict]:
    """Rebuild the catalog from the specials pool + GetItems (cache-backed) and store it. Always rebuilds."""
    specials = await steam.get_specials()
    tag_names = await steam.get_tag_names()
    items = await steam.get_items([s["appid"] for s in specials])
    val = [normalize(items[s["appid"]], i, tag_names)
           for i, s in enumerate(specials) if s["appid"] in items and is_sale_game(items[s["appid"]])]
    if not val:
        _, old, _ = await asyncio.to_thread(cache.get_any, CATALOG_KEY)
        if old:
            raise steam.SteamError("Catalog rebuild produced nothing; keeping the previous copy")
    await asyncio.to_thread(cache.set, CATALOG_KEY, val, config.TTL_SPECIALS if val else config.TTL_NEGATIVE)
    return val


async def catalog() -> list[dict]:
    """Normalized on-sale games (games only, visible, discount > 0), in Steam's specials order.
    Stale-while-revalidate: an expired copy is returned at once and refreshed once in the background."""
    now = time.time()
    if _memo["value"] is not None and _memo["expires"] > now:
        return _memo["value"]
    found, val, fresh = await asyncio.to_thread(cache.get_any, CATALOG_KEY)
    if fresh:
        pass
    elif found and val:
        warm.schedule()
    else:
        await warm.flight("catalog", build_catalog)
        _, val, _ = await asyncio.to_thread(cache.get_any, CATALOG_KEY)
        val = val or []
    _memo["value"], _memo["expires"] = val, now + (MEMO_SECONDS if fresh else MEMO_STALE_SECONDS)
    return val


def _matches(g: dict, q_words: list[str], max_price, min_discount, min_reviews_pct) -> bool:
    if q_words:
        name = g["name"].lower()
        if not all(w in name for w in q_words):
            return False
    if max_price is not None and g["price_final"] > max_price:
        return False
    if min_discount is not None and g["discount_pct"] < min_discount:
        return False
    if min_reviews_pct is not None and (g["review_percent"] is None or g["review_percent"] < min_reviews_pct):
        return False
    return True


def _sort_key(sort: str, match: dict):
    if sort == "price":
        return lambda g: (g["price_final"], -g["discount_pct"], g["name"].lower())
    if sort == "reviews":
        return lambda g: (-(g["review_percent"] if g["review_percent"] is not None else -1),
                          -g["review_count"], g["name"].lower())
    if sort == "newest":
        return lambda g: g["order"]
    if sort == "match":
        return lambda g: (-match.get(g["appid"], -1), -g["discount_pct"], g["name"].lower())
    return lambda g: (-g["discount_pct"], -g["review_count"], g["name"].lower())


def query(games: list[dict], *, q: str | None = None, max_price: float | None = None,
          min_discount: int | None = None, min_reviews_pct: int | None = None, tag: str | None = None,
          sort: str = "discount", hide_owned: bool = False, page: int = 1, per_page: int = 48,
          owned: set[int] | None = None, match: dict[int, int] | None = None) -> dict:
    """Pure filter/sort/paginate over the normalized catalog. `owned`/`match` only for logged-in users."""
    personal = owned is not None
    match = match or {}
    words = [w for w in (q or "").lower().split() if w]
    base = [g for g in games if _matches(g, words, max_price, min_discount, min_reviews_pct)
            and not (hide_owned and personal and g["appid"] in owned)]
    # Facets reflect every filter except the tag itself, so the dropdown shows what you could switch to.
    counts: dict[str, int] = {}
    for g in base:
        for t in g["tags"]:
            counts[t] = counts.get(t, 0) + 1
    facets = [{"name": n, "count": c} for n, c in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:FACETS_N]]
    tl = tag.lower() if tag else None
    rows = [g for g in base if tl is None or tl in (t.lower() for t in g["tags"])]
    rows.sort(key=_sort_key(sort, match))
    total = len(rows)
    start = (page - 1) * per_page
    items = []
    for g in rows[start:start + per_page]:
        o = {k: g[k] for k in ("appid", "name", "header_image", "store_url", "price_final", "price_original",
                               "discount_pct", "review_percent", "review_label", "review_count")}
        o["tags"] = g["tags"][:CARD_TAGS]
        if personal:
            o["owned"] = g["appid"] in owned
            if g["appid"] in match:
                o["match_percent"] = match[g["appid"]]
        items.append(o)
    return {"total": total, "page": page, "per_page": per_page, "items": items, "facets": facets}


async def personal_context(steamid: str | None) -> tuple[set[int] | None, dict[int, int]]:
    """(owned ids, {appid: match %}) for a logged-in user from the cached bundle; (None, {}) if anonymous or the
    library is private / Steam is unreachable (the page then behaves as for a visitor)."""
    if not steamid:
        return None, {}
    try:
        b = await recommender.bundle_for_user(steamid)
    except (steam.PrivateProfile, steam.SteamError):
        return None, {}
    return set(b.get("owned_ids", [])), {int(a): m for a, m in (b.get("match_all") or {}).items()}
