"""Steam news / patch-note parsing. Pure functions: no I/O.

Everything returned is PLAIN TEXT (BBCode and HTML removed, entities decoded, angle brackets dropped). Clients must
still render it with textContent / escaping; raw Steam markup is never passed through.
"""
import html
import re
from urllib.parse import urlsplit

EXCERPT_CHARS = 280
TITLE_CHARS = 160
MAX_PATCHES = 10
MAX_NEWS = 5

PATCH_TITLE = re.compile(r"\b(patch|hotfix|patch notes|bug ?fix(es)?)\b", re.I)
_VERSION = re.compile(r"\bv?\d+\.\d+(\.\d+)?\b", re.I)
_UPDATEWORD = re.compile(r"\b(update|patch|notes|changelog|fixes)\b", re.I)
_NOT_PATCH = re.compile(r"\b(now available|out now|launch|released?|sale|free weekend|discount|trailer|dlc)\b", re.I)

_BB_BLOCK = re.compile(r"\[(img|video|previewyoutube|youtube|code|table|spoiler|noparse)(?:[= ][^\]]*)?\].*?\[/\1\]",
                       re.I | re.S)
_BB_NAMES = (r"b|i|u|s|strike|h[1-6]|url|list|olist|ulist|quote|hr|p|center|code|table|tr|td|th|noparse|img|"
             r"previewyoutube|youtube|video|sup|sub|color|size|font|spoiler|tooltip|dynamiclink|expand|bbcode|\*")
# Only real BBCode tag names are stripped, so "[Bug Fixes]" style headings in patch notes keep their text.
_BB_TAG = re.compile(r"\[/?(?:%s)(?:[= ][^\]]*)?\]" % _BB_NAMES, re.I)
_PLACEHOLDER = re.compile(r"\{STEAM_CLAN_(?:LOC_)?IMAGE\}\S*|\{STEAM_CLAN_[A-Z_]+\}\S*")
_HTML_BLOCK = re.compile(r"<(script|style)\b.*?</\1\s*>", re.I | re.S)
_HTML_TAG = re.compile(r"</?[A-Za-z!][^>]*>")
_URL_BARE = re.compile(r"https?://\S+")
_WS = re.compile(r"\s+")


def plain_text(raw: str | None, limit: int | None = None) -> str:
    """BBCode/HTML -> safe plain text. Image/video/code blocks are dropped, other tags are removed but their text
    is kept; entities are decoded once; any remaining < or > is removed so nothing can look like markup."""
    s = raw or ""
    s = _HTML_BLOCK.sub(" ", s)
    s = _BB_BLOCK.sub(" ", s)
    s = _PLACEHOLDER.sub(" ", s)
    s = _BB_TAG.sub(" ", s)
    s = s.replace("\\[", "[").replace("\\]", "]")   # Steam escapes literal brackets with a backslash
    s = _HTML_TAG.sub(" ", s)
    s = html.unescape(s)
    s = _HTML_TAG.sub(" ", s)          # entity-encoded tags (&lt;b&gt;) decoded above: strip again
    s = _URL_BARE.sub(" ", s)
    s = s.replace("<", "").replace(">", "")
    s = "".join(ch for ch in s if ch >= " " or ch in "\n\t")
    s = _WS.sub(" ", s).strip()
    if limit and len(s) > limit:
        cut = s[:limit].rsplit(" ", 1)[0] if " " in s[:limit] else s[:limit]
        s = cut.rstrip(" ,.;:-") + "…"
    return s


def safe_url(url: str | None) -> str:
    """Only absolute https URLs survive (blocks javascript:, data:, relative and http links)."""
    try:
        p = urlsplit((url or "").strip())
    except ValueError:
        return ""
    return url.strip() if p.scheme == "https" and p.netloc else ""


def is_patch(item: dict) -> bool:
    tags = [str(t).lower() for t in (item.get("tags") or []) if isinstance(t, str)]
    if "patchnotes" in tags:
        return True
    title = str(item.get("title") or "")
    if _NOT_PATCH.search(title):
        return False
    return bool(PATCH_TITLE.search(title) or (_VERSION.search(title) and _UPDATEWORD.search(title)))


def parse_news(payload: dict) -> dict:
    """GetNewsForApp JSON -> {"patches": [...<=10], "news": [...<=5]}, newest first. Each entry:
    {title, date (UTC YYYY-MM-DD), ts, url, excerpt}."""
    from .history import iso_date
    items = ((payload or {}).get("appnews") or {}).get("newsitems") or []
    patches, news = [], []
    for it in sorted((i for i in items if isinstance(i, dict)), key=lambda i: -(i.get("date") or 0)):
        try:
            ts = int(it.get("date") or 0)
        except (TypeError, ValueError):
            continue
        title = plain_text(it.get("title"), TITLE_CHARS)
        if not title or ts <= 0:
            continue
        entry = {"title": title, "date": iso_date(ts), "ts": ts, "url": safe_url(it.get("url")),
                 "excerpt": plain_text(it.get("contents"), EXCERPT_CHARS)}
        if is_patch(it):
            if len(patches) < MAX_PATCHES:
                patches.append(entry)
        elif len(news) < MAX_NEWS:
            news.append(entry)
    return {"patches": patches, "news": news}
