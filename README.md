# Steam Game Recommender

**Live:** https://steam.yashdingar.in

Sign in with Steam and it tells you what to buy next. It weights your playtime into a taste profile, then picks the best-matching games that are on sale right now, with INR prices.

## Features
- **Picks:** 30 personalised recommendations, each with match %, discount, review score and a one-line "why"
- **Dashboard:** library value, money spent, cost per hour, most played and a taste chart
- **Sales:** every game currently on sale, with filters
- **Game pages:** live player counts, price and player history charts, patch notes
- **Patches, Calendar** (Steam sale events and your wishlist) **, Tags** and a **Calculator**

## Stack
FastAPI · httpx · SQLite cache · vanilla HTML/CSS/JS (strict CSP) · Docker + nginx on Oracle Cloud

## Run locally
```bash
python -m venv .venv && .venv/Scripts/pip install -r backend/requirements.txt
cp .env.example .env   # add STEAM_API_KEY, SESSION_SECRET
.venv/Scripts/python -m uvicorn app.main:app --app-dir backend --port 8000
```

Uses only official Steam APIs. Not affiliated with Valve. Powered by Steam.
