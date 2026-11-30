"""SQLite TTL cache + daily Steam Web API call counter."""
import json
import sqlite3
import time
from datetime import datetime, timezone

from . import config


class ApiBudgetExceeded(Exception):
    pass


SCHEMA = (
    "CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, value TEXT NOT NULL, expires REAL NOT NULL)",
    "CREATE TABLE IF NOT EXISTS api_calls (day TEXT PRIMARY KEY, count INTEGER NOT NULL)",
    # History snapshots (durable, NOT the TTL cache): one price row per app per UTC day, one player sample per hour.
    "CREATE TABLE IF NOT EXISTS price_history (appid INTEGER NOT NULL, date TEXT NOT NULL, price_final REAL NOT NULL,"
    " price_original REAL NOT NULL, discount_pct INTEGER NOT NULL, PRIMARY KEY (appid, date))",
    "CREATE TABLE IF NOT EXISTS player_history (appid INTEGER NOT NULL, ts_hour INTEGER NOT NULL, players INTEGER NOT NULL,"
    " PRIMARY KEY (appid, ts_hour))",
    "CREATE INDEX IF NOT EXISTS player_history_ts ON player_history (ts_hour)",
    "CREATE TABLE IF NOT EXISTS game_views (appid INTEGER PRIMARY KEY, last_view REAL NOT NULL)",
)
_ready: set[str] = set()


def _conn() -> sqlite3.Connection:
    path = config.DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(path, timeout=10)
    if str(path) not in _ready:
        for stmt in SCHEMA:
            c.execute(stmt)
        c.commit()
        _ready.add(str(path))
    return c


def get_many(keys: list[str]) -> dict:
    """{key: value} for the unexpired entries among `keys` (one query per 500 keys)."""
    out: dict = {}
    c = _conn()
    try:
        now = time.time()
        for i in range(0, len(keys), 500):
            chunk = keys[i:i + 500]
            q = "SELECT key, value FROM cache WHERE expires > ? AND key IN (%s)" % ",".join("?" * len(chunk))
            for k, v in c.execute(q, [now, *chunk]):
                out[k] = json.loads(v)
    finally:
        c.close()
    return out


def keys_with_prefix(prefix: str) -> list[str]:
    """Keys of unexpired entries starting with `prefix` (literal match)."""
    c = _conn()
    try:
        rows = c.execute("SELECT key FROM cache WHERE expires > ? AND substr(key, 1, ?) = ?",
                         (time.time(), len(prefix), prefix)).fetchall()
    finally:
        c.close()
    return [r[0] for r in rows]


def get(key: str):
    """Return (hit, value). Expired rows are misses."""
    c = _conn()
    try:
        row = c.execute("SELECT value, expires FROM cache WHERE key=?", (key,)).fetchone()
    finally:
        c.close()
    if row and row[1] > time.time():
        return True, json.loads(row[0])
    return False, None


def get_any(key: str):
    """Return (found, value, fresh): the last stored copy even if expired (for stale-while-revalidate)."""
    c = _conn()
    try:
        row = c.execute("SELECT value, expires FROM cache WHERE key=?", (key,)).fetchone()
    finally:
        c.close()
    if not row:
        return False, None, False
    return True, json.loads(row[0]), row[1] > time.time()


def get_entry(key: str):
    """(found, value, expires) for the stored row even if expired."""
    c = _conn()
    try:
        row = c.execute("SELECT value, expires FROM cache WHERE key=?", (key,)).fetchone()
    finally:
        c.close()
    return (True, json.loads(row[0]), row[1]) if row else (False, None, 0.0)


def get_latest_entry(prefix: str, suffix: str):
    """(found, value, expires) of the row with the latest expiry whose key starts with `prefix` and ends with
    `suffix` (literal match), even if expired. Used to find the same user's bundle under an older CACHE_VERSION."""
    c = _conn()
    try:
        row = c.execute("SELECT value, expires FROM cache WHERE substr(key, 1, ?) = ? AND substr(key, -?) = ? "
                        "ORDER BY expires DESC LIMIT 1", (len(prefix), prefix, len(suffix), suffix)).fetchone()
    finally:
        c.close()
    return (True, json.loads(row[0]), row[1]) if row else (False, None, 0.0)


def seconds_left(key: str) -> float:
    """Seconds until the entry expires (<= 0 if expired or missing)."""
    c = _conn()
    try:
        row = c.execute("SELECT expires FROM cache WHERE key=?", (key,)).fetchone()
    finally:
        c.close()
    return (row[0] - time.time()) if row else 0.0


def set(key: str, value, ttl: float) -> None:
    c = _conn()
    try:
        with c:
            c.execute(
                "INSERT OR REPLACE INTO cache (key, value, expires) VALUES (?,?,?)",
                (key, json.dumps(value), time.time() + ttl),
            )
    finally:
        c.close()


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def api_calls_today() -> int:
    c = _conn()
    try:
        row = c.execute("SELECT count FROM api_calls WHERE day=?", (_today(),)).fetchone()
    finally:
        c.close()
    return row[0] if row else 0


def count_api_call() -> int:
    """Atomically reserve one Steam Web API call; raise if over the daily guard."""
    c = _conn()
    try:
        with c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT count FROM api_calls WHERE day=?", (_today(),)).fetchone()
            n = row[0] if row else 0
            if n >= config.DAILY_API_LIMIT:
                raise ApiBudgetExceeded(f"Daily Steam API budget reached ({n})")
            c.execute("INSERT OR REPLACE INTO api_calls (day, count) VALUES (?,?)", (_today(), n + 1))
            return n + 1
    finally:
        c.close()


def budget_left_fraction() -> float:
    """Share of today's Steam API guard still unused (1.0 = untouched)."""
    return max(0.0, 1 - api_calls_today() / config.DAILY_API_LIMIT)
