import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

os.environ["WARMER"] = "0"  # no background warmer under pytest

from app import config, main, recommender, sales, steam, warm  # noqa: E402


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "cache.db")
    monkeypatch.setattr(config, "STEAM_API_KEY", "TESTKEY")
    monkeypatch.setattr(config, "BASE_URL", "http://localhost:8000")
    monkeypatch.setattr(steam, "BACKOFF_BASE", 0)
    monkeypatch.setattr(steam, "SPY_INTERVAL", 0)
    main._hits.clear()
    sales.reset_memo()
    warm.reset()
    recommender._builds.clear()
    recommender._build_failed.clear()
    monkeypatch.setattr(config, "WARMER_ENABLED", False)
    monkeypatch.setattr(config, "SALES_POOL_MAX", 2000)
    yield
