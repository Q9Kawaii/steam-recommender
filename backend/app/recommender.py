"""Recommendation engine: taste profile from playtime-weighted, IDF-weighted tags, scored against on-sale games.

Pure scoring helpers (no I/O) are at the top; `recommend()` wires them to the Steam clients.

Pipeline:
  1. IDF over (candidate pool + owned games): idf(tag) = log(N / df). Generic tags ("Open World") get ~0.
  2. Meta/non-genre tags (STOP_TAGS) are further damped to STOP_WEIGHT (0.2).
  3. Taste profile = top 30 played games by log-hours, each contributing its top-15 tags (IDF-weighted).
  4. similarity = cosine(profile, candidate vector); candidates below the median similarity are dropped.
  5. score = 0.70 sim + 0.20 review + 0.10 discount.
  6. Match % is calibrated against the user's own library (see `match_percent`).
  7. Top 30 are re-ranked greedily so no single "Similar to X" appears more than 5 times.
"""
import asyncio
import math
import time

from . import cache, config, steam, warm

W_SIM, W_REVIEW, W_DISCOUNT = 0.70, 0.20, 0.10
MIN_REVIEWS = 50
PRIOR_PCT, PRIOR_N = 70.0, 100  # shrink review % toward 70% with 100 pseudo-reviews
TOP_N = 30
DEALS_N = 24
DEALS_MIN_REVIEWS = 500
TTL_DEALS = 6 * 3600
PROFILE_TAGS = 8
PROFILE_TOP_GAMES = 5
CARD_TAGS = 4
SHARED_TAGS = 3
WHY_TOP_TAGS = 10
PROFILE_GAMES = 30        # taste profile uses only the top-30 played games by log-hours
TAGS_PER_GAME = 15        # ...and only each game's top-15 tags
MIN_SIM_QUANTILE = 0.5    # candidates below the median similarity are excluded
MIN_POOL_FOR_CUTOFF = 10  # only apply the cutoff when the pool is big enough
MAX_PER_SIMILAR = 5       # no more than 5 cards with the same "Similar to X"
CAL_MEDIAN_PCT, CAL_MAX_PCT = 85, 99
MIN_CAL_GAMES = 8         # need this many played games with tags to calibrate on the user's own library
SIM_LO, SIM_HI = 0.10, 0.80  # fallback match scale when the library is too small to calibrate
SPY_FALLBACK_MAX = 10
TTL_RECS = 3600
BUNDLE_KEEP = 24 * 3600  # per-user bundle is kept (and served stale) this long; TTL_RECS is the freshness window
CACHE_VERSION = "v8"  # bump to invalidate cached per-user recommendations on deploy
STOP_WEIGHT = 0.2
# Meta / non-genre tags: describe presentation or features rather than what kind of game it is.
STOP_TAGS = {t.lower() for t in (
    "Singleplayer", "Multiplayer", "Great Soundtrack", "Soundtrack", "Atmospheric", "Indie", "Casual",
    "Controller", "Full controller support", "Steam Achievements", "Classic", "Masterpiece", "Beautiful",
    "Funny", "Cute", "Colorful", "Relaxing", "Replay Value", "Co-op", "Online Co-Op", "Local Co-Op",
    "Local Multiplayer", "Early Access", "Story Rich", "2D", "3D",
    "Free to Play", "Massively Multiplayer", "Remake", "Sequel", "Addictive", "Fast-Paced", "Moddable",
    "Family Friendly", "Great for Beginners",
)}


_COMPUTE = object()

# ---------- pure functions ----------

def game_weight(hours: float) -> float:
    return math.log1p(max(hours, 0.0))


def tag_weight(tag: str, idf: dict[str, float] | None) -> float:
    """IDF weight (1.0 if no IDF given) times STOP_WEIGHT for meta tags."""
    w = 1.0 if idf is None else idf.get(tag, 1.0)
    return w * (STOP_WEIGHT if tag.lower() in STOP_TAGS else 1.0)


