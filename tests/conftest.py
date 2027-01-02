from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _no_news_delay(monkeypatch):
    """Research spaces out Google News requests in production; tests must not sleep."""
    try:
        from wealthdocs.research import news
        monkeypatch.setattr(news, "AGGREGATOR_DELAY", 0)
    except ImportError:
        pass
