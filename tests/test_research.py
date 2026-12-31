from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

import pytest
import yaml

from wealthdocs.config import Config, ROOT, load
from wealthdocs.history import History
from wealthdocs.models import NewsItem, Topic
from wealthdocs.research import build_pack, fetch_news, select_topic
from wealthdocs.research import article, news as newsmod, themes, wiki
from wealthdocs.research.clients import FixtureClient, fixtures_dir
from wealthdocs.research.topic import load_people, news_mentions

FIX = ROOT / "tests" / "fixtures" / "research"
NOW = dt.datetime(2026, 12, 31, 12, 0, tzinfo=dt.timezone.utc)


class FakeLLM:
    """Same signature as the real LLM; returns a canned answer or raises."""

    def __init__(self, answer=None, error=None):
        self.answer, self.error, self.calls = answer, error, []

    def json(self, prompt, *, system=None, schema=None, role="text", grounded=False, temperature=0.4):
        self.calls.append(prompt)
        if self.error:
            raise self.error
        return self.answer


def item(title, publisher, day="2026-12-30", summary="", url=None):
    return NewsItem(title=title, url=url or "https://%s.example/%s" % (re.sub(r"\W", "", publisher.lower()),
                                                                    re.sub(r"\W", "-", title.lower())),
                    publisher=publisher, published=day + "T08:00:00+00:00", summary=summary)


def make_history(tmp_path):
    return History(tmp_path / "history.json")


def cfg_live(**research):
    cfg = load()
    cfg.data["research"].update(research)
    return cfg


# ---- config files -----------------------------------------------------------------------------
def test_people_file_is_well_formed():
    people = load_people(load())
    assert len(people) >= 120
    assert len({p["wikidata"] for p in people}) == len(people)
    assert len({p["wikipedia"] for p in people}) == len(people)
    assert all(re.fullmatch(r"Q\d+", p["wikidata"]) for p in people)
    assert sum(p["region"] == "india" for p in people) >= 25
    assert any(p["name"] == "Warren Buffett" and p["wikidata"] == "Q47213" for p in people)


def test_feeds_file_is_well_formed():
    feeds = yaml.safe_load((ROOT / "config" / "feeds.yaml").read_text(encoding="utf-8"))["feeds"]
    assert len(feeds) >= 30
    assert len({f["url"] for f in feeds}) == len(feeds)
    assert all(f["url"].startswith("http") and f["name"] for f in feeds)
    assert sum(1 for f in feeds if f.get("aggregator")) >= 5
    assert {f["region"] for f in feeds} == {"india", "global"}


# ---- news ------------------------------------------------------------------------------------
def test_parse_real_feed_captures():
    google = newsmod.parse_feed((FIX / "rss_google.xml").read_bytes(), {"name": "GN", "aggregator": True})
    bbc = newsmod.parse_feed((FIX / "rss_bbc.xml").read_bytes(), {"name": "BBC Business", "publisher": "BBC"})
    assert len(google) == 3 and len(bbc) == 3
    for it in google + bbc:
        assert it.title and it.url.startswith("http") and it.published and it.publisher
    assert all(i.publisher == "BBC" for i in bbc)
    assert all(not g.title.endswith(" - " + g.publisher) for g in google)  # publisher suffix removed


def test_dedupe_and_age_limit_and_order():
    items = [
        item("Old story", "A", day="2026-11-01"),
        item("Fresh story", "A", day="2026-12-30"),
        item("Fresh story", "B", day="2026-12-30"),  # same title, other url
        NewsItem("Same url", "https://x.example/a/?utm_source=rss", "C", "2026-12-31T01:00:00+00:00"),
        NewsItem("Same url again", "https://www.x.example/a", "D", "2026-12-31T02:00:00+00:00"),
        NewsItem("No date", "https://x.example/nodate", "E", ""),
    ]
    out = newsmod.filter_and_sort(items, 10, now=NOW)
    titles = [i.title for i in out]
    assert "Old story" not in titles and "No date" not in titles
    assert titles.count("Fresh story") == 1
    assert len([t for t in titles if t.startswith("Same url")]) == 1
    assert [i.published for i in out] == sorted((i.published for i in out), reverse=True)


class FeedClient:
    def __init__(self, mapping):
        self.mapping = mapping

    def feed_bytes(self, url):
        value = self.mapping[url]
        if isinstance(value, Exception):
            raise value
        return value


