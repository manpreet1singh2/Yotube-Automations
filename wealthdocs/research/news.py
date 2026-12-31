"""Free RSS news: config/feeds.yaml -> de-duplicated, newest-first, age-limited NewsItems."""
from __future__ import annotations

import calendar
import datetime as dt
import html
import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import feedparser
import yaml

from ..config import Config
from ..models import NewsItem
from .clients import fixtures_dir, get_client

log = logging.getLogger("wealthdocs.research")

_TAG = re.compile(r"<[^>]+>")
_TRACKING = ("utm_", "fbclid", "gclid", "ocid", "cmpid", "ref", "rss", "source", "guccounter")


def clean_text(value: str, limit: int = 600) -> str:
    text = html.unescape(_TAG.sub(" ", value or ""))
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit].rstrip()


def publisher_key(name: str) -> str:
    """Normalised publisher id so 'The Economic Times' and 'Economic Times Markets' count once."""
    n = re.sub(r"[^a-z0-9 ]+", " ", (name or "").lower())
    n = re.sub(r"^the ", "", n.strip())
    for suffix in (" markets", " market", " industry", " economy", " business", " businessline", " technology",
                   " startups", " companies", " top news", " profit", " news", " money"):
        if n.endswith(suffix) and len(n) > len(suffix) + 2:
            n = n[: -len(suffix)]
    return re.sub(r"\s+", " ", n).strip()


def canonical_url(url: str) -> str:
    p = urlparse(url.strip())
    q = [(k, v) for k, v in parse_qsl(p.query) if not k.lower().startswith(_TRACKING)]
    path = p.path.rstrip("/") or "/"
    return urlunparse((p.scheme.lower(), p.netloc.lower().replace("www.", "", 1), path, "", urlencode(q), ""))


def title_key(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", title.lower())


def _entry_date(entry) -> str:
    stamp = entry.get("published_parsed") or entry.get("updated_parsed")
    if not stamp:
        return ""
    return dt.datetime.fromtimestamp(calendar.timegm(stamp), dt.timezone.utc).replace(microsecond=0).isoformat()


def parse_feed(content: bytes, feed: Dict[str, Any]) -> List[NewsItem]:
    parsed = feedparser.parse(content)
    items: List[NewsItem] = []
    for entry in parsed.entries:
        title = clean_text(entry.get("title", ""), 300)
        link = (entry.get("link") or "").strip()
        if not title or not link.startswith("http"):
            continue
        publisher = feed.get("publisher") or feed.get("name", "")
        if feed.get("aggregator"):
            src = (entry.get("source") or {}).get("title", "")
            if src:
                publisher = src
            suffix = " - " + publisher
            if publisher and title.endswith(suffix):
                title = title[: -len(suffix)].rstrip()
            elif " - " in title and not src:
                title, publisher = title.rsplit(" - ", 1)
        summary = clean_text(entry.get("summary") or entry.get("description") or "")
        if summary.lower().startswith(title.lower()[:40]) or summary.lower() == publisher.lower():
            summary = ""  # Google News repeats the headline as the summary
        items.append(NewsItem(title=title, url=link, publisher=publisher.strip(),
                              published=_entry_date(entry), summary=summary))
    return items


def load_feeds(cfg: Config) -> List[Dict[str, Any]]:
    path = cfg.root / cfg.get("research.feeds_file", "config/feeds.yaml")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return list(data.get("feeds", []))


def dedupe(items: List[NewsItem]) -> List[NewsItem]:
    seen_url, seen_title, out = set(), set(), []
    for item in items:
        uk, tk = canonical_url(item.url), title_key(item.title)
        if uk in seen_url or tk in seen_title:
            continue
        seen_url.add(uk)
        seen_title.add(tk)
        out.append(item)
    return out


def _sort_key(item: NewsItem) -> str:
    return item.published or ""


def filter_and_sort(items: List[NewsItem], max_age_days: Optional[int], now: Optional[dt.datetime] = None,
                    require_date: bool = True) -> List[NewsItem]:
    now = now or dt.datetime.now(dt.timezone.utc)
    kept = []
    for item in items:
        if not item.published:
            if require_date:
                continue
        elif max_age_days is not None:
            try:
                when = dt.datetime.fromisoformat(item.published)
            except ValueError:
                continue
            if when.tzinfo is None:
                when = when.replace(tzinfo=dt.timezone.utc)
            if now - when > dt.timedelta(days=max_age_days) or when - now > dt.timedelta(days=1):
                continue
        kept.append(item)
    kept.sort(key=_sort_key, reverse=True)
    return dedupe(kept)


def fetch_news(cfg: Config, client=None, now: Optional[dt.datetime] = None) -> List[NewsItem]:
    """All fresh items from every reachable feed. A failing feed is logged and skipped."""
    if cfg.mock:
        data = json.loads((fixtures_dir(cfg) / "news.json").read_text(encoding="utf-8"))
        return dedupe(sorted([NewsItem.from_dict(d) for d in data], key=_sort_key, reverse=True))
    client = client or get_client(cfg)
    feeds = load_feeds(cfg)

    def one(feed: Dict[str, Any]) -> List[NewsItem]:
        try:
            return parse_feed(client.feed_bytes(feed["url"]), feed)
        except Exception as exc:  # noqa: BLE001 - any single feed may fail
            log.warning("feed failed: %s (%s)", feed.get("name"), exc)
            return []

    with ThreadPoolExecutor(max_workers=6) as pool:
        batches = list(pool.map(one, feeds))
    items = [i for batch in batches for i in batch]
    result = filter_and_sort(items, cfg.get("research.max_news_age_days", 10), now)
    if not result:
        log.warning("no news items fetched from %d feeds", len(feeds))
    return result


def search_news(cfg: Config, query: str, client=None, limit: int = 10,
                now: Optional[dt.datetime] = None) -> List[NewsItem]:
    """Google News RSS search for a phrase (free). Empty list in mock mode or on failure."""
    if cfg.mock:
        return []
    client = client or get_client(cfg)
    days = int(cfg.get("research.max_news_age_days", 10))
    url = "https://news.google.com/rss/search?" + urlencode(
        {"q": '"%s" when:%dd' % (query, days), "hl": "en-US", "gl": "US", "ceid": "US:en"})
    try:
        items = parse_feed(client.feed_bytes(url), {"name": "Google News", "aggregator": True})
    except Exception as exc:  # noqa: BLE001
        log.warning("news search failed for %s (%s)", query, exc)
        return []
    return filter_and_sort(items, days, now)[:limit]
