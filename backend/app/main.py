import asyncio
import html as _html
import logging
import re
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import Cookie, Depends, FastAPI, HTTPException, Query, Request
import time
from collections import deque
from pathlib import Path

from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles
from itsdangerous import BadSignature, URLSafeTimedSerializer

from . import cache, calendar_page, config, game, history, openid, recommender, sales, steam, visitors, warm

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Start the cache warmer without blocking startup (health responds at once); stop it on shutdown."""
    tasks = [asyncio.create_task(warm.lag_monitor())]
    if config.WARMER_ENABLED:
        tasks.append(asyncio.create_task(warm.warmer_loop()))
        if config.TRACK_PLAYERS_MAX > 0:
            tasks.append(asyncio.create_task(warm.players_loop()))
    try:
        yield
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


app = FastAPI(title="Steam Game Recommender", lifespan=lifespan)
_signer = URLSafeTimedSerializer(config.SESSION_SECRET, salt="steam-session")

# ---------- middleware ----------

RATE_LIMIT = 20          # requests per window per IP
RATE_WINDOW = 60.0       # seconds
RATE_PREFIXES = ("/api/recommendations", "/api/patches", "/auth/")
SALES_RATE_LIMIT = 60    # /api/sales: public and memory-served, so a looser limit and its own bucket
SALES_PREFIX = "/api/sales"
GAME_RATE_LIMIT = 60     # /api/game/{appid}: own bucket, 60 per minute per IP
GAME_PREFIX = ("/api/game", "/api/calendar", "/api/wishlist")
VIS_RATE_LIMIT = 30      # /api/ping + /api/visitors: own bucket
VIS_PREFIX = ("/api/ping", "/api/visitors")
_hits: dict[str, deque] = {}

CSP = ("default-src 'self'; img-src 'self' data: https://*.steamstatic.com "
       "https://shared.akamai.steamstatic.com https://cdn.akamai.steamstatic.com https://avatars.steamstatic.com; "
       "style-src 'self'; script-src 'self'; connect-src 'self'; object-src 'none'; "
       "base-uri 'self'; form-action 'self'; frame-ancestors 'none'")


def _rate_limited(ip: str, limit: int = RATE_LIMIT) -> bool:
    now = time.monotonic()
    q = _hits.setdefault(ip, deque())
    while q and now - q[0] > RATE_WINDOW:
        q.popleft()
    if len(q) >= limit:
        return True
    q.append(now)
    if len(_hits) > 10_000:  # opportunistic cleanup of idle IPs
        for k in [k for k, v in _hits.items() if not v or now - v[-1] > RATE_WINDOW]:
            _hits.pop(k, None)
    return False


@app.middleware("http")
async def _guards(request: Request, call_next):
    path = request.url.path
    bucket = ("strict" if path.startswith(RATE_PREFIXES) else "sales" if path.startswith(SALES_PREFIX)
              else "game" if path.startswith(GAME_PREFIX) else "vis" if path.startswith(VIS_PREFIX) else None)
    if bucket:
        ip = request.client.host if request.client else "unknown"
        limit = {"strict": RATE_LIMIT, "sales": SALES_RATE_LIMIT, "game": GAME_RATE_LIMIT, "vis": VIS_RATE_LIMIT}[bucket]
        if _rate_limited(f"{bucket}:{ip}", limit):
            return JSONResponse({"error": "rate_limited", "detail": "Too many requests; slow down."},
                                status_code=429, headers={"Retry-After": str(int(RATE_WINDOW))})
    resp = await call_next(request)
    h = resp.headers
    h["X-Content-Type-Options"] = "nosniff"
    h["Referrer-Policy"] = "strict-origin-when-cross-origin"
    h["X-Frame-Options"] = "DENY"
    h["Content-Security-Policy"] = CSP
    if request.url.path.startswith("/static/"):
        h["Cache-Control"] = "public, max-age=86400"
    return resp


app.add_middleware(GZipMiddleware, minimum_size=500)


@app.exception_handler(steam.MissingApiKey)
async def _no_key(_: Request, exc: steam.MissingApiKey):
    return JSONResponse({"error": "missing_api_key", "detail": str(exc)}, status_code=503)


@app.exception_handler(cache.ApiBudgetExceeded)
async def _budget(_: Request, exc: cache.ApiBudgetExceeded):
    return JSONResponse({"error": "api_budget_exceeded", "detail": "Daily Steam API budget reached; try later."},
                        status_code=503)


@app.exception_handler(steam.SteamError)
async def _steam_err(_: Request, exc: steam.SteamError):
    return JSONResponse({"error": "steam_unavailable", "detail": str(exc)}, status_code=502)


@app.exception_handler(steam.PrivateProfile)
async def _private(_: Request, exc: steam.PrivateProfile):
    return JSONResponse({"error": "private_profile"}, status_code=403)


PERSONA_TIMEOUT = 2.0
PERSONA_MAX_AGE = 24 * 3600     # refresh the persona name/avatar stored in the session cookie after this long
HINT_COOKIE = "sr_hint"         # non-secret "signed in" flag so the page can paint the logged-in shell at once


def _read_session(raw: str | None) -> dict | None:
    """Signed cookie -> {"s": steamid, "n": name?, "a": avatar?, "t": persona_ts?}. Old cookies are a bare steamid."""
    if not raw:
        return None
    try:
        v = _signer.loads(raw, max_age=config.COOKIE_MAX_AGE)
    except BadSignature:
        return None
    if isinstance(v, str):
        return {"s": v}
    return v if isinstance(v, dict) and isinstance(v.get("s"), str) else None


def _session_value(steamid: str, persona: dict | None) -> str:
    d = {"s": steamid}
    if persona:
        d.update(n=persona.get("name") or "", a=persona.get("avatar") or "", t=int(time.time()))
    return _signer.dumps(d)


def _set_session(resp: Response, steamid: str, persona: dict | None) -> None:
    resp.set_cookie(config.COOKIE_NAME, _session_value(steamid, persona), max_age=config.COOKIE_MAX_AGE,
                    httponly=True, samesite="lax", secure=config.COOKIE_SECURE, path="/")
    resp.set_cookie(HINT_COOKIE, "1", max_age=config.COOKIE_MAX_AGE, httponly=False, samesite="lax",
                    secure=config.COOKIE_SECURE, path="/")


def optional_steamid(sr_session: str | None = Cookie(default=None, alias=config.COOKIE_NAME)) -> str | None:
    s = _read_session(sr_session)
    return s["s"] if s else None


def current_session(sr_session: str | None = Cookie(default=None, alias=config.COOKIE_NAME)) -> dict:
    s = _read_session(sr_session)
    if not s:
        raise HTTPException(401, "not_logged_in")
    return s


def current_steamid(sr_session: str | None = Cookie(default=None, alias=config.COOKIE_NAME)) -> str:
    return current_session(sr_session)["s"]


@app.get("/api/health")
async def health():
    return {"status": "ok", "steam_key_configured": bool(config.STEAM_API_KEY),
            "itad_enabled": bool(config.ITAD_API_KEY), "api_calls_today": cache.api_calls_today()}


@app.get("/auth/login")
async def login():
    return RedirectResponse(openid.login_url(), status_code=302)


@app.get("/auth/callback")
async def callback(request: Request):
    steamid = await openid.verify(dict(request.query_params))
    if not steamid:
        raise HTTPException(400, "Steam login verification failed")
    recommender.prewarm(steamid)  # start building the bundle now: it warms while the browser loads "/"
    persona = None
    try:  # persona name/avatar go in the session cookie so /api/me needs no Steam call; never block login on it
        persona = await asyncio.wait_for(steam.get_player_summary(steamid), PERSONA_TIMEOUT)
    except Exception:
        pass
    resp = RedirectResponse("/", status_code=302)
    _set_session(resp, steamid, persona)
    return resp


@app.get("/auth/logout")
async def logout():
    resp = RedirectResponse("/", status_code=302)
    resp.delete_cookie(config.COOKIE_NAME, path="/")
    resp.delete_cookie(HINT_COOKIE, path="/")
    return resp


@app.get("/api/me")
async def me(response: Response, sess: dict = Depends(current_session)):
    """Name/avatar come from the signed cookie: no Steam call unless it has none or they are > 24h old."""
    steamid = sess["s"]
    fresh = "n" in sess and time.time() - sess.get("t", 0) < PERSONA_MAX_AGE
    if fresh:
        return {"steamid": steamid, "name": sess["n"] or None, "avatar": sess.get("a") or None}
    p = None
    try:
        p = await steam.get_player_summary(steamid)
    except (steam.SteamError, steam.MissingApiKey, cache.ApiBudgetExceeded):
        if "n" in sess:  # Steam is down: keep showing the old persona
            return {"steamid": steamid, "name": sess["n"] or None, "avatar": sess.get("a") or None}
    _set_session(response, steamid, p)
    return {"steamid": steamid, "name": p["name"] if p else None, "avatar": p["avatar"] if p else None}


@app.get("/api/library")
async def library(steamid: str = Depends(current_steamid)):
    games = await steam.get_owned_games(steamid)
    return {"steamid": steamid, "count": len(games), "games": games}


@app.get("/api/recommendations")
async def recommendations(steamid: str = Depends(current_steamid),
                          max_price: float | None = Query(None, ge=0, le=10_000_000),
                          min_discount: int | None = Query(None, ge=0, le=100),
                          sort: Literal["match", "price", "discount", "reviews"] = "match"):
    recs = recommender.filter_sort(await recommender.recommend_for_user(steamid), max_price, min_discount, sort)
    return {"steamid": steamid, "count": len(recs), "recommendations": recs}


@app.get("/api/profile")
async def profile(steamid: str = Depends(current_steamid)):
    return {"steamid": steamid, **await recommender.profile_for_user(steamid)}


@app.get("/api/library-value")
async def library_value(steamid: str = Depends(current_steamid)):
    return {"steamid": steamid, **await recommender.library_for_user(steamid)}


@app.get("/api/deals")
async def deals():
    items = await recommender.deals()
    return {"count": len(items), "deals": items}


@app.get("/api/sales")
async def api_sales(steamid: str | None = Depends(optional_steamid),
                    q: str | None = Query(None, max_length=100),
                    max_price: float | None = Query(None, ge=0, le=10_000_000),
                    min_discount: int | None = Query(None, ge=0, le=100),
                    min_reviews_pct: int | None = Query(None, ge=0, le=100),
                    tag: str | None = Query(None, max_length=60),
                    sort: Literal["discount", "price", "reviews", "newest", "match"] = "discount",
                    hide_owned: bool = False,
                    page: int = Query(1, ge=1, le=10_000),
                    per_page: int = Query(48, ge=1, le=96)):
    """Public. All games on sale in India. The `match` sort, `hide_owned`, `owned` and `match_percent` need a
    login: without one, sort=match falls back to discount and hide_owned is ignored (see `sort`, `personalized`)."""
    games = await sales.catalog()
    owned, match = await sales.personal_context(steamid)
    personal = owned is not None
    eff_sort = sort if (sort != "match" or personal) else "discount"
    out = sales.query(games, q=q, max_price=max_price, min_discount=min_discount, min_reviews_pct=min_reviews_pct,
                      tag=tag, sort=eff_sort, hide_owned=hide_owned, page=page, per_page=per_page,
                      owned=owned, match=match)
    out["sort"] = eff_sort
    out["personalized"] = personal
    return out


@app.exception_handler(game.GameNotFound)
async def _no_game(_: Request, exc: game.GameNotFound):
    return JSONResponse({"error": "not_found", "detail": "Unknown game."}, status_code=404)


@app.get("/api/game/{appid}")
async def api_game(appid: int, steamid: str | None = Depends(optional_steamid)):
    """Public. One game: store info, live players, our price/player history, patch notes and news.
    404 for unknown or non-game apps. Personal fields (owned/hours/match_percent) only when logged in and
    the user's bundle is already cached."""
    return await game.game_payload(appid, steamid)