def item_tag_vector(tags: dict[str, float], idf: dict[str, float] | None = None,
                    top: int = TAGS_PER_GAME) -> dict[str, float]:
    """Top-`top` tags, weights normalized within one game (sum to 1), then scaled by IDF / stoplist."""
    kept = sorted(((t, w) for t, w in tags.items() if w > 0), key=lambda kv: -kv[1])[:top]
    total = sum(w for _, w in kept)
    if total <= 0:
        return {}
    out = {t: w / total * tag_weight(t, idf) for t, w in kept}
    return {t: v for t, v in out.items() if v > 0}


def build_idf(docs: list[dict[str, float]], top: int = TAGS_PER_GAME) -> dict[str, float]:
    """idf(tag) = log(N / df) over docs (candidate pool + owned games); df counts a game's top-`top` tags."""
    n = len(docs)
    df: dict[str, int] = {}
    for d in docs:
        for t in {t for t, w in sorted(d.items(), key=lambda kv: -kv[1])[:top] if w > 0}:
            df[t] = df.get(t, 0) + 1
    return {t: math.log(n / c) for t, c in df.items()} if n else {}


def _normalize(vec: dict[str, float]) -> dict[str, float]:
    n = math.sqrt(sum(v * v for v in vec.values()))
    return {k: v / n for k, v in vec.items()} if n else {}


def build_taste_profile(played: list[dict], tags_by_app: dict[int, dict[str, float]],
                        idf: dict[str, float] | None = None, max_games: int = PROFILE_GAMES) -> dict[str, float]:
    """played: [{appid, hours}]. Returns an L2-normalized tag vector: sum over the top `max_games` games
    (by hours) of log1p(hours) * (IDF-weighted top-15 tag vector of that game)."""
    profile: dict[str, float] = {}
    games = sorted((g for g in played if g.get("hours", 0) > 0), key=lambda g: -g["hours"])[:max_games]
    for g in games:
        w = game_weight(g["hours"])
        for t, v in item_tag_vector(tags_by_app.get(g["appid"], {}), idf).items():
            profile[t] = profile.get(t, 0.0) + w * v
    return _normalize(profile)


def cosine(a: dict[str, float], b: dict[str, float]) -> float:
    if not a or not b:
        return 0.0
    dot = sum(v * b.get(k, 0.0) for k, v in a.items())
    na = math.sqrt(sum(v * v for v in a.values()))
    nb = math.sqrt(sum(v * v for v in b.values()))
    return dot / (na * nb) if na and nb else 0.0


def review_score(percent_positive: float | None, review_count: int) -> float:
    """0..1, shrunk toward 70% so few-review games cannot look perfect."""
    if percent_positive is None:
        return PRIOR_PCT / 100
    n = max(review_count, 0)
    return (percent_positive * n + PRIOR_PCT * PRIOR_N) / ((n + PRIOR_N) * 100)


def build_calibration(owned_sims: list[float]) -> tuple[float, float, float] | None:
    """(min, median, max) of the user's own played games' similarity to their profile; None if fewer than
    MIN_CAL_GAMES (tiny libraries are too noisy to calibrate on)."""
    s = sorted(owned_sims)
    if len(s) < MIN_CAL_GAMES:
        return None
    mid = len(s) // 2
    med = s[mid] if len(s) % 2 else (s[mid - 1] + s[mid]) / 2
    return s[0], med, s[-1]


def match_percent(sim: float, cal: tuple[float, float, float] | None = None) -> int:
    """Calibrated match %. Piecewise-linear map anchored on the user's OWN played games, each scored against a profile built
    from their other games (leave-one-out):
    min owned (leave-one-out) similarity -> 0%, median owned similarity -> 85%, max owned similarity -> 99%; clamped 0..99.
    A candidate as close to your taste as the typical game you actually play therefore shows ~85%.
    Without calibration data (tiny library) falls back to a fixed linear scale [SIM_LO, SIM_HI] -> [0, 99]."""
    if cal is None or not (cal[0] < cal[1] < cal[2]):
        return round(100 * min(0.99, max(0.0, (sim - SIM_LO) / (SIM_HI - SIM_LO))))
    lo, med, hi = cal
    if sim <= lo:
        pct = 0.0
    elif sim <= med:
        pct = CAL_MEDIAN_PCT * (sim - lo) / (med - lo)
    else:
        pct = CAL_MEDIAN_PCT + (CAL_MAX_PCT - CAL_MEDIAN_PCT) * (sim - med) / (hi - med)
    return round(min(float(CAL_MAX_PCT), max(0.0, pct)))


