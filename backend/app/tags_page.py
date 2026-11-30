"""Public /api/tags: per-tag stats from the warm sales catalog (no Steam calls), plus the user's taste weight when signed in."""
from fastapi import APIRouter, Cookie
from fastapi.responses import HTMLResponse

from . import config, recommender, sales, steam

router = APIRouter()
_memo: dict = {"src": None, "val": None}


def aggregate(games: list[dict]) -> list[dict]:
    acc: dict[str, dict] = {}
    for g in games:
        for t in g.get("tags") or []:
            a = acc.setdefault(t, {"count": 0, "disc": 0, "rev": 0, "revn": 0, "games": []})
            a["count"] += 1
            a["disc"] += g.get("discount_pct") or 0
            if g.get("review_percent") is not None:
                a["rev"] += g["review_percent"]
                a["revn"] += 1
            a["games"].append(g)
    out = []
    for t, a in acc.items():
        top = sorted(a["games"], key=lambda g: (-(g.get("review_count") or 0), g["order"]))[:3]
        out.append({"name": t, "count": a["count"], "avg_discount": round(a["disc"] / a["count"]),
                    "avg_review": round(a["rev"] / a["revn"]) if a["revn"] else None,
                    "top": [{"appid": g["appid"], "name": g["name"], "image": g["header_image"]} for g in top]})
    out.sort(key=lambda x: (-x["count"], x["name"]))
    return out


def _cached(games: list[dict]) -> list[dict]:
    if _memo["src"] is not games:  # sales.catalog() memoises the list object; recompute only when it changes
        _memo["src"], _memo["val"] = games, aggregate(games)
    return _memo["val"]


@router.get("/api/tags")
async def api_tags(sr_session: str | None = Cookie(default=None, alias=config.COOKIE_NAME)):
    from . import main
    games = await sales.catalog()
    tags = [dict(t, taste=0, yours=False) for t in _cached(games)]
    sess = main._read_session(sr_session)
    signed_in = bool(sess and sess.get("s"))
    if signed_in:
        try:
            prof = await recommender.profile_for_user(sess["s"])
            w = {x["name"]: x["weight"] for x in prof.get("tags", [])}
            for t in tags:
                t["taste"] = w.get(t["name"], 0)
                t["yours"] = t["taste"] > 0
        except (steam.PrivateProfile, steam.SteamError):
            signed_in = False
    return {"signed_in": signed_in, "total": len(tags), "tags": tags}


@router.get("/tags", response_class=HTMLResponse)
async def tags_page():
    from . import main
    return main._page("tags.html", "/tags")