@app.get("/api/patches")
async def api_patches(steamid: str = Depends(current_steamid)):
    """Newest 5 patch notes across the user's 5 most-played games (dashboard panel)."""
    return await game.latest_patches_for(steamid)


# ---------- pages ----------

WEB = Path(__file__).parent / "web"
FOOTER = """<footer><div class="wrap">
<p><a href="https://store.steampowered.com/" rel="noopener">Powered by Steam</a> &middot; <a href="/privacy">Privacy policy</a></p>
<p>Products: <a href="https://www.yashdingar.in/notes">Notes</a> &middot; <a href="https://www.yashdingar.in/news">Update yourself</a> &middot; <a href="https://www.yashdingar.in/design">Design</a> &middot; <a href="https://games.yashdingar.in">Play games</a> &middot; <a href="https://www.yashdingar.in/testperipherals">Test peripherals</a> &middot; <a href="https://unidrive.yashdingar.in/" rel="noopener">UniDrive</a> &middot; <a href="https://speedcombine.yashdingar.in/" rel="noopener">Speed Combine</a></p>
<p>Not affiliated with or endorsed by Valve Corporation. Steam is a trademark of Valve.</p>
<p>&copy; <a href="https://www.yashdingar.in">Yash Dingar</a></p>
</div></footer>"""
# Visitor counts hidden for now. To bring them back, put these two lines back in FOOTER
# (the first before </div></footer>, the second after it).
# <p id="visitors" class="visitors" aria-live="off"><span class="vdot" aria-hidden="true"></span><span><b data-v="live">&mdash;</b> online now &middot; <b data-v="week">&mdash;</b> this week &middot; <b data-v="month">&mdash;</b> this month &middot; <b data-v="year">&mdash;</b> this year &middot; <b data-v="unique">&mdash;</b> unique</span></p>
# <script src="/static/visitors.js?v=2" defer></script>
PUBLIC_PATHS = ["/", "/sales", "/patches", "/calculator", "/calendar", "/privacy", "/tags"]

