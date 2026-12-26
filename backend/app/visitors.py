"""Anonymous visitor counter: a random cookie id only (no IP, UA or SteamID is stored)."""
import asyncio
import re
import secrets
import sqlite3
import time
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Request, Response

from . import config

router = APIRouter()
COOKIE = "sr_vid"
BOT_RE = re.compile(r"bot|crawl|spider|slurp|headless", re.I)
VID_RE = re.compile(r"^[A-Za-z0-9_-]{16,32}$")
LIVE_WINDOW = 300        # seconds a visitor counts as "online"
STATS_TTL = 30.0
_stats: dict[str, tuple[float, dict]] = {}
_ready: set[str] = set()
_last_prune = 0.0


def _conn() -> sqlite3.Connection:
    path = config.DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(path, timeout=10)
    if str(path) not in _ready:
        c.execute("CREATE TABLE IF NOT EXISTS visitor_days(vid TEXT, day TEXT, PRIMARY KEY(vid, day))")
        c.execute("CREATE TABLE IF NOT EXISTS visitor_live(vid TEXT PRIMARY KEY, last_seen INTEGER)")
        # Every visitor ever seen, kept for the all-time unique count (visitor_days is pruned).
        c.execute("CREATE TABLE IF NOT EXISTS visitor_all(vid TEXT PRIMARY KEY)")
        c.execute("INSERT OR IGNORE INTO visitor_all(vid) SELECT DISTINCT vid FROM visitor_days")
        c.commit()
        _ready.add(str(path))
    return c


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _record(vid: str) -> None:
    global _last_prune
    now = int(time.time())
    c = _conn()
    try:
        c.execute("INSERT OR IGNORE INTO visitor_days(vid, day) VALUES(?, ?)", (vid, _today()))
        c.execute("INSERT OR IGNORE INTO visitor_all(vid) VALUES(?)", (vid,))
        c.execute("INSERT INTO visitor_live(vid, last_seen) VALUES(?, ?) "
                  "ON CONFLICT(vid) DO UPDATE SET last_seen=excluded.last_seen", (vid, now))
        if now - _last_prune > 3600:
            _last_prune = now
            old = (datetime.now(timezone.utc) - timedelta(days=400)).strftime("%Y-%m-%d")
            c.execute("DELETE FROM visitor_live WHERE last_seen < ?", (now - 86400,))
            c.execute("DELETE FROM visitor_days WHERE day < ?", (old,))
        c.commit()
    finally:
        c.close()


def _count() -> dict:
    now = int(time.time())
    today = datetime.now(timezone.utc)
    c = _conn()
    try:
        live = c.execute("SELECT COUNT(*) FROM visitor_live WHERE last_seen >= ?", (now - LIVE_WINDOW,)).fetchone()[0]
        out = {"live": live}
        for name, days in (("week", 7), ("month", 30), ("year", 365)):
            since = (today - timedelta(days=days - 1)).strftime("%Y-%m-%d")
            out[name] = c.execute("SELECT COUNT(DISTINCT vid) FROM visitor_days WHERE day >= ?", (since,)).fetchone()[0]
        out["unique"] = c.execute("SELECT COUNT(*) FROM visitor_all").fetchone()[0]
        return out
    finally:
        c.close()


@router.post("/api/ping", status_code=204)
async def ping(request: Request) -> Response:
    resp = Response(status_code=204)
    if BOT_RE.search(request.headers.get("user-agent", "")):
        return resp
    vid = request.cookies.get(COOKIE, "")
    if not VID_RE.match(vid):
        vid = secrets.token_urlsafe(16)
        resp.set_cookie(COOKIE, vid, max_age=365 * 86400, path="/", httponly=True,
                        secure=config.BASE_URL.startswith("https://"), samesite="lax")
    await asyncio.to_thread(_record, vid)
    return resp


@router.get("/api/visitors")
async def api_visitors() -> dict:
    key = str(config.DB_PATH)
    hit = _stats.get(key)
    if hit and time.monotonic() - hit[0] < STATS_TTL:
        return hit[1]
    data = await asyncio.to_thread(_count)
    _stats[key] = (time.monotonic(), data)
    return data


def register(app) -> None:
    app.include_router(router)
