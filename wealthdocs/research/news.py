"""Free RSS news: config/feeds.yaml -> de-duplicated, newest-first, age-limited NewsItems."""
from __future__ import annotations

import base64
import calendar
import datetime as dt
import html
import json
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import feedparser
import yaml

from ..config import Config
from ..models import NewsItem
from .clients import fixtures_dir, get_client, safe_name

log = logging.getLogger("wealthdocs.research")

_TAG = re.compile(r"<[^>]+>")
_TRACKING = ("utm_", "fbclid", "gclid", "ocid", "cmpid", "ref", "rss", "source", "guccounter")


def clean_text(value: str, limit: int = 600) -> str:
    text = html.unescape(_TAG.sub(" ", value or ""))
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    i = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "))
    if i > limit * 0.5:
        return cut[: i + 1]
    return cut.rsplit(" ", 1)[0].rstrip(" ,;:-") + " ..."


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


def resolve_google_link(url: str) -> str:
    """Older Google News article links embed the publisher URL in base64; decode it offline when possible.
    Newer links need a Google page to resolve, which we do not scrape: the link is returned unchanged."""
    m = re.match(r"https?://news\.google\.com/(?:rss/)?articles/([A-Za-z0-9_-]+)", url)
    if not m:
        return url
    token = m.group(1)
    try:
        raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
    except (ValueError, TypeError):
        return url
    found = re.search(rb"https?://[\x21-\x7e]+", raw)
    if not found:
        return url
    real = found.group(0).decode("ascii", "ignore")
    real = re.sub(r"[^A-Za-z0-9%/_.~:?#\[\]@!$&'()*+,;=-]+.*$", "", real)
    return real if urlparse(real).netloc and "google." not in urlparse(real).netloc else url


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
        if feed.get("aggregator"):
            link = resolve_google_link(link)
        items.append(NewsItem(title=title, url=link, publisher=publisher.strip(),
                              published=_entry_date(entry), summary=summary))
    return items


def load_feeds(cfg: Config) -> List[Dict[str, Any]]:
    path = cfg.root / cfg.get("research.feeds_file", "config/feeds.yaml")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return list(data.get("feeds", []))


_WORDS = re.compile(r"[a-z0-9]+")
_FILLER = {"the", "a", "an", "of", "to", "in", "on", "for", "and", "as", "at", "by", "is", "its", "with", "says", "say"}


def title_tokens(title: str) -> frozenset:
    return frozenset(w for w in _WORDS.findall(title.lower()) if w not in _FILLER)


def near_duplicate(a: frozenset, b: frozenset, threshold: float = 0.75) -> bool:
    """Syndicated copies of one story: nearly the same headline words."""
    if len(a) < 4 or len(b) < 4:
        return a == b
    return len(a & b) / float(len(a | b)) >= threshold


def dedupe(items: List[NewsItem]) -> List[NewsItem]:
    """Drop repeated URLs, repeated titles and near-identical headlines (wire copies on several sites)."""
    seen_url, seen_title, kept_tokens, out = set(), set(), [], []
    for item in items:
        uk, tk, toks = canonical_url(item.url), title_key(item.title), title_tokens(item.title)
        if uk in seen_url or tk in seen_title or any(near_duplicate(toks, k) for k in kept_tokens):
            continue
        seen_url.add(uk)
        seen_title.add(tk)
        kept_tokens.append(toks)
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


AGGREGATOR_DELAY = 1.0  # seconds between Google News requests (they answer 429 to bursts)
last_fetch: Dict[str, Any] = {"feeds": 0, "failed": 0, "items": 0}


def fetch_news(cfg: Config, client=None, now: Optional[dt.datetime] = None) -> List[NewsItem]:
    """All fresh items from every reachable feed. Never raises: a failing feed is logged and skipped,
    and when nothing at all is reachable the result is []. `last_fetch` records how many feeds failed."""
    try:
        return _fetch_news(cfg, client, now)
    except Exception as exc:  # noqa: BLE001 - research must degrade, never kill the run
        log.error("fetch_news failed unexpectedly: %s", exc)
        last_fetch.update(feeds=0, failed=0, items=0)
        return []


def _fetch_news(cfg: Config, client, now) -> List[NewsItem]:
    if cfg.mock:
        data = json.loads((fixtures_dir(cfg) / "news.json").read_text(encoding="utf-8"))
        return dedupe(sorted([NewsItem.from_dict(d) for d in data], key=_sort_key, reverse=True))
    client = client or get_client(cfg)
    feeds = load_feeds(cfg)
    failed: List[str] = []

    def one(feed: Dict[str, Any]) -> List[NewsItem]:
        try:
            return parse_feed(client.feed_bytes(feed["url"]), feed)
        except Exception as exc:  # noqa: BLE001 - any single feed may fail
            log.warning("feed failed: %s (%s)", feed.get("name"), exc)
            failed.append(feed.get("name", feed.get("url", "?")))
            return []

    plain = [f for f in feeds if not f.get("aggregator")]
    aggregators = [f for f in feeds if f.get("aggregator")]
    with ThreadPoolExecutor(max_workers=6) as pool:
        batches = list(pool.map(one, plain))
    for n, feed in enumerate(aggregators):  # one at a time, spaced out
        if n and AGGREGATOR_DELAY:
            time.sleep(AGGREGATOR_DELAY)
        batches.append(one(feed))
    items = [i for batch in batches for i in batch]
    result = filter_and_sort(items, cfg.get("research.max_news_age_days", 10), now)
    last_fetch.update(feeds=len(feeds), failed=len(failed), items=len(result))
    if not result:
        log.warning("no news items fetched from %d feeds (%d failed)", len(feeds), len(failed))
    return result


def search_news(cfg: Config, query: str, client=None, limit: int = 10,
                now: Optional[dt.datetime] = None, days: Optional[int] = None, on_error=None) -> List[NewsItem]:
    """Google News RSS search for the exact phrase (free). In mock mode: items from a fixture file, if any.
    Returns [] on failure (and calls `on_error(exc)`); spaced out by AGGREGATOR_DELAY to respect rate limits."""
    if cfg.mock:
        path = fixtures_dir(cfg) / ("news_%s.json" % safe_name(query))
        if not path.exists():
            return []
        return [NewsItem.from_dict(d) for d in json.loads(path.read_text(encoding="utf-8"))][:limit]
    client = client or get_client(cfg)
    days = int(days or cfg.get("research.max_news_age_days", 10))
    url = "https://news.google.com/rss/search?" + urlencode(
        {"q": '"%s" when:%dd' % (query, days), "hl": "en-US", "gl": "US", "ceid": "US:en"})
    try:
        if AGGREGATOR_DELAY:
            time.sleep(AGGREGATOR_DELAY)
        items = parse_feed(client.feed_bytes(url), {"name": "Google News", "aggregator": True})
    except Exception as exc:  # noqa: BLE001
        log.warning("news search failed for %s (%s)", query, exc)
        if on_error:
            on_error(exc)
        return []
    return filter_and_sort(items, days, now)[:limit]