# Single place to add site-wide nav items (later: /calendar, /tags once those pages exist).
NAV_ITEMS = [("/", "Picks"), ("/sales", "Sales"), ("/patches", "Patches"),("/calculator", "Calculator"), ("/calendar", "Calendar"), ("/tags", "Tags")]
BRAND = ('<a class="brand" href="/"><svg viewBox="0 0 32 32" aria-hidden="true" focusable="false"><rect width="32" height="32" rx="8" fill="#c8f03c"/>'
         '<path d="M16 5l3 8 8 3-8 3-3 8-3-8-8-3 8-3z" fill="#0a0c0f"/></svg><span>Steam Game Recommender</span></a>'
         '<a class="by" href="https://www.yashdingar.in">by Yash Dingar</a>')
ACCOUNT = ('<div class="acct"><a class="btn sm" data-only="anon" href="/auth/login">Sign in</a>'
           '<div id="user" class="user" data-only="user"><img id="avatar" src="data:," alt="Your Steam avatar" width="36" height="36">'
           '<span id="uname"></span><a href="/auth/logout">Log out</a></div></div>')


def render_header(path: str, account: bool = True) -> str:
    cur = ' aria-current="page"'
    links = "".join(f'<li><a href="{href}"{cur if href == path else ""}>{label}</a></li>' for href, label in NAV_ITEMS)
    return (f'<header class="top"><div class="wrap"><div class="brandbox">{BRAND}</div>'
            f'<nav class="sitenav" aria-label="Main"><ul>{links}</ul></nav>{ACCOUNT if account else ""}</div></header>')

