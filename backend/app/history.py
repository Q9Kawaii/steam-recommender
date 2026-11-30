"""Our own price / player-count history (SQLite tables, durable; separate from the TTL cache).

- price_history(appid, date, price_final, price_original, discount_pct): ONE row per app per UTC day. Repeated
  snapshots on the same day update that row (latest value wins) and write nothing if nothing changed.
  Fed only from data we already hold (the cached GetItems items), so snapshotting costs no Steam calls.
- player_history(appid, ts_hour, players): one sample per app per hour; pruned after config.PLAYER_RETENTION_DAYS.
- game_views(appid, last_view): game pages that were opened recently; these apps join the player-tracking set.
"""
import time
from datetime import datetime, timezone
from typing import Iterable

from . import cache, config

ITEM_KEY = "item:v2:{}"      # same key the GetItems cache uses (steam.get_items)
VIEW_WINDOW_DAYS = 7
CHART_DAYS = 30
MAX_POINTS = 500


def today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def hour_bucket(ts: float | None = None) -> int:
    return int((time.time() if ts is None else ts) // 3600 * 3600)


def iso_date(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")


# ---------- prices ----------

def price_row(it: dict) -> tuple | None:
    """(appid, final, original, discount) for an item that has a price (or is free); None otherwise."""
    if not it or not it.get("appid"):
        return None
    if not (it.get("has_price") or it.get("is_free")):
        return None
    final = float(it.get("price_final") or 0)
    orig = max(float(it.get("price_original") or 0), final)
    return int(it["appid"]), final, orig, int(it.get("discount_pct") or 0)


def record_prices(items: Iterable[dict], day: str | None = None) -> int:
    """Upsert today's price for each item. Returns how many rows were inserted or changed."""
    day = day or today()
    rows = [(*r[:1], day, *r[1:]) for r in (price_row(i) for i in items) if r]
    if not rows:
        return 0
    c = cache._conn()
    try:
        before = c.total_changes
        with c:
            c.executemany(
                "INSERT INTO price_history (appid, date, price_final, price_original, discount_pct) VALUES (?,?,?,?,?) "
                "ON CONFLICT(appid, date) DO UPDATE SET price_final=excluded.price_final, "
                "price_original=excluded.price_original, discount_pct=excluded.discount_pct "
                "WHERE price_final IS NOT excluded.price_final OR price_original IS NOT excluded.price_original "
                "OR discount_pct IS NOT excluded.discount_pct", rows)
        return c.total_changes - before
    finally:
        c.close()


def get_price_history(appid: int) -> list[dict]:
    c = cache._conn()
    try:
        rows = c.execute("SELECT date, price_final, price_original, discount_pct FROM price_history "
                         "WHERE appid=? ORDER BY date", (appid,)).fetchall()
    finally:
        c.close()
    return [{"date": d, "price_final": f, "price_original": o, "discount_pct": p} for d, f, o, p in rows]


def tracked_price_appids() -> set[int]:
    """Apps whose prices we snapshot: the sales pool + every app in a cached user bundle (top games, recs)."""
    from . import recommender, sales
    ids: set[int] = set()
    catalog = cache.get_any(sales.CATALOG_KEY)[1] or []
    ids.update(int(g["appid"]) for g in catalog)
    prefix = f"recs:{recommender.CACHE_VERSION}:"
    bundles = cache.get_many(cache.keys_with_prefix(prefix))
    for b in bundles.values():
        ids.update(int(r["appid"]) for r in b.get("recs", []))
        ids.update(int(g["appid"]) for g in (b.get("profile") or {}).get("top_games", []))
    return ids


def snapshot_prices() -> int:
    """Record today's price for every tracked app from the cached GetItems entries (no Steam calls).
    Includes non-sale prices. Apps whose item is not cached are skipped until it is."""
    ids = sorted(tracked_price_appids())
    items = cache.get_many([ITEM_KEY.format(a) for a in ids])
    return record_prices(v for v in items.values() if v)


# ---------- players ----------

def record_players(samples: Iterable[tuple[int, int]], ts_hour: int | None = None, replace: bool = False) -> int:
    """Store (appid, players) samples for the hour. replace=False keeps an existing sample for that hour."""
    ts = hour_bucket() if ts_hour is None else ts_hour
    rows = [(int(a), ts, int(n)) for a, n in samples if n is not None and n >= 0]
    if not rows:
        return 0
    c = cache._conn()
    try:
        before = c.total_changes
        with c:
            c.executemany(f"INSERT OR {'REPLACE' if replace else 'IGNORE'} INTO player_history "
                          "(appid, ts_hour, players) VALUES (?,?,?)", rows)
        return c.total_changes - before
    finally:
        c.close()


def apps_sampled(ts_hour: int) -> set[int]:
    c = cache._conn()
    try:
        return {r[0] for r in c.execute("SELECT appid FROM player_history WHERE ts_hour=?", (ts_hour,))}
    finally:
        c.close()


def downsample(points: list[dict], max_points: int = MAX_POINTS) -> list[dict]:
    """Reduce [{ts, players}] to <= max_points by averaging equal-sized consecutive buckets
    (a bucket takes its first timestamp, the mean players and keeps the bucket's peak in `peak`)."""
    n = len(points)
    if max_points < 1 or n <= max_points:
        return points
    out = []
    for i in range(max_points):
        chunk = points[i * n // max_points:(i + 1) * n // max_points]
        if not chunk:
            continue
        vals = [p["players"] for p in chunk]
        out.append({"ts": chunk[0]["ts"], "players": round(sum(vals) / len(vals)), "peak": max(vals)})
    return out


def get_player_history(appid: int, days: int = CHART_DAYS, max_points: int = MAX_POINTS) -> list[dict]:
    since = hour_bucket() - days * 86400
    c = cache._conn()
    try:
        rows = c.execute("SELECT ts_hour, players FROM player_history WHERE appid=? AND ts_hour>=? ORDER BY ts_hour",
                         (appid, since)).fetchall()
    finally:
        c.close()
    return downsample([{"ts": t, "players": n} for t, n in rows], max_points)


def tracking_since(appid: int) -> dict:
    c = cache._conn()
    try:
        p = c.execute("SELECT MIN(date) FROM price_history WHERE appid=?", (appid,)).fetchone()[0]
        h = c.execute("SELECT MIN(ts_hour) FROM player_history WHERE appid=?", (appid,)).fetchone()[0]
    finally:
        c.close()
    return {"price": p, "players": iso_date(h) if h is not None else None}


def prune_players(days: int | None = None) -> int:
    cutoff = hour_bucket() - (days or config.PLAYER_RETENTION_DAYS) * 86400
    c = cache._conn()
    try:
        with c:
            return c.execute("DELETE FROM player_history WHERE ts_hour < ?", (cutoff,)).rowcount
    finally:
        c.close()


# ---------- tracked set ----------

def note_view(appid: int) -> None:
    c = cache._conn()
    try:
        with c:
            c.execute("INSERT OR REPLACE INTO game_views (appid, last_view) VALUES (?,?)", (appid, time.time()))
            c.execute("DELETE FROM game_views WHERE last_view < ?", (time.time() - 30 * 86400,))
    finally:
        c.close()


def recently_viewed(limit: int, days: int = VIEW_WINDOW_DAYS) -> list[int]:
    c = cache._conn()
    try:
        rows = c.execute("SELECT appid FROM game_views WHERE last_view >= ? ORDER BY last_view DESC LIMIT ?",
                         (time.time() - days * 86400, max(0, limit))).fetchall()
    finally:
        c.close()
    return [r[0] for r in rows]


def pick_tracked(catalog: list[dict], viewed: list[int], max_total: int) -> list[int]:
    """The player-tracking set, at most max_total apps: up to a third of the budget for recently viewed game pages
    (newest first), the rest for the sales-pool apps with the most reviews (a popularity proxy)."""
    if max_total <= 0:
        return []
    out: list[int] = list(dict.fromkeys(viewed))[:max(1, max_total // 3)]
    seen = set(out)
    for g in sorted(catalog, key=lambda g: -g.get("review_count", 0)):
        if len(out) >= max_total:
            break
        if g["appid"] not in seen:
            seen.add(g["appid"])
            out.append(g["appid"])
    return out