def test_fetch_news_tolerates_failing_feeds(tmp_path):
    feeds = tmp_path / "feeds.yaml"
    feeds.write_text(yaml.safe_dump({"feeds": [
        {"name": "Good", "publisher": "BBC", "url": "http://good.example/rss"},
        {"name": "Dead", "publisher": "Dead", "url": "http://dead.example/rss"},
        {"name": "Junk", "publisher": "Junk", "url": "http://junk.example/rss"}]}))
    cfg = Config({"research": {"feeds_file": "feeds.yaml", "max_news_age_days": 10 ** 5}}, root=tmp_path)
    client = FeedClient({"http://good.example/rss": (FIX / "rss_bbc.xml").read_bytes(),
                         "http://dead.example/rss": RuntimeError("down"),
                         "http://junk.example/rss": b"<html>not a feed</html>"})
    out = fetch_news(cfg, client=client, now=dt.datetime(2030, 1, 1, tzinfo=dt.timezone.utc))
    assert len(out) == 3


def test_publisher_key_collapses_sections():
    assert newsmod.publisher_key("Economic Times Markets") == newsmod.publisher_key("The Economic Times")
    assert newsmod.publisher_key("Mint") != newsmod.publisher_key("BBC")


def test_mock_news_is_offline_fixture():
    items = fetch_news(load(mock=True))
    assert len(items) >= 10 and all(isinstance(i, NewsItem) for i in items)


# ---- themes ----------------------------------------------------------------------------------
def test_cluster_needs_three_items_and_two_publishers():
    same_pub = [item("Solar farm opens in Gujarat", "Mint"), item("Rooftop solar subsidy widened", "Mint"),
                item("Solar module prices fall", "Mint")]
    assert not [c for c in themes.build_clusters(same_pub) if c.key == "solar-renewables"]
    mixed = same_pub[:2] + [item("Solar module prices fall", "BBC")]
    assert [c for c in themes.build_clusters(mixed) if c.key == "solar-renewables"]
    two = mixed[:2]
    assert not themes.build_clusters(two)


# ---- topic: documentary ------------------------------------------------------------------------
def test_documentary_rotation_is_deterministic_and_person_from_file(tmp_path):
    cfg, h = load(), make_history(tmp_path)
    names = {p["name"] for p in load_people(cfg)}
    a = select_topic(cfg, None, h, dt.date(2026, 12, 31), "documentary", "en", [])
    b = select_topic(cfg, None, h, dt.date(2026, 12, 31), "documentary", "en", [])
    c = select_topic(cfg, None, h, dt.date(2027, 1, 4), "documentary", "hi", [])
    assert a.subject == b.subject and a.subject in names and c.subject in names and a.subject != c.subject
    assert a.kind == "documentary" and a.slug.startswith("documentary-") and a.wikidata_id.startswith("Q")
    assert a.wikipedia_title


def test_documentary_skips_recent_subjects(tmp_path):
    cfg, h = load(), make_history(tmp_path)
    d = dt.date(2026, 12, 31)
    first = select_topic(cfg, None, h, d, "documentary", "en", [])
    h.record(d - dt.timedelta(days=5), {"slug": first.slug, "subject": first.subject, "published": True})
    second = select_topic(cfg, None, h, d, "documentary", "en", [])
    assert second.subject != first.subject


def test_documentary_prefers_person_in_the_news(tmp_path):
    cfg, h = load(), make_history(tmp_path)
    news = [item("Ratan Tata Trust faces new rules, regulator says", "Mint"),
            item("Gold rallies again", "BBC")]
    t = select_topic(cfg, None, h, dt.date(2026, 12, 31), "documentary", "en", news)
    assert t.subject == "Ratan Tata"
    assert t.news and "Ratan Tata" in t.news[0].title and "in the news" in t.reason


def test_news_match_is_word_bounded_and_short_names_safe():
    people = {p["name"]: p for p in load_people(load())}
    assert news_mentions(people["Jay-Z"], [item("Oil prices up 6%", "BBC")]) == []
    assert news_mentions(people["Bill Gates"], [item("Bill Gatesway opens", "BBC")]) == []
    assert news_mentions(people["Stephen Schwarzman"], [item("Stephen Schwarzman gives $1bn", "BBC")])


def test_documentary_llm_choice_must_be_in_shortlist(tmp_path):
    cfg, h = load(), make_history(tmp_path)
    news = [item("Mukesh Ambani expands retail", "Mint"), item("Gautam Adani wins port deal", "BBC")]
    d = dt.date(2026, 12, 31)
    picked = select_topic(cfg, FakeLLM({"choice": 2}), h, d, "documentary", "en", news)
    assert picked.subject in ("Mukesh Ambani", "Gautam Adani")
    bad = select_topic(cfg, FakeLLM({"choice": 99}), h, d, "documentary", "en", news)
    assert bad.subject in ("Mukesh Ambani", "Gautam Adani")
    err = select_topic(cfg, FakeLLM(error=RuntimeError("quota")), h, d, "documentary", "en", news)
    assert err.subject in ("Mukesh Ambani", "Gautam Adani")