from . import tags_page  # noqa: E402
app.include_router(tags_page.router)
app.mount("/static", StaticFiles(directory=WEB), name="static")


def _page(name: str, path: str = "/", account: bool = True) -> HTMLResponse:
    html = (WEB / name).read_text(encoding="utf-8")
    html = html.replace("{{HEADER}}", render_header(path, account)).replace("{{FOOTER}}", FOOTER).replace("{{BASE_URL}}", config.BASE_URL)
    return HTMLResponse(html)


@app.get("/", response_class=HTMLResponse)
async def index():
    return _page("index.html")


from . import patches_page  # noqa: E402
app.include_router(patches_page.router)


@app.get("/sales", response_class=HTMLResponse)
async def sales_page():
    return _page("sales.html", "/sales")


calendar_page.register(app, current_steamid)
visitors.register(app)


@app.get("/calendar", response_class=HTMLResponse)
async def calendar():
    return _page("calendar.html", "/calendar")


@app.get("/calculator", response_class=HTMLResponse)
async def calculator():
    return _page("calculator.html", "/calculator")


@app.get("/privacy", response_class=HTMLResponse)
async def privacy():
    return _page("privacy.html", "/privacy", account=False)


GENERIC_GAME_DESC = "Live player count, price history in rupees, patch notes and reviews for this Steam game."