def final_score(sim: float, percent_positive: float | None, review_count: int, discount_pct: float) -> float:
    return (W_SIM * sim + W_REVIEW * review_score(percent_positive, review_count)
            + W_DISCOUNT * min(max(discount_pct, 0), 100) / 100)


def is_candidate(item: dict, owned: set[int]) -> bool:
    return bool(item["appid"] not in owned and item.get("type") == 0 and item.get("visible")
                and item.get("discount_pct", 0) > 0 and item.get("review_count", 0) >= MIN_REVIEWS)


def top_tags(tags: dict[str, float], n: int = WHY_TOP_TAGS) -> list[str]:
    return [t for t, _ in sorted(tags.items(), key=lambda kv: -kv[1])[:n]]


def similar_game(cand_tags: dict[str, float], played: list[dict], tags_by_app: dict[int, dict[str, float]],
                 idf: dict[str, float] | None = None) -> int | None:
    """appid of the owned game sharing the most IDF-weighted top-10 tags with the candidate (>=3 shared
    tags required), so distinctive shared tags beat generic ones; ties broken by playtime."""
    ctop = set(top_tags(cand_tags))
    best, best_key = None, (0.0, 0.0)
    for g in played:
        if g.get("hours", 0) <= 0:
            continue
        shared = ctop & set(top_tags(tags_by_app.get(g["appid"], {})))
        if len(shared) < 3:
            continue
        key = (sum(tag_weight(t, idf) for t in shared), g["hours"])
        if key > best_key:
            best, best_key = g["appid"], key
    return best


def why_line(cand_tags: dict[str, float], played: list[dict], tags_by_app: dict[int, dict[str, float]],
             names: dict[int, str], discount_pct: int, percent_positive,
             idf: dict[str, float] | None = None, similar=_COMPUTE) -> str:
    """e.g. 'Similar to Hades · 80% off · 94% positive'. `similar` may be precomputed (appid or None);
    otherwise it is computed. Falls back to the candidate's top tag names."""
    if similar is _COMPUTE:
        similar = similar_game(cand_tags, played, tags_by_app, idf)
    if similar is not None and names.get(similar):
        lead = f"Similar to {names[similar]}"
    else:
        ordered = top_tags(cand_tags, 2)
        lead = ("Matches your taste for " + ", ".join(ordered)) if ordered else "Well-reviewed pick on sale"
    parts = [lead, f"{discount_pct}% off"]
    if percent_positive is not None:
        parts.append(f"{int(percent_positive)}% positive")
    return " · ".join(parts)


def shared_tags(cand_tags: dict[str, float], profile: dict[str, float], idf: dict[str, float] | None = None,
                n: int = SHARED_TAGS) -> list[str]:
    """Up to n of the candidate's tags that are in the user's profile, highest profile weight first.
    Meta tags (STOP_TAGS) are skipped: "Because you like: Singleplayer" is noise."""
    cvec = item_tag_vector(cand_tags, idf)
    common = [t for t in cvec if profile.get(t, 0) > 0 and t.lower() not in STOP_TAGS]
    return sorted(common, key=lambda t: -profile[t])[:n]


def shared_tags(cand_tags: dict[str, float], profile: dict[str, float], idf: dict[str, float] | None = None,
                n: int = SHARED_TAGS) -> list[str]:
    """Up to n of the candidate's tags that are in the user's profile, highest profile weight first.
    Meta tags (STOP_TAGS) are skipped: "Because you like: Singleplayer" is noise."""
    cvec = item_tag_vector(cand_tags, idf)
    common = [t for t in cvec if profile.get(t, 0) > 0 and t.lower() not in STOP_TAGS]
    return sorted(common, key=lambda t: -profile[t])[:n]


def diversify(ranked: list[tuple], top_n: int, cap: int = MAX_PER_SIMILAR) -> list[tuple]:
    """Greedy re-rank: walk `ranked` (best first; the LAST element of each tuple is its similar-to appid
    or None) and take items unless that similar-to game already appears `cap` times. The cap is strict:
    a thin pool yields fewer than top_n cards rather than repeating the same "Similar to X"."""
    out, counts = [], {}
    for r in ranked:
        key = r[-1]
        if key is not None and counts.get(key, 0) >= cap:
            continue
        if key is not None:
            counts[key] = counts.get(key, 0) + 1
        out.append(r)
        if len(out) == top_n:
            break
    return out