def test_documentary_exhausted_list_relaxes_window(tmp_path):
    cfg, h = load(), make_history(tmp_path)
    d = dt.date(2026, 12, 31)
    for i, p in enumerate(load_people(cfg)):
        h.record(d - dt.timedelta(days=100 + i % 200), {"slug": "documentary-" + themes.slugify(p["name"]),
                                                        "subject": p["name"], "published": True})
    t = select_topic(cfg, None, h, d, "documentary", "en", [])
    assert t.subject  # never fails; falls back to the least recently used window


# ---- topic: opportunity ------------------------------------------------------------------------
def solar_news():
    return [item("Solar capacity additions hit record in India", "Mint", "2026-12-30"),
            item("Rooftop solar scheme gets Rs 1 trillion push", "Economic Times", "2026-12-29"),
            item("Solar module prices fall as supply glut grows", "BBC", "2026-12-28"),
            item("Gold rises on rate cut hopes", "CNBC", "2026-12-30"),
            item("Startup funding falls in 2026", "Inc42", "2026-12-30")]


def test_opportunity_fallback_uses_keyword_cluster(tmp_path):
    cfg, h = load(), make_history(tmp_path)
    t = select_topic(cfg, FakeLLM(error=RuntimeError("down")), h, dt.date(2026, 12, 31), "opportunity", "en",
                     solar_news())
    assert t.subject == "Solar and renewable energy"
    assert len(t.news) == 3 and len({n.publisher for n in t.news}) == 3
    assert all("olar" in n.title for n in t.news)
    assert "Mint" in t.reason and t.slug == "opportunity-solar-and-renewable-energy"


def test_opportunity_llm_theme_supported_by_news_is_used(tmp_path):
    cfg, h = load(), make_history(tmp_path)
    answer = {"cluster": None, "theme": "Rooftop solar", "title": "Why rooftop solar pays", "keywords": ["solar"],
              "item_indexes": [0, 1, 2, 3], "reason": "Subsidies are growing."}
    t = select_topic(cfg, FakeLLM(answer), h, dt.date(2026, 12, 31), "opportunity", "en", solar_news())
    assert t.subject == "Rooftop solar" and t.title == "Why rooftop solar pays"
    assert len(t.news) == 3 and "Subsidies are growing." in t.reason  # the gold item is not evidence


def test_opportunity_llm_unsupported_theme_is_rejected(tmp_path):
    cfg, h = load(), make_history(tmp_path)
    for answer in (
        {"cluster": None, "theme": "Underwater farming", "keywords": ["aquaponics"], "item_indexes": [0, 1, 2]},
        {"cluster": None, "theme": "Gold", "keywords": ["gold"], "item_indexes": [3]},  # one item only
        {"cluster": None, "theme": "Solar", "keywords": ["solar"], "item_indexes": [99, 100, 101]},
        {"cluster": None, "theme": "Solar", "keywords": [], "item_indexes": [0, 1, 2]},
        ["not", "a", "dict"],
    ):
        t = select_topic(cfg, FakeLLM(answer), h, dt.date(2026, 12, 31), "opportunity", "en", solar_news())
        assert t.subject == "Solar and renewable energy", answer


def test_opportunity_needs_two_publishers(tmp_path):
    cfg, h = load(), make_history(tmp_path)
    news = [item("Solar plant A opens", "Mint"), item("Solar plant B opens", "Mint"), item("Solar plant C", "Mint")]
    with pytest.raises(RuntimeError):
        select_topic(cfg, None, h, dt.date(2026, 12, 31), "opportunity", "en", news)


def test_opportunity_avoids_recent_theme(tmp_path):
    cfg, h = load(), make_history(tmp_path)
    news = solar_news() + [item("Rate cut hopes lift bond funds", "Mint"), item("Bond yields ease in Asia", "BBC"),
                           item("Central bank signals bond buying", "CNBC")]
    d = dt.date(2026, 12, 31)
    first = select_topic(cfg, None, h, d, "opportunity", "en", news)
    h.record(d - dt.timedelta(days=2), {"slug": first.slug, "subject": first.subject, "published": True})
    second = select_topic(cfg, None, h, d, "opportunity", "en", news)
    assert second.subject != first.subject


