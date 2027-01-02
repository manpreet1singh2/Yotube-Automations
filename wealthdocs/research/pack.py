"""Assemble the evidence pack: numbered sources S1..Sn, data points and entities.

Rules that keep the script honest:
- every source states only what it says; allegations are labelled as unproven;
- news about someone else with a similar name is never attached to the subject;
- syndicated copies, non-English text, junk pages and low-value stubs are dropped;
- `published` is only ever a date a publisher stated (encyclopedia/data sources have none).
"""
from __future__ import annotations

import datetime as dt
import logging
from typing import Any, Dict, List, Optional

from ..config import Config
from ..models import NewsItem, ResearchPack, Source, Topic
from . import article, evidence, net, themes, wiki
from .clients import get_client
from .errors import SourcesDown, SubjectFailed
from .news import near_duplicate, publisher_key, search_news, title_tokens

log = logging.getLogger("wealthdocs.research")

PER_SOURCE_LIMIT = 12000
TOTAL_LIMIT = 120000
MIN_USEFUL = 300  # an encyclopedia source with less text than this is not worth a number
MIN_NEWS = 20
LOW_VALUE = 120  # news text shorter than this is a headline stub
MAX_LOW_VALUE = 2
MAX_NEWS_DOCUMENTARY = 3
COMPANY_LIMIT = 6000


class _Builder:
    def __init__(self, today: str):
        self.today = today
        self.sources: List[Source] = []
        self.data_points: List[Dict[str, str]] = []
        self.entities: List[Dict[str, str]] = []
        self.network_errors = 0  # source failures that look like an outage

    def note_error(self, exc: BaseException) -> None:
        if net.is_network_error(exc):
            self.network_errors += 1

    def add(self, title: str, url: str, publisher: str, kind: str, text: str, published: str = "",
            limit: int = PER_SOURCE_LIMIT) -> Optional[Source]:
        text = (text or "").strip()
        if not text or any(s.url == url for s in self.sources):
            return None
        if kind == "news":
            if not evidence.is_english(title + " " + text):
                log.info("skipping non-English source %s", url)
                return None
            for s in self.sources:
                if s.kind == "news" and (near_duplicate(title_tokens(s.title), title_tokens(title))
                                         or evidence.near_duplicate_text(s.text, text)):
                    log.info("skipping duplicate/syndicated source %s", url)
                    return None
        src = Source(id="tmp%d" % len(self.sources), title=title, url=url, publisher=publisher,
                     published=published[:10], retrieved=self.today, kind=kind, text=text[:limit])
        self.sources.append(src)
        return src

    def entity(self, name: str, typ: str, wikipedia_title: str = "") -> None:
        if name and not any(e["name"].casefold() == name.casefold() for e in self.entities):
            self.entities.append({"name": name, "type": typ, "wikipedia_title": wikipedia_title})

    @staticmethod
    def group(s: Source) -> str:
        """Independence group: Wikipedia and Wikidata are one ecosystem; otherwise one group per publisher."""
        if s.publisher in ("Wikipedia", "Wikidata") or "wikipedia.org" in s.url or "wikidata.org" in s.url:
            return "wikimedia"
        return publisher_key(s.publisher) or s.url.split("/")[2]

    def finish(self, topic: Topic, min_sources: int, min_groups: int = 2) -> ResearchPack:
        kept: List[Source] = []
        total = 0
        for s in self.sources:  # priority order: earlier sources win the size budget
            minimum = MIN_NEWS if s.kind in ("news", "data", "official") else MIN_USEFUL
            room = TOTAL_LIMIT - total
            if room < minimum:
                continue
            if len(s.text) > room:
                s.text = wiki._cut(s.text, room)
            if len(s.text) < minimum:
                continue
            kept.append(s)
            total += len(s.text)
        # cap headline-only stubs, but never below what the pack needs
        stubs = [s for s in kept if s.kind == "news" and len(s.text) < LOW_VALUE]
        for s in reversed(stubs[MAX_LOW_VALUE:]):
            if len(kept) > min_sources:
                kept.remove(s)
        ids = {}
        for n, s in enumerate(kept, 1):
            ids[s.id] = "S%d" % n
            s.id = ids[s.id]
        points = [dict(p, source_id=ids[p["source_id"]]) for p in self.data_points if p["source_id"] in ids]
        pack = ResearchPack(topic=topic, sources=kept, data_points=points, entities=self.entities)
        groups = {self.group(s) for s in kept}
        outside = [s for s in kept if self.group(s) != "wikimedia" and len(s.text) >= LOW_VALUE]
        problem = ""
        if len(kept) < min_sources:
            problem = "only %d usable sources for '%s' (need %d)" % (len(kept), topic.subject, min_sources)
        elif len(groups) < min_groups or not outside:
            problem = ("'%s' has no independent reporting: %d publisher group(s) (need %d, one outside Wikimedia "
                       "with real text)" % (topic.subject, len(groups), min_groups))
        if problem:
            msg = problem
            if self.network_errors:
                raise SourcesDown(msg + "; %d source requests failed (network or rate limit)" % self.network_errors)
            raise SubjectFailed(msg)
        return pack


