"""Dev script: run the REAL pipeline (live specials + GetItems, no Steam key) on a hand-written library.

Usage: python backend/scripts/try_recs.py [library.json]
library.json: [{"appid": 1145360, "hours": 80}, ...]  (defaults to a built-in sample)
"""
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import recommender  # noqa: E402

SAMPLE = [
    {"appid": 1145360, "name": "Hades", "hours": 80},
    {"appid": 367520, "name": "Hollow Knight", "hours": 40},
    {"appid": 413150, "name": "Stardew Valley", "hours": 100},
    {"appid": 504230, "name": "Celeste", "hours": 2},
]


async def main() -> None:
    games = json.loads(Path(sys.argv[1]).read_text()) if len(sys.argv) > 1 else SAMPLE
    recs = await recommender.recommend(games)
    for i, r in enumerate(recs, 1):
        print(f"{i:>2}. {r['name']} | match {r['match_percent']}% | Rs {r['price_final']:.0f} "
              f"(was {r['price_original']:.0f}, -{r['discount_pct']}%) | {r['review_percent']}% {r['review_label']}")
        print(f"      {r['why']}  | score {r['score']}")


if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
asyncio.run(main())