def library_calibration(profile_games: list[dict], tags_by_app: dict[int, dict[str, float]],
                        idf: dict[str, float] | None) -> tuple[float, float, float] | None:
    """Calibration anchors: how similar each played game is to the profile built from the user's OTHER
    games (leave-one-out), so owned games are not inflated by being part of their own profile."""
    owned_sims = []
    for g in profile_games:
        if g.get("hours", 0) < 1 or not tags_by_app.get(g["appid"]):
            continue
        rest = build_taste_profile([x for x in profile_games if x["appid"] != g["appid"]], tags_by_app, idf)
        owned_sims.append(cosine(rest, item_tag_vector(tags_by_app[g["appid"]], idf)))
    return build_calibration(owned_sims)


def match_map(profile: dict[str, float], items: list[dict], tags_by_app: dict[int, dict[str, float]],
              cal: tuple[float, float, float] | None, idf: dict[str, float] | None) -> dict[int, int]:
    """{appid: match %} for every item that has tags (used by the public /sales page for logged-in users)."""
    out = {}
    for it in items:
        tags = tags_by_app.get(it["appid"])
        if tags:
            out[it["appid"]] = match_percent(cosine(profile, item_tag_vector(tags, idf)), cal)
    return out


def rank_candidates(profile: dict[str, float], candidates: list[dict],
                    tags_by_app: dict[int, dict[str, float]], played: list[dict],
                    names: dict[int, str], top_n: int = TOP_N,
                    idf: dict[str, float] | None = None, cal=_COMPUTE) -> list[dict]:
    if cal is _COMPUTE:
        cal = library_calibration(played, tags_by_app, idf)

    sims = [(it, cosine(profile, item_tag_vector(tags_by_app.get(it["appid"], {}), idf))) for it in candidates]
    if len(sims) >= MIN_POOL_FOR_CUTOFF:  # drop the bottom half so a huge discount can't lift a poor match
        cutoff = sorted(s for _, s in sims)[int(len(sims) * MIN_SIM_QUANTILE)]
        sims = [(it, s) for it, s in sims if s >= cutoff]
    scored = []
    for it, sim in sims:
        s = final_score(sim, it.get("percent_positive"), it["review_count"], it["discount_pct"])
        ct = tags_by_app.get(it["appid"], {})
        scored.append((s, sim, it, ct, similar_game(ct, played, tags_by_app, idf)))
    scored.sort(key=lambda x: -x[0])
    out = []
    for s, sim, it, ct, similar in diversify(scored, top_n):
        out.append({
            "appid": it["appid"],
            "name": it["name"],
            "header_image": it["header_image"],
            "store_url": f"https://store.steampowered.com/app/{it['appid']}/",
            "match_percent": match_percent(sim, cal),
            "score": round(s, 4),
            "price_final": it["price_final"],
            "price_original": it["price_original"],
            "discount_pct": it["discount_pct"],
            "review_percent": it.get("percent_positive"),
            "review_label": it.get("review_label", ""),
            "tags": top_tags(ct, CARD_TAGS),
            "shared_tags": shared_tags(ct, profile, idf),
            "tags": top_tags(ct, CARD_TAGS),
            "shared_tags": shared_tags(ct, profile, idf),
            "why": why_line(ct, played, tags_by_app, names, it["discount_pct"], it.get("percent_positive"),
                            idf, similar),
        })
    return out


# ---------- I/O pipeline ----------

def _named_tags(item: dict, tag_names: dict[int, str]) -> dict[str, float]:
    return {tag_names.get(int(tid), f"tag{tid}"): float(w) for tid, w in item.get("tags", {}).items()}


