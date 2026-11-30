"""/patches page + /api/patch-feed: latest patch notes across the user's played games (or popular sale games)."""
import asyncio
import logging

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from . import config, game, recommender, sales

log = logging.getLogger("patches")
router = APIRouter()
USER_GAMES = 15
POPULAR_GAMES = 12
MAX_ITEMS = 60


def _sid(request: Request) -> str | None:
    from .main import _read_session  # lazy: main includes this router
    s = _read_session(request.cookies.get(config.COOKIE_NAME))
    return s["s"] if s else None


async def _popular() -> list[dict]:
    cat = await sales.catalog()
    top = sorted(cat, key=lambda g: -(g.get("review_count") or 0))[:POPULAR_GAMES]
    return [{"appid": g["appid"], "name": g["name"]} for g in top]


@router.get("/patches", response_class=HTMLResponse)
async def patches_html():
    from .main import _page
    return _page("patches.html", "/patches")


@router.get("/api/patch-feed")
async def patch_feed(request: Request):
    sid = _sid(request)
    games, personal = [], False
    if sid:
        try:
            b = await recommender.bundle_for_user(sid, full=False)
            games = [{"appid": g["appid"], "name": g["name"]}
                     for g in (b.get("profile") or {}).get("top_games", [])[:USER_GAMES]]
            personal = bool(games)
        except Exception as e:  # private profile, Steam down: fall back to popular games
            log.warning("patch feed profile failed (%s)", type(e).__name__)
    if not games:
        games = await _popular()
    results = await asyncio.gather(*(game.get_news(g["appid"]) for g in games))
    rows = []
    for g, r in zip(games, results):
        for p in r.get("patches", []):
            rows.append({**p, "appid": g["appid"], "game": g["name"]})
    rows.sort(key=lambda p: -p["ts"])
    return {"personal": personal, "games": games, "patches": rows[:MAX_ITEMS]}