# ---- mock mode ---------------------------------------------------------------------------------
@pytest.mark.parametrize("kind", ["documentary", "opportunity"])
@pytest.mark.parametrize("language", ["en", "hi"])
def test_mock_mode_end_to_end_offline(tmp_path, monkeypatch, kind, language):
    import socket

    def no_network(*a, **k):
        raise AssertionError("network used in mock mode")
    monkeypatch.setattr(socket, "create_connection", no_network)
    monkeypatch.setattr(socket.socket, "connect", no_network)
    cfg = load(mock=True)
    news = fetch_news(cfg)
    t = select_topic(cfg, FakeLLM({"theme": "ignored"}), make_history(tmp_path), dt.date(2026, 12, 31), kind,
                     language, news)
    assert (t.kind, t.language) == (kind, language)
    pack = build_pack(cfg, FakeLLM({"concepts": []}), t)
    assert [s.id for s in pack.sources] == ["S%d" % i for i in range(1, len(pack.sources) + 1)]
    assert len(pack.sources) >= cfg.get("research.min_sources", 3)
    assert all(s.url and s.text and s.retrieved for s in pack.sources)
    assert pack.entities
    if kind == "documentary":
        assert t.subject == "Warren Buffett" and t.wikidata_id == "Q47213"
        assert any(d["label"] == "Net worth" and "as of" in d["value"] for d in pack.data_points)
        assert {d["source_id"] for d in pack.data_points} <= {s.id for s in pack.sources}
        assert any(s.kind == "data" for s in pack.sources)
        assert any("Berkshire" in s.title for s in pack.sources)
    else:
        assert len(t.news) >= 3 and len({newsmod.publisher_key(n.publisher) for n in t.news}) >= 2
        assert [s for s in pack.sources if s.kind == "news"]
        assert any(s.kind == "encyclopedia" for s in pack.sources)


def test_mock_mode_is_deterministic(tmp_path):
    cfg = load(mock=True)
    a = select_topic(cfg, None, make_history(tmp_path), dt.date(2026, 12, 31), "opportunity", "en", fetch_news(cfg))
    b = select_topic(cfg, None, make_history(tmp_path), dt.date(2026, 12, 31), "opportunity", "en", fetch_news(cfg))
    assert a.to_dict() == b.to_dict()
    assert a.subject == "AI data centers and computing power"


# ---- pack, with a fake remote client ----------------------------------------------------------
class RemoteLike:
    """Serves fixtures but pretends to be online (page_html and search available)."""
    mock = False

    def __init__(self, pages=None):
        self.inner = FixtureClient(FIX)
        self.pages = pages or {}
        self.fetched = []

    def feed_bytes(self, url):
        raise RuntimeError("search disabled")

    def wikipedia(self, params):
        return self.inner.wikipedia(params)

    def wikidata(self, params):
        return self.inner.wikidata(params)

    def worldbank(self, countries, indicator):
        return [{}, [{"country": {"value": "India"}, "date": "2024", "value": 13.2},
                     {"country": {"value": "World"}, "date": "2024", "value": 16.1}]]

    def page_html(self, url, max_bytes=0):
        self.fetched.append(url)
        return self.pages.get(url)


LONG_PAGE = "<html><body><nav>menu</nav><article>%s</article><footer>foot</footer></body></html>" % "".join(
    "<p>%s</p>" % (("Paragraph %d has plenty of readable words about the topic to pass the length test. " % i) * 3)
    for i in range(12))


def test_documentary_pack_with_news_text_and_paywall_respected():
    cfg = load()
    good = item("Buffett gives away more shares", "BBC", url="https://www.bbc.co.uk/news/x")
    paywalled = item("Buffett letter analysed", "NYT", url="https://www.nytimes.com/2026/12/30/buffett.html",
                     summary="Summary from the feed.")
    t = Topic("documentary", "en", "documentary-warren-buffett", "t", "Warren Buffett", wikipedia_title="Warren Buffett",
              wikidata_id="Q47213", news=[good, paywalled])
    client = RemoteLike({good.url: LONG_PAGE, paywalled.url: LONG_PAGE})
    pack = build_pack(cfg, None, t, client=client)
    assert good.url in client.fetched and paywalled.url not in client.fetched
    texts = {s.url: s for s in pack.sources}
    assert "Paragraph 1" in texts[good.url].text and "menu" not in texts[good.url].text
    assert texts[paywalled.url].text.endswith("Summary from the feed.")
    assert texts[good.url].kind == "news" and texts[good.url].published == "2026-12-30"