@app.get("/game/{appid}", response_class=HTMLResponse)
async def game_page(appid: str):
    """HTML shell. Title/meta/canonical/OG and the H1 come from the cached item when we have it; otherwise generic
    text that the page script replaces. Unknown games (bad id, cached negative, not a game) get noindex + 404."""
    ok = bool(re.fullmatch(r"[0-9]{1,10}", appid)) and game.valid_appid(int(appid))
    it, unknown = None, not ok
    if ok:
        hit, val = cache.get(history.ITEM_KEY.format(int(appid)))  # item cache only: no Steam call
        if hit and (not val or val.get("type") != 0):
            unknown = True
        elif hit:
            it = val
    esc = lambda x: _html.escape(str(x), quote=True)  # noqa: E731
    base = config.BASE_URL
    if it:
        name = it["name"] or "Game"
        title = f"{name} - price history, players and patch notes | Steam Game Recommender"
        desc = (it.get("short_description") or GENERIC_GAME_DESC)[:200]
        h1, image = name, it.get("header_image", "")
    else:
        title, desc, h1, image = "Game details | Steam Game Recommender", GENERIC_GAME_DESC, "Game details", ""
    robots = '<meta name="robots" content="noindex">' if unknown else ""
    repl = {"{{TITLE}}": esc(title), "{{DESC}}": esc(desc), "{{H1}}": esc(h1), "{{OG_IMAGE_TAG}}": f'<meta property="og:image" content="{esc(image)}">' if image else "",
            "{{CANON}}": esc(f"{base}/game/{appid}" if ok else f"{base}/sales"), "{{ROBOTS}}": robots,
            "{{DESC_TEXT}}": esc(it.get("short_description", "") if it else ""), "{{APPID}}": esc(appid if ok else ""),
            "{{IMG_SRC}}": esc(image) if image else "data:,",
            "{{STEAM_URL}}": f"https://store.steampowered.com/app/{int(appid)}/" if ok else "https://store.steampowered.com/"}
    page = _page("game.html", "/game")
    body = page.body.decode("utf-8")
    body = re.sub(r"\{\{[A-Z0-9_]+\}\}", lambda m: repl.get(m.group(0), m.group(0)), body)  # single pass: values are inert
    return HTMLResponse(body, status_code=404 if unknown else 200)


@app.get("/favicon.svg")
async def favicon():
    return FileResponse(WEB / "favicon.svg", media_type="image/svg+xml")


@app.get("/sitemap.xml")
async def sitemap():
    urls = "".join(f"<url><loc>{config.BASE_URL}{p}</loc></url>" for p in PUBLIC_PATHS)
    xml = f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>'
    return Response(xml, media_type="application/xml")


@app.get("/robots.txt")
async def robots():
    lines = ["User-agent: *", "Disallow: /api/", "Disallow: /auth/", "", f"Sitemap: {config.BASE_URL}/sitemap.xml", ""]
    return PlainTextResponse(chr(10).join(lines))
