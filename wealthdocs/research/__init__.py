"""Research: free RSS news, topic selection, and the evidence pack (Wikipedia, Wikidata, articles)."""
from __future__ import annotations

from .news import fetch_news
from .pack import build_pack
from .topic import select_topic

__all__ = ["fetch_news", "select_topic", "build_pack"]