def test_opportunity_pack_uses_llm_concepts_and_official_data():
    cfg = load()
    news = [item("Rooftop solar push", "Mint", summary="x " * 30), item("Solar prices fall", "BBC", summary="y " * 30),
            item("Solar jobs rise", "CNBC", summary="z " * 30)]
    t = Topic("opportunity", "en", "opportunity-solar-and-renewable-energy", "t", "Solar and renewable energy",
              news=news)
    llm = FakeLLM({"concepts": [{"name": "Artificial intelligence", "type": "concept",
                                 "wikipedia_title": "Artificial intelligence"},
                                {"name": "Imaginary", "type": "concept", "wikipedia_title": "Not A Real Page"}]})
    pack = build_pack(cfg, llm, t, client=RemoteLike())
    kinds = [s.kind for s in pack.sources]
    assert kinds.count("news") == 3 and "encyclopedia" in kinds and "official" in kinds
    assert not any("Not A Real Page" in s.title for s in pack.sources)
    assert any(d["source_id"] == next(s.id for s in pack.sources if s.kind == "official") for d in pack.data_points)
    assert llm.calls  # the concept question was asked


def test_pack_caps_total_and_per_source_size(monkeypatch):
    from wealthdocs.research import pack as packmod
    monkeypatch.setattr(packmod, "TOTAL_LIMIT", 15000)
    cfg = load()
    t = Topic("documentary", "en", "documentary-warren-buffett", "t", "Warren Buffett",
              wikipedia_title="Warren Buffett", wikidata_id="Q47213")
    pack = build_pack(cfg, None, t, client=RemoteLike())
    assert sum(len(s.text) for s in pack.sources) <= 15000
    assert all(len(s.text) <= packmod.PER_SOURCE_LIMIT for s in pack.sources)
    assert [s.id for s in pack.sources] == ["S%d" % i for i in range(1, len(pack.sources) + 1)]
    assert {d["source_id"] for d in pack.data_points} <= {s.id for s in pack.sources}


# ---- wiki helpers -----------------------------------------------------------------------------
def test_trim_article_keeps_structure_and_drops_boilerplate():
    body = "\n".join("Sentence number %d is here." % i for i in range(300))
    text = "Lead paragraph. " + body + "\n\n== Early life ==\n" + body + "\n\n== Career ==\n" + body + \
           "\n\n== References ==\nref ref\n\n== External links ==\nlinks"
    out = wiki.trim_article(text, 3000)
    assert len(out) <= 3000
    assert "== Early life ==" in out and "== Career ==" in out and "References" not in out
    assert out.startswith("Lead paragraph.")
    short = wiki.trim_article("Intro.\n\n== Life ==\nText here.\n\n== See also ==\nx", 3000)
    assert "See also" not in short and "Text here." in short


def test_wikidata_facts_from_fixture_have_dated_net_worth():
    client = FixtureClient(FIX)
    facts = wiki.fetch_person_facts(client, "Q47213")
    labels = [f["label"] for f in facts["facts"]]
    assert "Date of birth" in labels and "Country of citizenship" in labels
    worth = [f["value"] for f in facts["facts"] if f["label"] == "Net worth"]
    assert worth and all("as of" in w for w in worth) and "billion" in worth[0]
    assert ("Berkshire Hathaway", "Berkshire Hathaway") in facts["related"]["companies"]
    assert wiki.format_time({"time": "+1930-08-30T00:00:00Z", "precision": 11}) == "1930-08-30"
    assert wiki.format_time({"time": "+2019-00-00T00:00:00Z", "precision": 9}) == "2019"


def test_fetch_page_rejects_missing_and_disambiguation():
    class C:
        def wikipedia(self, params):
            return {"query": {"pages": [{"title": "X", "extract": "a list", "pageprops": {"disambiguation": ""}}]}}
    assert wiki.fetch_page(C(), "X") is None
    assert wiki.fetch_page(FixtureClient(FIX), "No Such Page") is None
    assert wiki.fetch_page(FixtureClient(FIX), "Warren Buffett")["qid"] == "Q47213"


# ---- article text -----------------------------------------------------------------------------
def test_readable_text_extracts_article_and_rejects_stubs_and_gated_pages():
    assert "Paragraph 3" in article.readable_text(LONG_PAGE) and "menu" not in article.readable_text(LONG_PAGE)
    assert article.readable_text("<html><body><p>Subscribe to read.</p></body></html>") == ""
    gated = LONG_PAGE.replace("<html>", '<html><script>{"isAccessibleForFree": "False"}</script>')
    assert article.readable_text(gated) == ""
    assert article.is_paywalled("https://www.wsj.com/a") and not article.is_paywalled("https://www.bbc.co.uk/a")