async def _context(games: list[dict]) -> dict:
    """Load (cached) Steam data and build everything the recommender and the profile endpoint share:
    owned/played, item metadata, tag maps, candidates, IDF and the taste profile. Network is awaited here;
    the CPU part (tag maps, IDF, profile) runs in a worker thread so the event loop stays free."""
    owned = {g["appid"] for g in games}
    played = [g for g in games if g.get("hours", 0) > 0]
    specials = await steam.get_specials()
    cand_ids = [s["appid"] for s in specials if s["appid"] not in owned]
    tag_names = await steam.get_tag_names()
    items = await steam.get_items([g["appid"] for g in played] + cand_ids + [g["appid"] for g in games])

    # SteamSpy fallback for the most-played owned games that came back without tags.
    missing = sorted((g for g in played if not _named_tags(items.get(g["appid"]) or {}, tag_names)),
                     key=lambda g: -g["hours"])
    spy_tags: dict[int, dict[str, float]] = {}
    for g in missing[:SPY_FALLBACK_MAX]:
        try:
            spy = await steam.get_tags(g["appid"])
        except Exception:
            continue
        spy_tags[g["appid"]] = {k: float(v) for k, v in spy.items()}
    return await asyncio.to_thread(_derive_context, games, items, tag_names, set(cand_ids), spy_tags)


def _derive_context(games: list[dict], items: dict, tag_names: dict, cand_set: set[int],
                    spy_tags: dict[int, dict[str, float]]) -> dict:
    """Pure CPU part of _context."""
    owned = {g["appid"] for g in games}
    played = [g for g in games if g.get("hours", 0) > 0]
    tags_by_app = {a: _named_tags(it, tag_names) for a, it in items.items()}
    names = {a: it["name"] for a, it in items.items()}
    for g in games:
        if g.get("name"):
            names[g["appid"]] = g["name"]
    tags_by_app.update(spy_tags)
    candidates = [it for a, it in items.items() if a in cand_set and is_candidate(it, owned)]
    pool = {it["appid"] for it in candidates} | {g["appid"] for g in played}
    idf = build_idf([tags_by_app[a] for a in pool if tags_by_app.get(a)])
    profile = build_taste_profile(played, tags_by_app, idf)
    return {"played": played, "items": items, "tags_by_app": tags_by_app, "names": names,
            "candidates": candidates, "idf": idf, "profile": profile}


async def recommend(games: list[dict], top_n: int = TOP_N) -> list[dict]:
    """games: [{appid, hours, name?}] = the user's owned library. Uses live (cached) Steam data."""
    c = await _context(games)
    return rank_candidates(c["profile"], c["candidates"], c["tags_by_app"], c["played"], c["names"], top_n, c["idf"])


def summarize_profile(games: list[dict], profile: dict[str, float], items: dict[int, dict],
                      names: dict[int, str]) -> dict:
    """Pure: taste summary from the library + the same taste profile the recommender uses."""
    owned = len(games)
    played = [g for g in games if g.get("hours", 0) > 0]
    top_games = []
    for g in sorted(played, key=lambda g: -g["hours"])[:PROFILE_TOP_GAMES]:
        it = items.get(g["appid"]) or {}
        top_games.append({
            "appid": g["appid"],
            "name": names.get(g["appid"]) or g.get("name") or it.get("name", ""),
            "hours": g["hours"],
            "header_image": it.get("header_image")
            or f"https://cdn.akamai.steamstatic.com/steam/apps/{g['appid']}/header.jpg",
            "store_url": f"https://store.steampowered.com/app/{g['appid']}/",
        })
    ranked = sorted(((t, w) for t, w in profile.items() if t.lower() not in STOP_TAGS),
                    key=lambda kv: -kv[1])[:PROFILE_TAGS]
    top = ranked[0][1] if ranked else 0
    tags = [{"name": t, "weight": round(100 * w / top)} for t, w in ranked] if top > 0 else []
    return {
        "games_owned": owned,
        "games_played": len(played),
        "total_hours": round(sum(g.get("hours", 0) for g in games), 1),
        "backlog_percent": round(100 * (owned - len(played)) / owned) if owned else 0,
        "top_games": top_games,
        "top_tags": tags,
    }


