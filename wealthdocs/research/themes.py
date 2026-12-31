"""Deterministic grouping of news into opportunity themes (also used to validate LLM choices)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence

from ..models import NewsItem
from .news import publisher_key  # noqa: F401 (re-exported)

MIN_ITEMS = 3
MIN_PUBLISHERS = 2

# key, label, regex over title+summary, Wikipedia background titles, World Bank indicators (code, label)
THEMES = [
    ("ai-data-centers", "AI data centers and computing power",
     r"data ?cent(?:er|re)s?|\bgpus?\b|nvidia|hyperscal\w*|ai infrastructure|ai chips?|ai compute",
     ["Data center", "Nvidia", "Artificial intelligence"], []),
    ("semiconductors", "Semiconductors and chip manufacturing",
     r"semiconductors?|chipmak\w*|chip makers?|foundr(?:y|ies)|\btsmc\b|\bchips?\b", ["Semiconductor industry"], []),
    ("ai-software", "AI tools and automation for business",
     r"\bai\b|artificial intelligence|generative|chatbots?|openai|agentic|\bllms?\b|machine learning",
     ["Artificial intelligence", "Generative artificial intelligence"], []),
    ("solar-renewables", "Solar and renewable energy",
     r"solar(?! industries)|renewables?|wind (?:power|farms?|energy)|green hydrogen|clean energy|energy transition",
     ["Solar power", "Renewable energy"], [("EG.ELC.RNEW.ZS", "Renewable electricity output (% of total)")]),
    ("ev-batteries", "Electric vehicles and batteries",
     r"electric vehicles?|\bevs?\b|batter(?:y|ies)|lithium|charging stations?|energy storage",
     ["Electric vehicle", "Lithium-ion battery"], []),
    ("nuclear-power", "Nuclear power and uranium",
     r"nuclear|uranium|reactors?|\bsmrs?\b", ["Nuclear power"], []),
    ("gold-metals", "Gold and precious metals", r"\bgold\b|\bsilver\b|bullion|precious metals?", ["Gold as an investment"], []),
    ("critical-minerals", "Critical minerals and rare earths",
     r"rare earths?|critical minerals?|\bcopper\b|\bcobalt\b|\bnickel\b", ["Rare-earth element"], []),
    ("real-estate", "Real estate and housing",
     r"housing|real estate|mortgages?|home prices?|property prices?|\breits?\b|rental yields?", ["Real estate"], []),
    ("rates-bonds", "Interest rates and bond investing",
     r"interest rates?|rate cuts?|rate hikes?|treasury yields?|bond yields?|\bbonds?\b|central bank",
     ["Interest rate", "Bond (finance)"], []),
    ("crypto", "Digital assets and stablecoins",
     r"bitcoin|crypto\w*|stablecoins?|\bether(?:eum)?\b|blockchain", ["Bitcoin", "Stablecoin"], []),
    ("fintech-payments", "Fintech and digital payments",
     r"\bupi\b|fintech|digital payments?|neobanks?|payments? (?:app|firm|startup)|buy now,? pay later",
     ["Financial technology", "Unified Payments Interface"], []),
    ("health-biotech", "Healthcare, obesity drugs and biotech",
     r"glp-?1|obesity|weight[- ]loss|biotech\w*|pharma\w*|ozempic|wegovy|healthcare|drug ?makers?",
     ["Pharmaceutical industry", "Biotechnology"], []),
    ("defence-space", "Defence, drones and the space economy",
     r"defen[cs]e|drones?|aerospace|missiles?|satellites?|spacex|\bisro\b|rockets?|space economy",
     ["Aerospace industry", "Space industry"], []),
    ("manufacturing-shift", "Manufacturing and supply-chain shift",
     r"manufacturing|supply chains?|make in india|\bpli\b|factory|factories|reshoring|assembly (?:plant|line)s?",
     ["Manufacturing", "Supply chain"], [("NV.IND.MANF.ZS", "Manufacturing, value added (% of GDP)")]),
    ("trade-tariffs", "Tariffs and shifting global trade",
     r"tariffs?|trade war|trade deals?|trade agreements?|exports?|imports?", ["Tariff", "International trade"], []),
    ("startups-vc", "Startups and venture capital",
     r"startups?|venture capital|funding rounds?|series [a-d]\b|unicorns?|seed funding", ["Venture capital", "Startup company"], []),
    ("ipos", "IPOs and public markets",
     r"\bipos?\b|initial public offering|listing debut|stock market debut", ["Initial public offering"], []),
    ("agri-food", "Agriculture and food supply",
     r"agricultur\w*|farmers?|crops?|food prices?|fertili[sz]ers?|monsoon|agritech", ["Agriculture"], []),
    ("ecommerce", "E-commerce and quick commerce",
     r"quick commerce|e-?commerce|zepto|blinkit|instamart|online retail|amazon|flipkart", ["E-commerce", "Quick commerce"], []),
    ("infrastructure", "Infrastructure and construction",
     r"infrastructure|railways?|highways?|airports?|\bports?\b|metro rail|construction", ["Infrastructure"], []),
    ("tourism", "Travel and tourism", r"tourism|tourists?|airlines?|hotels?|travel demand", ["Tourism"], []),
    ("wealth-products", "Mutual funds, ETFs and personal investing",
     r"mutual funds?|\bsips?\b|\betfs?\b|index funds?|wealth management|retail investors?",
     ["Mutual fund", "Exchange-traded fund"], []),
    ("oil-gas", "Oil, gas and energy commodities",
     r"oil prices?|crude|\bopec\b|natural gas|\blng\b|brent", ["Petroleum industry"], []),
    ("cybersecurity", "Cybersecurity", r"cyber\w*|ransomware|data breach\w*|hackers?", ["Computer security"], []),
    ("robotics", "Robotics and industrial automation", r"robots?|robotics|humanoids?|industrial automation", ["Robotics"], []),
    ("creator-economy", "The creator economy and digital media",
     r"creators?|influencers?|streaming|youtube|podcasts?|short[- ]video", ["Creator economy"], []),
]

STOP = set("""a an and are as at be been but by for from has have he her his how i in into is it its more most new
no not of on one or our out over she so than that the their them they this to up us was we were what when where which
who why will with you your says say said after before about amid could would should may might can year years day days
week weeks month billion million trillion percent per cent market markets stock stocks shares share company companies
business news report reports india indian global world us uk first big top latest now today inc ltd co corp group
price prices rise rises rose fall falls fell gains gain growth plans plan deal deals set sets back also just all two
three still amid vs""".split())


@dataclass
class Cluster:
    key: str
    label: str
    items: List[int] = field(default_factory=list)  # indexes into the news list
    publishers: List[str] = field(default_factory=list)
    wiki: List[str] = field(default_factory=list)
    indicators: List[tuple] = field(default_factory=list)
    keywords: List[str] = field(default_factory=list)  # lower-case regex fragments or words

    @property
    def supported(self) -> bool:
        return len(self.items) >= MIN_ITEMS and len(self.publishers) >= MIN_PUBLISHERS


def item_text(item: NewsItem) -> str:
    return ("%s. %s" % (item.title, item.summary)).lower()


def distinct_publishers(items: Iterable[NewsItem]) -> List[str]:
    keys = []
    for it in items:
        k = publisher_key(it.publisher) or it.url.split("/")[2]
        if k not in keys:
            keys.append(k)
    return keys


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60].strip("-")


def _build(key: str, label: str, idxs: Sequence[int], news: List[NewsItem], wiki, indicators, keywords) -> Cluster:
    items = [news[i] for i in idxs]
    return Cluster(key=key, label=label, items=list(idxs), publishers=distinct_publishers(items),
                   wiki=list(wiki), indicators=list(indicators), keywords=list(keywords))


def _tokens(title: str) -> List[str]:
    words = re.findall(r"[a-z][a-z0-9'-]+", title.lower())
    return [w.rstrip("s") if len(w) > 4 and w.endswith("s") and not w.endswith("ss") else w for w in words]


def lexicon_clusters(news: List[NewsItem]) -> List[Cluster]:
    out = []
    for key, label, pattern, wiki, indicators in THEMES:
        rx = re.compile(pattern, re.I)
        idxs = [i for i, it in enumerate(news) if rx.search(item_text(it))]
        if idxs:
            out.append(_build(key, label, idxs, news, wiki, indicators, [pattern]))
    return out


def term_clusters(news: List[NewsItem]) -> List[Cluster]:
    """Frequent title words and word pairs shared across publishers (for news no theme covers)."""
    docs = []
    for it in news:
        toks = [t for t in _tokens(it.title)]
        grams = set(t for t in toks if t not in STOP and len(t) > 3)
        for a, b in zip(toks, toks[1:]):
            if a not in STOP and b not in STOP and len(a) > 2 and len(b) > 2:
                grams.add(a + " " + b)
        docs.append(grams)
    index: Dict[str, List[int]] = {}
    for i, grams in enumerate(docs):
        for g in grams:
            index.setdefault(g, []).append(i)
    out = []
    for term, idxs in index.items():
        if len(idxs) < MIN_ITEMS:
            continue
        c = _build("term-" + slugify(term), term.title(), idxs, news, [], [], [re.escape(term)])
        if c.supported:
            out.append(c)
    # keep bigrams over unigrams they cover, then the biggest clusters
    out.sort(key=lambda c: (-len(c.publishers), -len(c.items), c.label))
    chosen: List[Cluster] = []
    for c in out:
        if any(set(c.items) <= set(o.items) or set(o.items) <= set(c.items) for o in chosen):
            continue
        chosen.append(c)
    return chosen[:15]


def _plain(text: str) -> str:
    text = re.sub(r"^opportunity-", "", text.strip().lower())
    return re.sub(r"[-_]+", " ", text)


def theme_key(text: str) -> Optional[str]:
    """Lexicon theme that a subject/slug/label belongs to, or None. Lets 'AI data centers' and
    'Data centre boom' count as the same theme."""
    plain = _plain(text)
    for key, label, pattern, wikis, indicators in THEMES:
        if plain in (key.replace("-", " "), _plain(slugify(label))):
            return key
    for key, label, pattern, wikis, indicators in THEMES:
        if re.search(pattern, plain, re.I):
            return key
    return None


def _word_set(text: str) -> set:
    return {w for w in re.findall(r"[a-z]{3,}", _plain(text)) if w not in STOP}


def is_recent_theme(key: str, label: str, recent: Iterable[str]) -> bool:
    """True if `recent` (slugs/subjects used lately) already covers this theme, including near-synonyms."""
    mine = _word_set(label)
    key = key or theme_key(label) or ""
    for r in recent:
        if not r:
            continue
        if key and not key.startswith("term-") and theme_key(r) == key:
            return True
        theirs = _word_set(r)
        if mine and theirs and len(mine & theirs) / float(min(len(mine), len(theirs))) >= 0.6:
            return True
    return False


def build_clusters(news: List[NewsItem], avoid: Optional[Iterable[str]] = None) -> List[Cluster]:
    """Supported clusters (>=3 items, >=2 publishers), best first, skipping recently used themes."""
    avoid_list = [a for a in (avoid or []) if a]
    def used(c: Cluster) -> bool:
        return is_recent_theme(c.key, c.label, avoid_list)
    lex = [c for c in lexicon_clusters(news) if c.supported and not used(c)]
    # Prefer the specific theme over an umbrella that mostly contains it (e.g. data centers vs "AI").
    def covers(narrow: Cluster, broad: Cluster) -> bool:
        order = [t[0] for t in THEMES]
        smaller = len(narrow.items) < len(broad.items) or (
            len(narrow.items) == len(broad.items) and order.index(narrow.key) < order.index(broad.key))
        return smaller and len(set(narrow.items) & set(broad.items)) >= 0.8 * len(narrow.items)
    lex = [b for b in lex if not any(covers(a, b) for a in lex if a is not b)]
    lex.sort(key=lambda c: (-len(c.publishers), -len(c.items), c.key))
    if lex:
        return lex
    return [c for c in term_clusters(news) if not used(c)]


def items_match(items: Iterable[NewsItem], keywords: Sequence[str]) -> List[NewsItem]:
    rxs = [re.compile(k, re.I) for k in keywords if k]
    return [it for it in items if any(rx.search(item_text(it)) for rx in rxs)]


def theme_info(topic_slug: str, subject: str):
    """(wikipedia titles, indicators) of the lexicon theme that a topic corresponds to, else ([], [])."""
    slug = topic_slug.replace("opportunity-", "", 1)
    for key, label, pattern, wikis, indicators in THEMES:
        if slug in (key, slugify(label)) or slugify(subject) == slugify(label):
            return wikis, indicators
    for key, label, pattern, wikis, indicators in THEMES:
        if re.search(pattern, subject, re.I):
            return wikis, indicators
    return [], []
