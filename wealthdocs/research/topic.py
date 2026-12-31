"""Choose today's subject: a real wealthy person (documentary) or a news-backed opportunity theme."""
from __future__ import annotations

import datetime as dt
import hashlib
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

import yaml

from ..config import Config
from ..models import NewsItem, Topic
from . import themes
from .clients import fixtures_dir

log = logging.getLogger("wealthdocs.research")

FIXTURE_PERSON = "Warren Buffett"  # the person captured in tests/fixtures/research (mock mode)


# ---- documentary ------------------------------------------------------------------------------
def load_people(cfg: Config) -> List[Dict[str, str]]:
    path = cfg.root / cfg.get("research.people_file", "config/people.yaml")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    people = [p for p in data.get("people", []) if p.get("name") and p.get("wikipedia")]
    if not people:
        raise RuntimeError("no people in %s" % path)
    return people


def name_variants(person: Dict[str, str]) -> List[str]:
    names = {person["name"], re.sub(r"\s*\(.*?\)\s*$", "", person["wikipedia"])}
    for n in list(names):
        parts = n.replace(".", ". ").split()
        parts = [p for p in parts if not re.fullmatch(r"[A-Z]\.?", p) and p.lower() not in ("jr.", "sr.")]
        if len(parts) >= 3 and len(" ".join(parts[-2:])) >= 12:
            names.add(" ".join(parts[-2:]))
        if len(parts) >= 2:
            names.add(parts[0] + " " + parts[-1])
    return sorted((n for n in names if len(n) >= 4), key=len, reverse=True)


def news_mentions(person: Dict[str, str], news: List[NewsItem]) -> List[NewsItem]:
    variants = name_variants(person)
    if not variants:
        return []
    rx = re.compile(r"(?<![A-Za-z])(?:%s)(?![A-Za-z])" % "|".join(re.escape(n) for n in variants), re.I)
    return [n for n in news if rx.search(n.title) or rx.search(n.summary)]


def _rotation(people: List[Dict[str, str]], date: dt.date) -> List[Dict[str, str]]:
    """Stable pseudo-random order, then start from a date-derived offset so the pick is deterministic."""
    order = sorted(people, key=lambda p: hashlib.sha1(p["wikipedia"].encode("utf-8")).hexdigest())
    start = date.toordinal() % len(order)
    return order[start:] + order[:start]


def _is_recent(person: Dict[str, str], recent: set) -> bool:
    slug = "documentary-" + themes.slugify(person["name"])
    return slug in recent or person["name"].casefold() in recent or person["wikipedia"].casefold() in recent


def _ask_llm_person(llm, shortlist: List[Tuple[Dict[str, str], List[NewsItem]]]) -> Optional[Dict[str, str]]:
    lines = []
    for i, (p, items) in enumerate(shortlist):
        lines.append("%d. %s - news: %s" % (i + 1, p["name"], "; ".join(n.title for n in items[:3])))
    prompt = (
        "We make a documentary about how a real person built their wealth. These people are in the news now.\n"
        "Pick the one whose current news makes a documentary most timely and whose wealth story is richest.\n"
        'Answer only JSON: {"choice": <number from the list>, "why": "<one sentence>"}\n\n' + "\n".join(lines))
    try:
        out = llm.json(prompt, role="text", temperature=0.2)
        choice = int(out["choice"]) if isinstance(out, dict) else 0
    except Exception as exc:  # noqa: BLE001
        log.warning("LLM person choice failed (%s); using deterministic pick", exc)
        return None
    return shortlist[choice - 1][0] if 1 <= choice <= len(shortlist) else None