def compute_value(games: list[dict], items: dict[int, dict]) -> dict:
    """Pure: account value from current INR store prices (Steam has no purchase history).
    value_now = sum of today's prices, value_full = sum of regular prices. Free and delisted/unpriced games
    are counted separately and excluded from the sums."""
    now = full = priced = free = unpriced = 0
    for g in games:
        it = items.get(g["appid"])
        if not it:
            unpriced += 1
        elif it.get("is_free") or (it.get("has_price") and it.get("price_final", 0) == 0):
            free += 1
        elif it.get("has_price"):
            final = it["price_final"]
            now += final
            full += max(it.get("price_original") or final, final)
            priced += 1
        else:
            unpriced += 1
    hours = sum(g.get("hours", 0) for g in games)
    return {"value_now": round(now), "value_full": round(full), "priced_games": priced,
            "free_games": free, "unpriced_games": unpriced,
            "cost_per_hour": round(full / hours) if hours > 0 else None}


LIB_TAGS = 3          # tags per game used in the calculator list / spend split
SPEND_TOP_TAGS = 8


def _game_price(it: dict | None) -> tuple[str, float, float]:
    """(kind, now, full) with kind in priced|free|unpriced; same classification as compute_value."""
    if not it:
        return "unpriced", 0, 0
    if it.get("is_free") or (it.get("has_price") and it.get("price_final", 0) == 0):
        return "free", 0, 0
    if it.get("has_price"):
        final = it["price_final"]
        return "priced", final, max(it.get("price_original") or final, final)
    return "unpriced", 0, 0


def library_value(games: list[dict], items: dict[int, dict], tags_by_app: dict[int, dict[str, float]],
                  names: dict[int, str]) -> dict:
    """Pure: per-game value rows + totals + spend by tag for the calculator page.
    Spend by tag: a priced game's FULL price is split evenly across its top 3 non-meta tags
    (games with no usable tags go to "Untagged"); the 8 biggest tags are returned."""
    rows, spend = [], {}
    for g in games:
        a = g["appid"]
        it = items.get(a)
        kind, now, full = _game_price(it)
        hours = round(g.get("hours", 0), 1)
        tags = top_tags({t: w for t, w in (tags_by_app.get(a) or {}).items() if t.lower() not in STOP_TAGS}, LIB_TAGS)
        priced = kind == "priced"
        if priced and full > 0:
            for t in (tags or ["Untagged"]):
                spend[t] = spend.get(t, 0) + full / len(tags or [1])
        rows.append({
            "appid": a,
            "name": names.get(a) or g.get("name") or (it or {}).get("name", "") or f"App {a}",
            "header_image": (it or {}).get("header_image")
            or f"https://cdn.akamai.steamstatic.com/steam/apps/{a}/header.jpg",
            "store_url": f"https://store.steampowered.com/app/{a}/",
            "hours": hours,
            "price_now": round(now) if priced else None,
            "price_full": round(full) if priced else None,
            "discount_pct": (it or {}).get("discount_pct", 0) if priced else 0,
            "is_free": kind == "free",
            "unpriced": kind == "unpriced",
            "cost_per_hour": round(full / hours, 1) if priced and hours > 0 else None,
            "tags": tags,
        })
    v = compute_value(games, items)
    n = len(rows)
    priced_rows = [r for r in rows if r["price_full"] is not None]
    never = [r for r in rows if r["hours"] <= 0]
    total_hours = round(sum(r["hours"] for r in rows), 1)
    totals = {
        **v,
        "games": n,
        "total_hours": total_hours,
        "never_played": len(never),
        "never_played_pct": round(100 * len(never) / n) if n else 0,
        "avg_price": round(v["value_full"] / v["priced_games"]) if v["priced_games"] else None,
        "backlog_value": sum(r["price_full"] for r in never if r["price_full"] is not None),
        "backlog_games": sum(1 for r in never if r["price_full"] is not None),
    }
    tot = sum(spend.values())
    by_tag = [{"name": t, "value": round(x), "pct": round(100 * x / tot) if tot else 0}
              for t, x in sorted(spend.items(), key=lambda kv: -kv[1])[:SPEND_TOP_TAGS]]
    return {"games": rows, "totals": totals, "by_tag": by_tag}


def _profile_part(games: list[dict], c: dict) -> dict:
    """Fast CPU stage: dashboard stats + library table. Everything the profile/library endpoints need."""
    profile = summarize_profile(games, c["profile"], c["items"], c["names"])
    profile["value"] = compute_value(games, c["items"])
    return {"profile": profile, "library": library_value(games, c["items"], c["tags_by_app"], c["names"]),
            "owned_ids": sorted({g["appid"] for g in games})}