def independence_problem(sources, min_groups: int = 2) -> str:
    """'' when the sources are independent enough (same rule as `_Builder.finish`), else a plain-words reason."""
    groups = {_Builder.group(s) for s in sources}
    outside = [s for s in sources if _Builder.group(s) != "wikimedia" and len(s.text) >= LOW_VALUE]
    if len(groups) < min_groups or not outside:
        return ("no independent reporting: %d publisher group(s) (need %d, one outside Wikimedia with real text)"
                % (len(groups), min_groups))
    return ""


def _news_source(client, b: _Builder, item: NewsItem, fetch_pages: bool, variants: Optional[List[str]] = None,
                 recent: bool = False) -> None:
    text, published = "", item.published
    if fetch_pages and not article.is_paywalled(item.url):
        try:
            page = client.page_html(item.url)
            if page:
                text = article.readable_text(page, PER_SOURCE_LIMIT)
                published = published or article.published_date(page)
                if text and variants and not evidence.mentions(text, variants):
                    log.info("article does not mention the subject, using the summary: %s", item.url)
                    text = ""
        except Exception as exc:  # noqa: BLE001
            log.info("article not fetched %s (%s)", item.url, exc)
    if not text:
        text = (item.summary or "").strip()
        text = (item.title + ". " + text).strip() if text else item.title
    elif not text.startswith(item.title):
        text = item.title + "\n\n" + text
    if evidence.is_allegation(item.title, item.summary):
        who = item.publisher or "a news publisher"
        text = evidence.ALLEGATION_NOTE % (who, " on %s" % published[:10] if published else "") + "\n\n" + text
    if recent:  # context for the writer: this is a development of the last days, not part of the life story
        label = "RECENT DEVELOPMENT (%s%s): " % ("published " + published[:10] if published else "date unknown",
                                                 ", " + item.publisher if item.publisher else "")
        text = label + text
    b.add(item.title, item.url, item.publisher, "news", text, published)


def _llm_rows(llm, prompt: str, key: str) -> List[Dict[str, str]]:
    if llm is None:
        return []
    try:
        out = llm.json(prompt, role="text", temperature=0.2)
    except Exception as exc:  # noqa: BLE001
        log.warning("LLM concept extraction failed (%s)", exc)
        return []
    rows = out.get(key, []) if isinstance(out, dict) else out if isinstance(out, list) else []
    return [r for r in rows if isinstance(r, dict) and isinstance(r.get("wikipedia_title"), str)
            and r["wikipedia_title"].strip()][:6]


def _wiki_page(client, b: _Builder, title: str) -> Optional[Dict[str, Any]]:
    try:
        return wiki.fetch_page(client, title)
    except Exception as exc:  # noqa: BLE001
        b.note_error(exc)
        log.warning("Wikipedia failed for %s (%s)", title, exc)
        return None


