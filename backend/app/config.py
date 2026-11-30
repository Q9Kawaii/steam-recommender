"""Settings loaded from the project-root .env. Never log values."""
import os
import secrets
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")

STEAM_API_KEY = os.getenv("STEAM_API_KEY", "").strip()
ITAD_API_KEY = os.getenv("ITAD_API_KEY", "").strip()
# Ephemeral fallback keeps the app startable; sessions then reset on restart.
SESSION_SECRET = os.getenv("SESSION_SECRET", "").strip() or secrets.token_urlsafe(32)
BASE_URL = (os.getenv("BASE_URL", "").strip() or "http://localhost:8000").rstrip("/")

DB_PATH = Path(os.getenv("CACHE_DB", "").strip() or ROOT / "backend" / "data" / "cache.db")
# Background cache warmer (started in the app lifespan). Tests set WARMER=0 to stay offline.
WARMER_ENABLED = os.getenv("WARMER", "1").strip().lower() not in ("0", "false", "no", "")

COOKIE_NAME = "sr_session"
COOKIE_MAX_AGE = 30 * 24 * 3600
COOKIE_SECURE = BASE_URL.startswith("https://")

def _int_env(name: str, default: int, lo: int, hi: int) -> int:
    try:
        return min(hi, max(lo, int(os.getenv(name, "").strip() or default)))
    except ValueError:
        return default


# Max on-sale apps pulled from the store specials listing (~100 per search page + 1 GetItems call per 50).
SALES_POOL_MAX = _int_env("SALES_POOL_MAX", 2000, 100, 10_000)

DAILY_API_LIMIT = 90_000  # Steam allows ~100k/day for the whole app

# TTLs (seconds)
TTL_OWNED = 3600
TTL_SPECIALS = 6 * 3600
TTL_APPDETAILS = 24 * 3600
TTL_REVIEWS = 3 * 24 * 3600
TTL_TAGS = 14 * 24 * 3600
TTL_NEGATIVE = 600
TTL_PROFILE = 3600

# Player-count tracking (hourly ISteamUserStats/GetNumberOfCurrentPlayers calls, each counted in the daily guard).
# TRACK_PLAYERS_MAX caps the whole tracked set (recently viewed game pages first, then top-reviewed sale games).
TRACK_PLAYERS_MAX = _int_env("TRACK_PLAYERS_MAX", 150, 0, 2000)
PLAYER_RETENTION_DAYS = 90