def _recs_part(games: list[dict], c: dict) -> dict:
    """Slow CPU stage: calibration, ranking ~1,650 candidates, match % for every on-sale game."""
    cal = library_calibration(c["played"], c["tags_by_app"], c["idf"])
    recs = rank_candidates(c["profile"], c["candidates"], c["tags_by_app"], c["played"], c["names"], TOP_N, c["idf"], cal)
    owned_ids = {g["appid"] for g in games}
    on_sale = [it for a, it in c["items"].items() if a not in owned_ids and it.get("type") == 0 and it.get("visible")]
    return {"recs": recs,
            "match_all": {str(a): m for a, m in match_map(c["profile"], on_sale, c["tags_by_app"], cal, c["idf"]).items()}}


# Per-user bundle, built in two stages and cached 24h under one key: stage 1 {profile, library, owned_ids,
# partial: True} as soon as the dashboard numbers exist, stage 2 adds {recs, match_all}. Fresh for TTL_RECS;
# older copies (and ones from an older CACHE_VERSION) are served at once while one background rebuild runs.
_builds: dict[str, dict] = {}
_build_failed: dict[str, float] = {}


def _bundle_key(steamid: str) -> str:
    return f"recs:{CACHE_VERSION}:{steamid}"


def _complete(b: dict) -> bool:
    return "recs" in b and "match_all" in b and not b.get("partial")


def _lookup(steamid: str, full: bool) -> tuple[dict | None, bool, float]:
    """(bundle, from_older_version, built_at) of the newest usable stored bundle younger than BUNDLE_KEEP."""
    need = ("profile", "library", "owned_ids") + (("recs", "match_all") if full else ())
    found, b, exp = cache.get_entry(_bundle_key(steamid))
    compat = False
    if not (found and isinstance(b, dict)):
        found, b, exp = cache.get_latest_entry("recs:", f":{steamid}")
        compat = True
    if not (found and isinstance(b, dict)) or not all(k in b for k in need):
        return None, False, 0.0
    built = b.get("built_at") or (exp - TTL_RECS)  # bundles from before built_at lived 1h
    if time.time() - built > BUNDLE_KEEP:
        return None, False, 0.0
    return b, compat, built


async def _build(steamid: str, entry: dict, have_complete: bool) -> dict:
    fut = entry["profile"]
    try:
        games = await steam.get_owned_games(steamid)  # raises PrivateProfile / MissingApiKey
        c = await _context(games)
        part = await asyncio.to_thread(_profile_part, games, c)
        part["built_at"] = time.time()
        if not have_complete:  # an existing complete bundle keeps being served until the new one is whole
            await asyncio.to_thread(cache.set, _bundle_key(steamid), {**part, "partial": True}, BUNDLE_KEEP)
        if not fut.done():
            fut.set_result(part)
        full = {**part, **await asyncio.to_thread(_recs_part, games, c)}
        await asyncio.to_thread(cache.set, _bundle_key(steamid), full, BUNDLE_KEEP)
        return full
    except BaseException as e:
        if not fut.done():
            fut.cancel() if isinstance(e, asyncio.CancelledError) else fut.set_exception(e)
        raise


def _retrieved(f: asyncio.Future) -> None:
    if not f.cancelled():
        f.exception()  # mark retrieved: waiters get it, nobody-waiting must not log noise


def ensure_build(steamid: str, have_complete: bool = False) -> dict:
    """Start (or join) the single background build for this user."""
    loop = asyncio.get_running_loop()
    e = _builds.get(steamid)
    if e is not None and e["loop"] is loop and not e["task"].done():
        return e
    fut = loop.create_future()
    fut.add_done_callback(_retrieved)
    e = {"loop": loop, "profile": fut}
    e["task"] = loop.create_task(_build(steamid, e, have_complete))
    _builds[steamid] = e

    def done(t: asyncio.Task) -> None:
        if _builds.get(steamid) is e:
            _builds.pop(steamid, None)
        if not t.cancelled() and t.exception() is not None:
            _build_failed[steamid] = time.monotonic()
    e["task"].add_done_callback(done)
    return e


def prewarm(steamid: str) -> None:
    """Fire-and-forget at login: start building the user's bundle unless a fresh complete one exists."""
    try:
        b, compat, built = _lookup(steamid, True)
        if b is None or compat or time.time() - built > TTL_RECS:
            ensure_build(steamid, have_complete=b is not None)
    except Exception:
        pass