def _wiki_source(client, b: _Builder, title: str, limit: int, typ: str = "",
                 page: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    page = page or _wiki_page(client, b, title)
    if not page:
        return None
    b.add(page["title"], page["url"], "Wikipedia", "encyclopedia", wiki.trim_article(page["text"], limit),
          "", limit=limit)  # no `published`: the extract is the current revision, not dated reporting
    if typ:
        b.entity(page["title"], typ, page["title"])
    return page


def _person_page(client, b: _Builder, topic: Topic) -> Optional[Dict[str, Any]]:
    """The subject's own article. Rejects a page whose Wikidata item is another person, follows a renamed
    page through the Wikidata sitelink, never accepts a disambiguation page."""
    tried = []
    titles = [t for t in (topic.wikipedia_title, topic.subject) if t]
    for title in titles + ["@wikidata"]:
        if title == "@wikidata":
            if not topic.wikidata_id:
                continue
            try:
                ent = wiki.fetch_entities(client, [topic.wikidata_id]).get(topic.wikidata_id) or {}
                title = wiki._enwiki(ent)
            except Exception as exc:  # noqa: BLE001
                b.note_error(exc)
                continue
            if not title or title in tried:
                continue
        if title in tried:
            continue
        tried.append(title)
        page = _wiki_page(client, b, title)
        if not page:
            continue
        if topic.wikidata_id and page.get("qid") and page["qid"] != topic.wikidata_id:
            log.warning("Wikipedia page %r is %s, not %s (similar name); ignored", page["title"], page["qid"],
                        topic.wikidata_id)
            continue
        return page
    return None


def _documentary_pack(cfg: Config, llm, topic: Topic, client, b: _Builder) -> None:
    from .topic import name_variants, news_mentions  # local import: topic imports nothing from here
    person = {"name": topic.subject, "wikipedia": topic.wikipedia_title or topic.subject}
    variants = name_variants(person)
    b.entity(topic.subject, "person", topic.wikipedia_title)
    page = _person_page(client, b, topic)
    if page is None:
        if b.network_errors:
            raise SourcesDown("Wikipedia is unreachable, cannot research %s" % topic.subject)
        raise SubjectFailed("no usable English Wikipedia article for %s (missing, ambiguous or another person)"
                            % topic.subject)
    _wiki_source(client, b, page["title"], PER_SOURCE_LIMIT, page=page)
    person_text = page["text"].lower()

    facts = None
    if topic.wikidata_id:
        try:
            facts = wiki.fetch_person_facts(client, topic.wikidata_id)
        except Exception as exc:  # noqa: BLE001
            b.note_error(exc)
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

    company_titles: List[tuple] = []
    if not cfg.mock:
        try:  # companies named in the lead of the article, then Wikidata's employer/owner items; category-checked
            titles = wiki.lead_companies(client, page["title"], page["text"], [t for _, t in companies if t])
            labels = dict((t, lab) for lab, t in companies)
            company_titles = [(labels.get(t, t), t) for t in titles]
        except Exception as exc:  # noqa: BLE001
            b.note_error(exc)
            log.info("company discovery failed (%s); using Wikidata items", exc)
            company_titles = list(companies)
        if len(company_titles) < 2:
            rows = _llm_rows(llm, (
                "List up to 3 companies that made %s wealthy (the main ones). Give exact English Wikipedia article "
                'titles. Answer only JSON: {"companies": [{"name": "...", "wikipedia_title": "..."}]}' % topic.subject),
                "companies")
            # only companies that the person's own article mentions: guards against look-alike company names
            company_titles += [(str(r.get("name") or r["wikipedia_title"]), r["wikipedia_title"].strip()) for r in rows
                               if r["wikipedia_title"].strip().lower() in person_text]
    else:
        company_titles = list(companies)
    seen = set()
    for lab, title in company_titles:
        if title in seen or len(seen) >= 3:
            continue
        seen.add(title)
        cpage = _wiki_source(client, b, title, COMPANY_LIMIT)
        if cpage:
            b.entity(lab, "company", cpage["title"])

    items = list(topic.news)
    for extra in search_news(cfg, topic.subject, client=client, limit=8, on_error=b.note_error):
        if all(extra.url != i.url for i in items):
            items.append(extra)
    company_names = [n for lab, t in company_titles for n in (lab, t)]
    relevant = [i for i in news_mentions(person, items)  # whole name, word-bounded, business context if ambiguous
                if evidence.is_primary_subject(i.title, variants, company_names)]  # about them, not in passing
    if not relevant:  # not in the last days' headlines: look further back for independent reporting
        for extra in search_news(cfg, topic.subject, client=client, limit=8, days=60, on_error=b.note_error):
            if all(extra.url != i.url for i in items):
                items.append(extra)
        relevant = [i for i in news_mentions(person, items)
                    if evidence.is_primary_subject(i.title, variants, company_names)]
    taken = 0
    for item in relevant:
        if taken >= MAX_NEWS_DOCUMENTARY:
            break
        before = len(b.sources)
        _news_source(client, b, item, fetch_pages=not cfg.mock, variants=variants, recent=True)
        taken += len(b.sources) - before


def _worldbank(client, b: _Builder, indicators: List[tuple]) -> None:
    for code, label in indicators:
        try:
            data = client.worldbank("WLD;IND", code)
            rows = data[1] if isinstance(data, list) and len(data) > 1 and isinstance(data[1], list) else []
        except Exception as exc:  # noqa: BLE001
            b.note_error(exc)
            log.info("World Bank %s unavailable (%s)", code, exc)
            continue
        rows = [r for r in rows if isinstance(r, dict) and r.get("value") is not None
                and isinstance(r.get("country"), dict)]
        rows.sort(key=lambda r: (r["country"].get("value", ""), str(r.get("date", ""))), reverse=False)
        lines = ["%s, %s: %.2f" % (r["country"]["value"], r.get("date"), r["value"]) for r in rows][:12]
        if not lines:
            continue
        src = b.add("World Bank: %s" % label, "https://data.worldbank.org/indicator/%s" % code,
                    "World Bank", "official", "%s\n%s" % (label, "\n".join(lines)))
        if src:
            for r in rows[:12]:
                b.data_points.append({"label": "%s, %s (%s)" % (label, r["country"]["value"], r.get("date")),
                                      "value": "%.2f" % r["value"], "source_id": src.id})


def _opportunity_pack(cfg: Config, llm, topic: Topic, client, b: _Builder) -> None:
    b.entity(topic.subject, "industry")
    for item in topic.news[:8]:
        _news_source(client, b, item, fetch_pages=not cfg.mock)

    wikis, indicators = themes.theme_info(topic.slug, topic.subject)
    concepts: List[Dict[str, str]] = []
    if not cfg.mock:
        headlines = "\n".join("- %s" % n.title for n in topic.news[:8])
        concepts = _llm_rows(llm, (
            'The video theme is "%s". Headlines:\n%s\n\nName up to 5 key concepts, industries, technologies or '
            "companies a viewer needs to understand, with exact English Wikipedia article titles. Answer only JSON: "
            '{"concepts": [{"name": "...", "type": "company|industry|concept|person|place", '
            '"wikipedia_title": "..."}]}' % (topic.subject, headlines)), "concepts")
    titles = [(c["wikipedia_title"].strip(), str(c.get("type", "concept"))) for c in concepts]
    if not titles:
        titles = [(t, "company" if t in ("Nvidia",) else "industry") for t in wikis]
    if not titles and not cfg.mock:
        try:
            hits = client.wikipedia({"action": "query", "list": "search", "srsearch": topic.subject,
                                     "srlimit": 3}).get("query", {}).get("search", [])
            titles = [(h["title"], "concept") for h in hits]
        except Exception as exc:  # noqa: BLE001
            b.note_error(exc)
            log.info("Wikipedia search failed (%s)", exc)
    for title, typ in titles[:5]:
        _wiki_source(client, b, title, 8000, typ if typ in ("person", "company", "place", "industry", "concept")
                     else "concept")
    if indicators and not cfg.mock:
        _worldbank(client, b, indicators[:2])


def build_pack(cfg: Config, llm, topic: Topic, client=None) -> ResearchPack:
    """Raises SubjectFailed (this subject cannot be researched), SourcesDown (network/Wikipedia down)."""
    client = client or get_client(cfg)
    b = _Builder(dt.date.today().isoformat())
    if topic.kind == "documentary":
        _documentary_pack(cfg, llm, topic, client, b)
    else:
        _opportunity_pack(cfg, llm, topic, client, b)
    return b.finish(topic, int(cfg.get("research.min_sources", 3)), int(cfg.get("research.min_publisher_groups", 2)))
