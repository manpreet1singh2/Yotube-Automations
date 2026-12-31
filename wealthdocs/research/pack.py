"""Assemble the evidence pack: numbered sources S1..Sn, data points and entities."""
from __future__ import annotations

import datetime as dt
import logging
from typing import Any, Dict, List, Optional

from ..config import Config
from ..models import NewsItem, ResearchPack, Source, Topic
from . import article, themes, wiki
from .clients import get_client
from .news import search_news

log = logging.getLogger("wealthdocs.research")

PER_SOURCE_LIMIT = 12000
TOTAL_LIMIT = 120000
MIN_USEFUL = 300  # an encyclopedia/data source with less text than this is not worth a number
MIN_NEWS = 20


class _Builder:
    def __init__(self, today: str):
        self.today = today
        self.sources: List[Source] = []
        self.data_points: List[Dict[str, str]] = []
        self.entities: List[Dict[str, str]] = []

    def add(self, title: str, url: str, publisher: str, kind: str, text: str, published: str = "",
            limit: int = PER_SOURCE_LIMIT) -> Optional[Source]:
        text = (text or "").strip()
        if not text or any(s.url == url for s in self.sources):
            return None
        src = Source(id="tmp%d" % len(self.sources), title=title, url=url, publisher=publisher,
                     published=published[:10], retrieved=self.today, kind=kind, text=text[:limit])
        self.sources.append(src)
        return src

    def entity(self, name: str, typ: str, wikipedia_title: str = "") -> None:
        if name and not any(e["name"].casefold() == name.casefold() for e in self.entities):
            self.entities.append({"name": name, "type": typ, "wikipedia_title": wikipedia_title})

    def finish(self, topic: Topic) -> ResearchPack:
        kept: List[Source] = []
        total = 0
        for s in self.sources:  # priority order: earlier sources win the size budget
            room = TOTAL_LIMIT - total
            minimum = MIN_NEWS if s.kind in ("news", "data", "official") else MIN_USEFUL
            if room < minimum:
                continue
            if len(s.text) > room:
                s.text = wiki._cut(s.text, room)
            if len(s.text) < minimum:
                continue
            kept.append(s)
            total += len(s.text)
        ids = {}
        for n, s in enumerate(kept, 1):
            ids[s.id] = "S%d" % n
            s.id = ids[s.id]
        points = [dict(p, source_id=ids[p["source_id"]]) for p in self.data_points if p["source_id"] in ids]
        return ResearchPack(topic=topic, sources=kept, data_points=points, entities=self.entities)


def _news_source(client, b: _Builder, item: NewsItem, fetch_pages: bool) -> None:
    text = ""
    if fetch_pages and not article.is_paywalled(item.url):
        try:
            page = client.page_html(item.url)
            text = article.readable_text(page, PER_SOURCE_LIMIT) if page else ""
        except Exception as exc:  # noqa: BLE001
            log.info("article not fetched %s (%s)", item.url, exc)
    if not text:
        text = (item.summary or "").strip()
        text = (item.title + ". " + text).strip() if text else item.title
    b.add(item.title, item.url, item.publisher, "news", text, item.published)


def _llm_wiki_titles(llm, prompt: str, key: str) -> List[Dict[str, str]]:
    if llm is None:
        return []
    try:
        out = llm.json(prompt, role="text", temperature=0.2)
    except Exception as exc:  # noqa: BLE001
        log.warning("LLM concept extraction failed (%s)", exc)
        return []
    rows = out.get(key, []) if isinstance(out, dict) else out if isinstance(out, list) else []
    return [r for r in rows if isinstance(r, dict) and r.get("wikipedia_title")][:6]


def _wiki_source(client, b: _Builder, title: str, limit: int, typ: str = "") -> Optional[Dict[str, Any]]:
    try:
        page = wiki.fetch_page(client, title)
    except Exception as exc:  # noqa: BLE001
        log.warning("Wikipedia failed for %s (%s)", title, exc)
        return None
    if not page:
        return None
    b.add(page["title"], page["url"], "Wikipedia", "encyclopedia", wiki.trim_article(page["text"], limit),
          page["touched"], limit=limit)
    if typ:
        b.entity(page["title"], typ, page["title"])
    return page