async def _bundle_for_user(steamid: str, full: bool = True) -> dict:
    b, compat, built = _lookup(steamid, full)
    if b is not None:
        stale = compat or time.time() - built > TTL_RECS
        if stale and time.monotonic() - _build_failed.get(steamid, -1e9) > warm.FAIL_COOLDOWN:
            ensure_build(steamid, have_complete=_complete(b))  # one background refresh; serve what we have now
        return b
    e = ensure_build(steamid, have_complete=False)
    return await asyncio.shield(e["task"] if full else e["profile"])


async def recommend_for_user(steamid: str) -> list[dict]:
    return (await _bundle_for_user(steamid))["recs"]


async def profile_for_user(steamid: str) -> dict:
    return (await _bundle_for_user(steamid, full=False))["profile"]


async def library_for_user(steamid: str) -> dict:
    return (await _bundle_for_user(steamid, full=False))["library"]


def filter_sort(recs: list[dict], max_price: float | None = None, min_discount: int | None = None,
                sort: str = "match") -> list[dict]:
    """Apply request filters/sort to the cached ranked list (no recompute). 'match' keeps the ranked order."""
    out = [r for r in recs
           if (max_price is None or r["price_final"] <= max_price)
           and (min_discount is None or r["discount_pct"] >= min_discount)]
    if sort == "price":
        out.sort(key=lambda r: r["price_final"])
    elif sort == "discount":
        out.sort(key=lambda r: -r["discount_pct"])
    elif sort == "reviews":
        out.sort(key=lambda r: -(r["review_percent"] if r["review_percent"] is not None else -1))
    return out


# ---------- public deals ----------

def deal_score(item: dict) -> float:
    """Quality score for the public deals list: confidence-shrunk review score x discount fraction."""
    return review_score(item.get("percent_positive"), item.get("review_count", 0)) * min(item["discount_pct"], 100) / 100


def is_deal(item: dict) -> bool:
    return bool(item.get("type") == 0 and item.get("visible") and item.get("discount_pct", 0) > 0
                and item.get("review_count", 0) >= DEALS_MIN_REVIEWS)


DEALS_KEY = f"deals:{CACHE_VERSION}"


async def deals() -> list[dict]:
    """Top on-sale games for India (no login). Stale-while-revalidate over the 6h cache."""
    found, val, fresh = await asyncio.to_thread(cache.get_any, DEALS_KEY)
    if fresh:
        return val
    if found and val:
        warm.schedule()
        return val
    await warm.flight("deals", build_deals)
    return (await asyncio.to_thread(cache.get_any, DEALS_KEY))[1] or []


async def build_deals() -> list[dict]:
    """Rebuild the public deals list from the specials + GetItems caches. Always rebuilds."""
    key = DEALS_KEY
    specials = await steam.get_specials()
    tag_names = await steam.get_tag_names()
    items = await steam.get_items([s["appid"] for s in specials])
    ranked = sorted((it for it in items.values() if is_deal(it)), key=lambda it: -deal_score(it))[:DEALS_N]
    out = [{
        "appid": it["appid"],
        "name": it["name"],
        "header_image": it["header_image"],
        "store_url": f"https://store.steampowered.com/app/{it['appid']}/",
        "price_final": it["price_final"],
        "price_original": it["price_original"],
        "discount_pct": it["discount_pct"],
        "review_percent": it.get("percent_positive"),
        "review_label": it.get("review_label", ""),
        "tags": top_tags(_named_tags(it, tag_names), 3),
    } for it in ranked]
    if not out and (await asyncio.to_thread(cache.get_any, key))[1]:
        raise steam.SteamError("Deals rebuild produced nothing; keeping the previous copy")
    await asyncio.to_thread(cache.set, key, out, TTL_DEALS if out else config.TTL_NEGATIVE)
    return out


async def bundle_for_user(steamid: str, full: bool = True) -> dict:
    """Public name for the per-user cached bundle (recs, profile, library, owned_ids, match_all).
    full=False returns as soon as the profile stage is ready (no recs/match_all then)."""
    return await _bundle_for_user(steamid, full)