def _documentary(cfg: Config, llm, history, date: dt.date, language: str, news: List[NewsItem]) -> Topic:
    people = load_people(cfg)
    days = int(cfg.get("research.avoid_repeat_days", 365))
    # Mock mode only has captured data for one person, so only that person can be chosen offline.
    pool = ([p for p in people if p["name"] == FIXTURE_PERSON] or people[:1]) if cfg.mock else people
    chosen: Dict[str, str] = {}
    news_hits: List[NewsItem] = []
    # Normally skip everyone used within avoid_repeat_days. If the list is exhausted, shrink the window.
    for window in sorted({days, days // 2, 90, 30, 0}, reverse=True):
        if window > days:
            continue
        recent = {s.casefold() for s in history.recent_subjects(window, today=date)} if window > 0 else set()
        candidates = [p for p in _rotation(pool, date) if not _is_recent(p, recent)]
        if not candidates:
            continue
        timely = [(p, news_mentions(p, news)) for p in candidates]
        timely = [(p, hits) for p, hits in timely if hits]
        timely.sort(key=lambda t: -len(t[1]))  # stable: ties keep the rotation order
        if timely:
            chosen, news_hits = timely[0]
            if not cfg.mock and llm is not None and len(timely) > 1:
                picked = _ask_llm_person(llm, timely[:6])
                if picked is not None:  # always one of the shortlist, so always a person from the file
                    chosen = picked
                    news_hits = dict((p["wikipedia"], h) for p, h in timely[:6])[picked["wikipedia"]]
        else:
            chosen = candidates[0]
        break
    name = chosen["name"]
    if news_hits:
        reason = "%s is in the news now: %s." % (name, "; ".join(
            "%s (%s)" % (n.title, n.publisher or "news") for n in news_hits[:3]))
    else:
        reason = "%s is not in today's headlines; chosen by the daily rotation of well-documented wealth stories." % name
    return Topic(kind="documentary", language=language, slug="documentary-" + themes.slugify(name),
                 title="The Wealth Story of %s" % name,
                 subject=name, reason=reason, wikipedia_title=chosen["wikipedia"],
                 wikidata_id=chosen.get("wikidata", ""), news=news_hits[:5])


# ---- opportunity ------------------------------------------------------------------------------
def _ask_llm_theme(llm, news: List[NewsItem], clusters: List[themes.Cluster]) -> Optional[Dict[str, Any]]:
    headlines = "\n".join("%d. [%s] %s" % (i, n.publisher, n.title) for i, n in enumerate(news[:80]))
    cands = "\n".join("- %s: %s (items %s)" % (c.key, c.label, ", ".join(str(i) for i in c.items[:12]))
                      for c in clusters[:12]) or "(none)"
    prompt = (
        "You pick the topic of a YouTube video about how ordinary people can build wealth.\n"
        "From the numbered real headlines below choose ONE emerging real-world opportunity theme (an industry, "
        "technology or trend where money is flowing). It must be supported by at least 3 different headlines "
        "from at least 2 different publishers. Do not invent anything that the headlines do not show.\n"
        "Candidate groups found automatically:\n" + cands + "\n\nHeadlines:\n" + headlines + "\n\n"
        'Answer only JSON: {"cluster": "<candidate key or null>", "theme": "<short theme name>", '
        '"title": "<working video title>", "keywords": ["<words that appear in the supporting headlines>"], '
        '"item_indexes": [<headline numbers>], "reason": "<one or two sentences>"}')
    try:
        out = llm.json(prompt, role="text", temperature=0.3)
    except Exception as exc:  # noqa: BLE001
        log.warning("LLM theme choice failed (%s); using keyword clusters", exc)
        return None
    return out if isinstance(out, dict) else None


def _validate_llm_theme(choice: Dict[str, Any], news: List[NewsItem],
                        clusters: List[themes.Cluster]) -> Optional[Tuple[str, str, List[NewsItem], List[str]]]:
    """Return (theme, title, supporting items, wiki titles) or None when the news does not support it."""
    theme = str(choice.get("theme") or "").strip()
    title = str(choice.get("title") or "").strip()
    by_key = {c.key: c for c in clusters}
    cluster = by_key.get(str(choice.get("cluster") or ""))
    if cluster is not None:
        items = [news[i] for i in cluster.items]
        return (theme or cluster.label), title, items, cluster.wiki
    if not theme:
        return None
    try:
        idxs = [int(i) for i in choice.get("item_indexes", [])]
    except (TypeError, ValueError):
        return None
    items = [news[i] for i in dict.fromkeys(idxs) if 0 <= i < len(news)]
    keywords = [re.escape(str(k).lower()) for k in choice.get("keywords", []) if len(str(k).strip()) >= 3]
    if not keywords:
        return None
    items = themes.items_match(items, keywords)  # only headlines that really mention the theme
    unique = list({n.url: n for n in items}.values())
    if len(unique) < themes.MIN_ITEMS or len(themes.distinct_publishers(unique)) < themes.MIN_PUBLISHERS:
        return None
    return theme, title, unique, []


def _evidence(items: List[NewsItem]) -> str:
    return "; ".join("%s (%s%s)" % (n.title, n.publisher or "news", ", " + n.published[:10] if n.published else "")
                     for n in items[:4])


def _opportunity(cfg: Config, llm, history, date: dt.date, language: str, news: List[NewsItem]) -> Topic:
    days = int(cfg.get("research.avoid_theme_days", 30))
    recent = history.recent_subjects(days, today=date)
    clusters = themes.build_clusters(news, avoid=recent)
    if not clusters:  # everything supported was used recently: allow reuse rather than publish nothing
        clusters = themes.build_clusters(news)
    if not clusters:
        raise RuntimeError("no opportunity theme is supported by at least %d news items from %d publishers"
                           % (themes.MIN_ITEMS, themes.MIN_PUBLISHERS))
    theme = title = ""
    items: List[NewsItem] = []
    wiki: List[str] = []
    reason_llm = ""
    if not cfg.mock and llm is not None:
        choice = _ask_llm_theme(llm, news, clusters)
        checked = _validate_llm_theme(choice, news, clusters) if choice else None
        if checked:
            theme, title, items, wiki = checked
            reason_llm = str(choice.get("reason") or "").strip()
        elif choice:
            log.warning("LLM theme %r rejected: not supported by the news", choice.get("theme"))
    if not items:
        c = clusters[0]
        theme, items, wiki = c.label, [news[i] for i in c.items], c.wiki
    items = sorted({n.url: n for n in items}.values(), key=lambda n: n.published, reverse=True)
    pubs = len(themes.distinct_publishers(items))
    reason = "%s%d recent news items from %d publishers point to this theme: %s." % (
        (reason_llm + " ") if reason_llm else "", len(items), pubs, _evidence(items))
    title = title or "%s: The Wealth Opportunity Most People Miss" % theme
    return Topic(kind="opportunity", language=language, slug="opportunity-" + themes.slugify(theme),
                 title=title, subject=theme, reason=reason, news=items[:10])


def select_topic(cfg: Config, llm, history, date: dt.date, kind: str, language: str,
                 news: List[NewsItem]) -> Topic:
    if kind == "documentary":
        return _documentary(cfg, llm, history, date, language, news)
    if kind == "opportunity":
        return _opportunity(cfg, llm, history, date, language, news)
    raise ValueError("unknown kind %r" % kind)