def _documentary_pack(cfg: Config, llm, topic: Topic, client, b: _Builder) -> None:
    b.entity(topic.subject, "person", topic.wikipedia_title)
    _wiki_source(client, b, topic.wikipedia_title or topic.subject, PER_SOURCE_LIMIT)

    facts = None
    if topic.wikidata_id:
        try:
            facts = wiki.fetch_person_facts(client, topic.wikidata_id)
        except Exception as exc:  # noqa: BLE001
            log.warning("Wikidata failed for %s (%s)", topic.wikidata_id, exc)
    companies: List[tuple] = []
    if facts:
        lines = ["%s: %s" % (f["label"], f["value"]) for f in facts["facts"]]
        src = b.add("Wikidata: %s" % (facts.get("label") or topic.subject),
                    "https://www.wikidata.org/wiki/%s" % topic.wikidata_id, "Wikidata", "data", "\n".join(lines))
        if src:
            for f in facts["facts"]:
                b.data_points.append({"label": f["label"], "value": f["value"], "source_id": src.id})
        companies = [c for c in facts["related"]["companies"] if c[1]]
        for lab, title in facts["related"]["places"][:1]:
            b.entity(lab, "place", title)

    if len(companies) < 2 and not cfg.mock:
        rows = _llm_wiki_titles(llm, (
            "List up to 3 companies that made %s wealthy (the main ones). Give exact English Wikipedia article "
            'titles. Answer only JSON: {"companies": [{"name": "...", "wikipedia_title": "..."}]}' % topic.subject),
            "companies")
        companies += [(r.get("name", r["wikipedia_title"]), r["wikipedia_title"]) for r in rows]
    seen = set()
    for lab, title in companies:
        if title in seen or len(seen) >= 3:
            continue
        seen.add(title)
        page = _wiki_source(client, b, title, 8000)
        if page:
            b.entity(lab, "company", page["title"])

    items = list(topic.news)
    for extra in search_news(cfg, topic.subject, client=client, limit=6):
        if all(extra.url != i.url for i in items):
            items.append(extra)
    for item in items[:5]:
        _news_source(client, b, item, fetch_pages=not cfg.mock)


def _worldbank(client, b: _Builder, indicators: List[tuple]) -> None:
    for code, label in indicators:
        try:
            data = client.worldbank("WLD;IND", code)
            rows = data[1] if isinstance(data, list) and len(data) > 1 else []
        except Exception as exc:  # noqa: BLE001
            log.info("World Bank %s unavailable (%s)", code, exc)
            continue
        lines = ["%s, %s: %.2f" % (r["country"]["value"], r["date"], r["value"])
                 for r in rows if r.get("value") is not None][:8]
        if not lines:
            continue
        src = b.add("World Bank: %s" % label, "https://data.worldbank.org/indicator/%s" % code,
                    "World Bank", "official", "%s\n%s" % (label, "\n".join(lines)))
        if src:
            for r in rows:
                if r.get("value") is not None:
                    b.data_points.append({"label": "%s, %s (%s)" % (label, r["country"]["value"], r["date"]),
                                          "value": "%.2f" % r["value"], "source_id": src.id})
    del b.data_points[60:]


def _opportunity_pack(cfg: Config, llm, topic: Topic, client, b: _Builder) -> None:
    b.entity(topic.subject, "industry")
    for item in topic.news[:8]:
        _news_source(client, b, item, fetch_pages=not cfg.mock)

    wikis, indicators = themes.theme_info(topic.slug, topic.subject)
    concepts: List[Dict[str, str]] = []
    if not cfg.mock:
        headlines = "\n".join("- %s" % n.title for n in topic.news[:8])
        concepts = _llm_wiki_titles(llm, (
            'The video theme is "%s". Headlines:\n%s\n\nName up to 5 key concepts, industries, technologies or '
            "companies a viewer needs to understand, with exact English Wikipedia article titles. Answer only JSON: "
            '{"concepts": [{"name": "...", "type": "company|industry|concept|person|place", '
            '"wikipedia_title": "..."}]}' % (topic.subject, headlines)), "concepts")
    titles = [(c["wikipedia_title"], c.get("type", "concept")) for c in concepts]
    if not titles:
        titles = [(t, "company" if t in ("Nvidia",) else "industry") for t in wikis]
    if not titles and not cfg.mock:
        try:
            hits = client.wikipedia({"action": "query", "list": "search", "srsearch": topic.subject,
                                     "srlimit": 3}).get("query", {}).get("search", [])
            titles = [(h["title"], "concept") for h in hits]
        except Exception as exc:  # noqa: BLE001
            log.info("Wikipedia search failed (%s)", exc)
    for title, typ in titles[:5]:
        _wiki_source(client, b, title, 8000, typ if typ in ("person", "company", "place", "industry", "concept")
                     else "concept")
    if indicators and not cfg.mock:
        _worldbank(client, b, indicators[:2])


def build_pack(cfg: Config, llm, topic: Topic, client=None) -> ResearchPack:
    client = client or get_client(cfg)
    b = _Builder(dt.date.today().isoformat())
    if topic.kind == "documentary":
        _documentary_pack(cfg, llm, topic, client, b)
    else:
        _opportunity_pack(cfg, llm, topic, client, b)
    return b.finish(topic)
