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
def fake_links_and_categories(params):
    """Answers the extra Wikipedia queries used to find a person's companies."""
    if params.get("prop") == "links":
        return {"query": {"pages": [{"title": params["titles"], "links": [{"title": "Berkshire Hathaway"},
                                                                          {"title": "Omaha, Nebraska"}]}]}}
    if params.get("prop") == "categories":
        cats = {"Berkshire Hathaway": ["Category:Companies listed on the New York Stock Exchange"],
                "Omaha, Nebraska": ["Category:Cities in Nebraska"]}
        return {"query": {"pages": [{"title": t, "categories": [{"title": c} for c in cats.get(t, [])]}
                                    for t in params["titles"].split("|")]}}
    return None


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
        return fake_links_and_categories(params) or self.inner.wikipedia(params)

    def wikidata(self, params):
        return self.inner.wikidata(params)

    def worldbank(self, countries, indicator):
        return [{}, [{"country": {"value": "India"}, "date": "2024", "value": 13.2},
                     {"country": {"value": "World"}, "date": "2024", "value": 16.1}]]

    def page_html(self, url, max_bytes=0):
        self.fetched.append(url)
        return self.pages.get(url)


LONG_PAGE = "<html><body><nav>menu</nav><article>%s</article><footer>foot</footer></body></html>" % "".join(
    "<p>%s</p>" % (("Paragraph %d has plenty of readable words about Warren Buffett to pass the length test. " % i) * 3)
    for i in range(12))


def test_documentary_pack_with_news_text_and_paywall_respected():
    cfg = load()
    good = item("Warren Buffett gives away more shares", "BBC", url="https://www.bbc.co.uk/news/x")
    paywalled = item("Warren Buffett letter analysed", "NYT", url="https://www.nytimes.com/2026/12/30/buffett.html",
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
    news = [item("Rooftop solar push", "Mint", summary="Households install panels as subsidies widen across states, and installers report long waiting lists for rooftop systems in several cities."),
            item("Solar prices fall", "BBC", summary="Module costs dropped sharply this year on oversupply from China, which analysts say will keep prices low through next year."),
            item("Solar jobs rise", "CNBC", summary="Installers report record hiring in the renewable sector as utilities add capacity and training programmes expand quickly.")]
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
    t.news = [item("Warren Buffett reshapes Berkshire portfolio", "BBC", summary="Warren Buffett's company changed its holdings, a filing showed, as investors watched closely for signals about the economy. " * 2)]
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


# ======================================================================================
# Failure drills (all offline)
# ======================================================================================
import base64
import json

import requests

from wealthdocs.research import errors, evidence, net
from wealthdocs.research.pack import _news_source, _Builder


def http_error(status):
    resp = requests.Response()
    resp.status_code = status
    return requests.HTTPError("HTTP %s" % status, response=resp)


class BrokenWiki(RemoteLike):
    def __init__(self, exc, **kw):
        super().__init__(**kw)
        self.exc = exc

    def wikipedia(self, params):
        raise self.exc

    def wikidata(self, params):
        raise self.exc


def buffett_topic(**kw):
    base = dict(kind="documentary", language="en", slug="documentary-warren-buffett", title="t",
                subject="Warren Buffett", wikipedia_title="Warren Buffett", wikidata_id="Q47213")
    base.update(kw)
    return Topic(**base)


@pytest.mark.parametrize("exc", [http_error(429), http_error(503), requests.Timeout("slow"),
                                 requests.ConnectionError("dns")])
def test_wikipedia_outage_raises_sources_down(exc):
    with pytest.raises(errors.SourcesDown):
        build_pack(load(), None, buffett_topic(), client=BrokenWiki(exc))


def test_wikipedia_404_or_missing_page_is_subject_failed():
    with pytest.raises(errors.SubjectFailed):
        build_pack(load(), None, buffett_topic(wikipedia_title="No Such Page", subject="No Such Page",
                                               wikidata_id=""), client=RemoteLike())
    with pytest.raises(errors.SubjectFailed):
        build_pack(load(), None, buffett_topic(), client=BrokenWiki(http_error(404)))


class Scripted(RemoteLike):
    def __init__(self, pages, entities=None):
        super().__init__()
        self.page_map, self.entity_map = pages, entities

    def wikipedia(self, params):
        extra = fake_links_and_categories(params)
        if extra:
            return extra
        out = []
        for t in params["titles"].split("|"):
            if t in self.page_map:
                out.append(self.page_map[t])
            else:
                out.append({"title": t, "missing": True})
        return {"query": {"pages": out}}

    def wikidata(self, params):
        if self.entity_map is None:
            return self.inner.wikidata(params)
        return {"entities": {q: self.entity_map.get(q, {"id": q, "missing": ""}) for q in params["ids"].split("|")}}


def fixture_page(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))["query"]["pages"][0]


def test_disambiguation_page_is_rejected():
    page = dict(fixture_page("wikipedia_Warren_Buffett.json"), title="Warren Buffett", pageprops={"disambiguation": ""})
    client = Scripted({"Warren Buffett": page}, entities={})
    with pytest.raises(errors.SubjectFailed):
        build_pack(load(), None, buffett_topic(wikidata_id=""), client=client)


def test_page_for_a_different_person_is_rejected():
    page = dict(fixture_page("wikipedia_Warren_Buffett.json"))
    page["pageprops"] = {"wikibase_item": "Q999999"}  # another person with a similar name
    with pytest.raises(errors.SubjectFailed):
        build_pack(load(), None, buffett_topic(), client=Scripted({"Warren Buffett": page}))


def test_renamed_page_is_followed_through_wikidata_sitelink():
    page = fixture_page("wikipedia_Warren_Buffett.json")
    news = [item("Warren Buffett donates shares", "BBC", summary="Warren Buffett donated another block of Berkshire shares to family foundations on Tuesday, filings show. " * 2),
            item("Warren Buffett letter reviewed", "Mint", summary="Analysts at three banks reviewed the annual Warren Buffett shareholder letter line by line and flagged cash levels. " * 2)]
    client = Scripted({"Warren Buffett": page, "Berkshire Hathaway": fixture_page("wikipedia_Berkshire_Hathaway.json")})
    pack = build_pack(load(), None, buffett_topic(wikipedia_title="Warren Edward Buffett (old title)", subject="Warren Edward Buffett",
                                                  news=news), client=client)
    assert pack.sources[0].title == "Warren Buffett"


@pytest.mark.parametrize("entity", [
    {"id": "Q47213", "claims": {"P569": [{"mainsnak": {"snaktype": "value", "datavalue": {"value": "not-a-dict"}}}],
                                "P2218": [{"mainsnak": {"snaktype": "value", "datavalue": {"value": {"amount": None}}}},
                                          {"mainsnak": {"snaktype": "somevalue"}}, {"bad": 1}, "junk"],
                                "P108": [{"mainsnak": {"snaktype": "value", "datavalue": {"value": 7}}}],
                                "P19": "not-a-list"}},
    {"id": "Q47213"}, {"id": "Q47213", "claims": None}, {"id": "Q47213", "missing": ""}, {}])
def test_malformed_wikidata_never_crashes(entity):
    class C:
        def wikidata(self, params):
            return {"entities": {"Q47213": entity}}
    facts = wiki.fetch_person_facts(C(), "Q47213")
    assert facts is None or isinstance(facts["facts"], list)


def test_missing_wikidata_degrades_but_needs_enough_sources():
    news = [item("Warren Buffett donates shares", "BBC", summary="Warren Buffett donated another block of Berkshire shares to family foundations on Tuesday, filings show. " * 2),
            item("Warren Buffett letter reviewed", "Mint", summary="Analysts at three banks reviewed the annual Warren Buffett shareholder letter line by line and flagged cash levels. " * 2)]
    client = Scripted({"Warren Buffett": fixture_page("wikipedia_Warren_Buffett.json")}, entities={})
    pack = build_pack(load(), None, buffett_topic(news=news), client=client)
    assert len(pack.sources) == 3 and not pack.data_points
    with pytest.raises(errors.SubjectFailed):  # Wikipedia alone is not enough evidence
        build_pack(load(), None, buffett_topic(), client=client)


def test_all_feeds_down_returns_empty_and_documentary_still_works(tmp_path):
    feeds = tmp_path / "feeds.yaml"
    feeds.write_text(yaml.safe_dump({"feeds": [{"name": "A", "url": "http://a.example/rss"},
                                               {"name": "G", "url": "http://g.example/rss", "aggregator": True}]}))
    cfg = Config({"research": {"feeds_file": "feeds.yaml"}}, root=tmp_path)
    client = FeedClient({"http://a.example/rss": RuntimeError("down"), "http://g.example/rss": http_error(429)})
    newsmod.AGGREGATOR_DELAY = 0
    assert fetch_news(cfg, client=client) == []
    assert newsmod.last_fetch["failed"] == 2 and newsmod.last_fetch["feeds"] == 2
    live = load()
    h = make_history(tmp_path)
    assert select_topic(live, None, h, dt.date(2026, 12, 31), "documentary", "en", []).subject
    with pytest.raises(errors.SourcesDown):
        select_topic(live, None, h, dt.date(2026, 12, 31), "opportunity", "en", [])


def test_google_news_429_does_not_lose_other_feeds(tmp_path):
    feeds = tmp_path / "feeds.yaml"
    feeds.write_text(yaml.safe_dump({"feeds": [
        {"name": "BBC", "publisher": "BBC", "url": "http://bbc.example/rss"},
        {"name": "G1", "url": "http://g1.example/rss", "aggregator": True},
        {"name": "G2", "url": "http://g2.example/rss", "aggregator": True}]}))
    cfg = Config({"research": {"feeds_file": "feeds.yaml", "max_news_age_days": 10 ** 5}}, root=tmp_path)
    client = FeedClient({"http://bbc.example/rss": (FIX / "rss_bbc.xml").read_bytes(),
                         "http://g1.example/rss": http_error(429), "http://g2.example/rss": http_error(429)})
    newsmod.AGGREGATOR_DELAY = 0
    assert len(fetch_news(cfg, client=client, now=dt.datetime(2030, 1, 1, tzinfo=dt.timezone.utc))) == 3
    assert newsmod.last_fetch["failed"] == 2


def test_no_supported_theme_is_notopic(tmp_path):
    news = [item("Gold rises", "BBC"), item("Startup funding falls", "Mint"), item("Rate cut hopes", "CNBC")]
    with pytest.raises(errors.NoTopic):
        select_topic(load(), None, make_history(tmp_path), dt.date(2026, 12, 31), "opportunity", "en", news)


def test_error_types_are_distinct():
    assert issubclass(errors.SubjectFailed, errors.ResearchError)
    assert not issubclass(errors.SourcesDown, errors.SubjectFailed)
    assert not issubclass(errors.NoTopic, errors.SubjectFailed)


# ---- article fetching drills ------------------------------------------------------------------
class FakeResponse:
    def __init__(self, status=200, ctype="text/html; charset=utf-8", body=b"", headers=None):
        self.status_code, self.body = status, body
        self.headers = {"Content-Type": ctype}
        self.headers.update(headers or {})
        self.closed = False

    def raise_for_status(self):
        if self.status_code >= 400:
            raise http_error(self.status_code)

    def iter_content(self, size):
        for i in range(0, len(self.body), size):
            yield self.body[i:i + size]

    def close(self):
        self.closed = True


class FakeSession:
    def __init__(self, responses):
        self.responses = responses

    def get(self, url, **kw):
        value = self.responses[url]
        if isinstance(value, Exception):
            raise value
        return value


def test_pdf_is_not_read_and_huge_pages_are_capped(monkeypatch):
    big = b"<p>" + b"x" * 5_000_000
    sess = FakeSession({"http://a/pdf": FakeResponse(ctype="application/pdf", body=b"%PDF-1.7"),
                        "http://a/big": FakeResponse(body=big)})
    monkeypatch.setattr(net, "session", lambda: sess)
    assert net.fetch_page_bytes("http://a/pdf")[1] == b""
    assert len(net.fetch_page_bytes("http://a/big", max_bytes=200000)[1]) == 200000
    with pytest.raises(requests.HTTPError):
        sess.responses["http://a/404"] = FakeResponse(status=404)
        net.fetch_page_bytes("http://a/404")


def test_wrong_encodings_decode_without_error():
    assert "café" in net.decode_html("<html>café</html>".encode("cp1252"))
    assert "café" in net.decode_html('<meta charset="iso-8859-1">café'.encode("latin-1"))
    assert "é" in net.decode_html("é".encode("utf-8"), "utf-8")
    assert isinstance(net.decode_html(b"\xff\xfe\x00bad", "no-such-charset"), str)


def test_robots_unreachable_or_forbidden_means_do_not_fetch(monkeypatch):
    net._robots_cache.clear()
    sess = FakeSession({"http://down.example/robots.txt": requests.ConnectionError("x"),
                        "http://err.example/robots.txt": FakeResponse(status=503, ctype="text/plain"),
                        "http://none.example/robots.txt": FakeResponse(status=404, ctype="text/plain")})
    for r in sess.responses.values():
        if isinstance(r, FakeResponse):
            r.text = ""
    monkeypatch.setattr(net, "session", lambda: sess)
    assert not net.robots_allowed("http://down.example/a")
    assert not net.robots_allowed("http://err.example/a")
    assert net.robots_allowed("http://none.example/a")  # no robots.txt = no restrictions
    net._robots_cache.clear()


class PageClient:
    def __init__(self, page):
        self.page = page

    def page_html(self, url, max_bytes=0):
        if isinstance(self.page, Exception):
            raise self.page
        return self.page


@pytest.mark.parametrize("page", [
    None, requests.ReadTimeout("slow"), http_error(500),
    "<html><body><h1>404 Not Found</h1><p>The page you requested could not be found.</p></body></html>",
    "<html><body><p>Subscribe to keep reading this premium article.</p></body></html>",
    "\x00\x01 binary \ufffd\ufffd garbage",
])
def test_bad_article_fetches_fall_back_to_the_rss_summary(page):
    b = _Builder("2026-12-31")
    it = item("Warren Buffett sells stock", "BBC", url="https://www.bbc.co.uk/x",
              summary="Warren Buffett's firm sold shares, filings show, in a move watched by investors.")
    _news_source(PageClient(page), b, it, True, ["Warren Buffett"])
    assert len(b.sources) == 1 and b.sources[0].text.endswith("watched by investors.")


def test_junk_lines_removed_from_articles():
    junk = ("<article><p>We use cookies to improve your experience. Accept all cookies.</p><p>Subscribe to our "
            "newsletter</p>" + "".join("<p>Real reporting sentence number %d about the company and its owner "
                                       "and what happened next in the market today.</p>" % i for i in range(12)) +
            "<p>Copyright 2026 All rights reserved</p></article>")
    text = article.readable_text("<html><body>%s</body></html>" % junk)
    assert "cookies" not in text and "newsletter" not in text and "Copyright" not in text and "Real reporting" in text


def test_article_published_date_extracted():
    page = '<html><head><meta property="article:published_time" content="2026-12-28T09:00:00Z"></head></html>'
    assert article.published_date(page) == "2026-12-28"
    assert article.published_date('<script>{"datePublished":"2026-11-02T10:00:00+05:30"}</script>') == "2026-11-02"
    assert article.published_date("<html></html>") == ""


# ---- evidence quality ---------------------------------------------------------------------------
def test_news_about_a_similar_name_is_not_attached():
    t = buffett_topic(news=[
        item("Warren Buffett exits a bank stake", "BBC", summary="Filings show Warren Buffett trimmed holdings " * 3),
        item("Jimmy Buffett estate settles", "CNN", summary="The singer Jimmy Buffett left an estate " * 3),
        item("Warren Buffet fan club meets", "Mint", summary="A tribute event " * 5)])
    pack = build_pack(load(), None, t, client=RemoteLike())
    titles = [s.title for s in pack.sources]
    assert "Warren Buffett exits a bank stake" in titles
    assert "Jimmy Buffett estate settles" not in titles and "Warren Buffet fan club meets" not in titles


def test_article_that_never_mentions_the_subject_uses_summary_only():
    other = LONG_PAGE.replace("Warren Buffett", "Someone Else")
    it = item("Warren Buffett letter", "BBC", url="https://www.bbc.co.uk/n",
              summary="Warren Buffett wrote a letter to shareholders, according to the filing.")
    b = _Builder("2026-12-31")
    _news_source(PageClient(other), b, it, True, ["Warren Buffett"])
    assert "Someone Else" not in b.sources[0].text


def test_syndicated_copies_and_foreign_text_are_dropped():
    b = _Builder("2026-12-31")
    story = "Reserve Bank governor said rates would stay on hold while inflation stays high this quarter, officials said."
    b.add("RBI holds rates steady as inflation stays high", "http://a/1", "Mint", "news", story)
    b.add("RBI holds rates steady as inflation stays high - Reuters", "http://b/2", "Yahoo", "news", story + " Extra.")
    b.add("RBI keeps repo rate unchanged amid high inflation", "http://c/3", "BBC", "news", story)
    b.add("भारतीय रिज़र्व बैंक ने दरें स्थिर रखीं", "http://d/4", "Dainik", "news", "भारतीय रिज़र्व बैंक ने आज दरें स्थिर रखने का फैसला किया " * 3)
    assert [s.url for s in b.sources] == ["http://a/1"]
    assert evidence.is_english("Plain English text about markets and the economy today in the city.")
    assert not evidence.is_english("भारतीय रिज़र्व बैंक ने आज दरें स्थिर रखने का फैसला किया")


def test_allegation_news_is_labelled_unproven_with_source_and_date():
    b = _Builder("2026-12-31")
    it = item("Regulator probes Warren Buffett deal over fraud allegations", "BBC", "2026-12-29",
              summary="Warren Buffett denies the allegations, the regulator said in a statement released on Monday.")
    _news_source(PageClient(None), b, it, False, ["Warren Buffett"])
    text = b.sources[0].text
    assert text.startswith("NOTE: this report concerns allegations") and "BBC" in text and "2026-12-29" in text
    assert b.sources[0].published == "2026-12-29"
    plain = item("Warren Buffett buys energy stake", "BBC", "2026-12-29", summary="He bought it today, filings show.")
    assert not evidence.is_allegation(plain.title, plain.summary)


def test_person_in_news_only_for_allegations_is_not_a_timely_pick(tmp_path):
    cfg, h = load(), make_history(tmp_path)
    scandal = [item("Gautam Adani faces fraud allegations, probe widens", "BBC"),
               item("Gautam Adani accused in new lawsuit", "Mint")]
    t = select_topic(cfg, None, h, dt.date(2026, 12, 31), "documentary", "en", scandal)
    assert "Gautam" not in t.reason or "not in today's headlines" in t.reason
    mixed = scandal + [item("Gautam Adani opens new solar plant", "CNBC")]
    t2 = select_topic(cfg, None, h, dt.date(2026, 12, 31), "documentary", "en", mixed)
    assert t2.subject == "Gautam Adani" and "ALLEGATION" in t2.reason


def test_ambiguous_names_need_business_context():
    people = {p["name"]: p for p in load_people(load())}
    news = [item("Michael Jordan scores 40 in classic replay", "ESPN"),
            item("Michael Jordan sells Hornets stake in billionaire deal", "BBC")]
    hits = news_mentions(people["Michael Jordan"], news)
    assert [n.publisher for n in hits] == ["BBC"]


def test_google_news_links_decoded_only_when_embedded():
    url = base64.urlsafe_b64encode(b"\x08\x13\"\x47https://www.bbc.com/news/business-1\xd2\x01\x00").decode().rstrip("=")
    assert newsmod.resolve_google_link("https://news.google.com/rss/articles/%s?oc=5" % url) == \
        "https://www.bbc.com/news/business-1"
    opaque = "https://news.google.com/rss/articles/CBMi2AFBVV95cUxQ?oc=5"
    assert newsmod.resolve_google_link(opaque) == opaque
    assert newsmod.resolve_google_link("https://example.com/a") == "https://example.com/a"


def test_encyclopedia_sources_have_no_published_date():
    pack = build_pack(load(mock=True), None, buffett_topic())
    assert all(s.published == "" for s in pack.sources if s.kind in ("encyclopedia", "data"))
    assert all(s.retrieved for s in pack.sources)


def test_stub_news_sources_are_capped():
    b = _Builder("2026-12-31")
    for i in range(6):
        b.add("Headline %d about solar energy storage " % i + "x%d" % i, "http://h/%d" % i, "P%d" % i, "news",
              "Headline %d about solar energy storage x%d" % (i, i))
    b.add("Long report on solar storage", "http://l/1", "Reuters", "news", "Solar storage report. " * 12)
    b.add("Wiki A", "http://w/a", "Wikipedia", "encyclopedia", "a" * 500)
    b.add("Wiki B", "http://w/b", "Wikipedia", "encyclopedia", "b" * 500)
    pack = b.finish(Topic("opportunity", "en", "s", "t", "s"), 3)
    assert len([s for s in pack.sources if s.kind == "news" and len(s.text) < 120]) == 2


# ---- variety ----------------------------------------------------------------------------------
def test_near_synonym_themes_are_treated_as_recent():
    assert themes.is_recent_theme("ai-data-centers", "AI data centers and computing power",
                                  ["opportunity-data-centre-boom"])
    assert themes.is_recent_theme("", "Data centre power demand", ["AI data centers and computing power"])
    assert not themes.is_recent_theme("solar-renewables", "Solar and renewable energy",
                                      ["AI data centers and computing power", "documentary-ratan-tata"])


def test_llm_theme_that_repeats_a_recent_one_is_replaced(tmp_path):
    cfg, h = load(), make_history(tmp_path)
    d = dt.date(2026, 12, 31)
    h.record(d - dt.timedelta(days=1), {"slug": "opportunity-solar-power-boom", "subject": "Solar power boom",
                                        "published": True})
    news = solar_news() + [item("Bond yields ease in Asia", "BBC"), item("Central bank signals bond buying", "CNBC"),
                           item("Rate cut hopes lift bond funds", "Mint")]
    answer = {"cluster": None, "theme": "Rooftop solar", "keywords": ["solar"], "item_indexes": [0, 1, 2]}
    t = select_topic(cfg, FakeLLM(answer), h, d, "opportunity", "en", news)
    assert "solar" not in t.subject.lower()


def test_people_list_is_large_unique_and_has_many_indian_entries():
    people = load_people(load())
    assert len(people) >= 400
    assert len({p["wikidata"] for p in people}) == len(people)
    assert len({p["name"] for p in people}) == len(people)
    assert sum(p["region"] == "india" for p in people) >= 80


def test_solar_industries_the_explosives_maker_is_not_a_solar_story():
    rx = [t for t in themes.THEMES if t[0] == "solar-renewables"][0][2]
    assert not re.search(rx, "solar industries wins defence export orders", re.I)
    assert re.search(rx, "rooftop solar plan set for a push", re.I)


def test_rank_items_prefers_headline_hits_publisher_links_and_spreads_publishers():
    from wealthdocs.research.topic import rank_items
    google = NewsItem("Solar jobs rise", "https://news.google.com/rss/articles/abc", "Mint", "2026-12-31T00:00:00+00:00")
    items = [google] + [item("Solar plant %d opens" % i, "Mint", "2026-12-2%d" % i, summary="s " * 80) for i in range(5)] + \
            [item("Markets mixed", "BBC", "2026-12-31", summary="Solar mentioned only in passing " * 5),
             item("Solar prices fall", "BBC", "2026-12-20", summary="short")]
    out = rank_items(items, ["solar"])
    assert sum(1 for n in out if n.publisher == "Mint") <= 2
    assert out[0].title.startswith("Solar") and "Solar prices fall" in [n.title for n in out]
    assert out.index(google) > 0 if google in out else True


def test_company_discovery_skips_places_teams_and_unrelated_topics():
    class C:
        def wikipedia(self, params):
            if params.get("prop") == "links":
                return {"query": {"pages": [{"title": "P", "links": [{"title": t} for t in
                        ("Acme Corp", "Springfield", "AI boom", "Forbes", "Mumbai Indians")]}]}}
            cats = {"Acme Corp": ["Category:Conglomerate companies of India"], "Springfield": ["Category:Cities in Ohio"],
                    "AI boom": ["Category:2020s in technology"], "Forbes": ["Category:American business magazines"],
                    "Mumbai Indians": ["Category:Indian Premier League franchises"], "Wikidata Co": ["Category:Companies listed on NYSE"]}
            return {"query": {"pages": [{"title": t, "categories": [{"title": c} for c in cats.get(t, [])]}
                                        for t in params["titles"].split("|")]}}
    lead = "P founded Acme Corp in Springfield during the AI boom and was profiled by Forbes. Owns Mumbai Indians."
    assert wiki.lead_companies(C(), "P", lead, ["Wikidata Co"]) == ["Acme Corp", "Wikidata Co"]


# ---- documentary news must be about the subject (first GitHub dry run: Megaspeed) -------------------
def test_primary_subject_rule():
    v, co = ["Jensen Huang"], ["Nvidia"]
    assert evidence.is_primary_subject("Nvidia boss Jensen Huang flew to China with Trump", v, co)
    assert evidence.is_primary_subject("Nvidia unveils new chip at CES", v, co)  # company as subject
    assert not evidence.is_primary_subject("Singapore becomes first country to charge Megaspeed in Nvidia chip case", v, co)
    assert not evidence.is_primary_subject("Altman, Musk, Zuckerberg and Jensen Huang to testify to Congress", v, co)
    assert not evidence.is_primary_subject("Chip smuggling ring busted; Nvidia says it was unaware", v, co)
    assert not evidence.is_primary_subject("Gold rallies again", v, co)


def test_documentary_pack_keeps_only_primary_recent_news_with_labels_and_cap():
    cfg = load()
    news = [item("Warren Buffett trims bank stake %d" % i, "Pub%d" % i, "2026-12-3%d" % (i % 2),
                 summary=("Warren Buffett's firm cut its holding number %d, a filing showed on Monday, reflecting a "
                          "change in strategy at the company this quarter." % i) * 2) for i in range(5)]
    news.append(item("Court charges Acme Ltd over export fraud, Berkshire Hathaway named as client", "BBC",
                     summary="Acme Ltd was charged on Tuesday; Berkshire Hathaway and Warren Buffett are mentioned only as customers " * 2))
    news.append(item("Fraud allegations hit Warren Buffett deal partner", "CNN", "2026-12-30",
                     summary="Warren Buffett is named in a complaint " * 3))
    pack = build_pack(cfg, None, buffett_topic(news=news), client=RemoteLike())
    n = [s for s in pack.sources if s.kind == "news"]
    assert 1 <= len(n) <= 3
    assert all(s.text.startswith("RECENT DEVELOPMENT (published 2026-12-3") for s in n)
    assert not any("Acme" in s.title for s in n)
    assert all(s.publisher in s.text.split(":", 1)[0] for s in n)


def test_allegation_stays_labelled_inside_recent_development():
    cfg = load()
    news = [item("Warren Buffett faces fraud allegations over deal", "BBC", "2026-12-30",
                 summary="A regulator alleged the deal broke rules, and Warren Buffett denied wrongdoing in a statement released late on Tuesday.")]
    pack = build_pack(cfg, None, buffett_topic(news=news), client=RemoteLike())
    text = [s for s in pack.sources if s.kind == "news"][0].text
    assert text.startswith("RECENT DEVELOPMENT (published 2026-12-30, BBC): NOTE: this report concerns allegations")


# ---- section-aware trimming ---------------------------------------------------------------------------
def _article(sections):
    parts = ["Lead sentence. " * 80]
    for name, size in sections:
        parts.append("== %s ==\n%s" % (name, ("Sentence about %s. " % name.lower()) * size))
    return "\n\n".join(parts)


def test_trim_keeps_late_setback_sections_in_long_articles():
    names = ["Early life", "Education", "Career", "Founding", "Growth", "Acquisitions", "Expansion", "Products",
             "Leadership style", "Dismissal and return", "Controversies", "Legal issues", "Financial crisis",
             "Philanthropy", "Personal life", "Awards and honors", "In popular culture", "Death", "Legacy",
             "Net worth", "Later years", "Setbacks and failures"]
    text = _article([(n, 90) for n in names])
    out = wiki.trim_article(text, 12000)
    assert len(out) <= 12000
    for must in ("Early life", "Founding", "Dismissal and return", "Controversies", "Legal issues", "Financial crisis",
                 "Setbacks and failures", "Later years"):
        assert "== %s ==" % must in out, must
    assert "In popular culture" not in out and "Awards and honors" not in out
    # important sections get more room than personal-life trivia
    assert out.count("Sentence about controversies.") > out.count("Sentence about personal life.")


def test_trim_gives_every_kept_section_text_and_short_articles_pass_through():
    names = ["Section %d" % i for i in range(60)]
    out = wiki.trim_article(_article([(n, 40) for n in names]), 12000)
    assert len(out) <= 12000 and all("== %s ==" % n in out for n in names[:60]) is True or out.count("==") >= 100
    short = "Lead.\n\n== Early life ==\nBorn here.\n\n== Career ==\nDid things."
    assert wiki.trim_article(short, 12000) == short


# ---- independence of the evidence -----------------------------------------------------------------------
def test_wikimedia_only_pack_is_rejected_even_with_enough_entries():
    client = Scripted({"Warren Buffett": fixture_page("wikipedia_Warren_Buffett.json"),
                       "Berkshire Hathaway": fixture_page("wikipedia_Berkshire_Hathaway.json")})
    # Wikipedia + Wikidata + company page = 3 entries but one ecosystem
    with pytest.raises(errors.SubjectFailed, match="independent"):
        build_pack(load(), None, buffett_topic(), client=client)


def test_headline_only_news_is_not_independent_reporting():
    b = _Builder("2026-12-31")
    b.add("Wiki", "http://w/a", "Wikipedia", "encyclopedia", "a" * 500)
    b.add("Data", "https://www.wikidata.org/wiki/Q1", "Wikidata", "data", "Date of birth: 1930-01-01\nCountry: US")
    b.add("Wiki2", "http://w/b", "Wikipedia", "encyclopedia", "b" * 500)
    b.add("Headline", "http://n/1", "BBC", "news", "Short headline only")
    with pytest.raises(errors.SubjectFailed):
        b.finish(Topic("documentary", "en", "s", "t", "S"), 3, 2)


def test_two_news_publishers_and_wikipedia_pass_and_one_publisher_with_wiki_passes():
    b = _Builder("2026-12-31")
    b.add("Wiki", "http://w/a", "Wikipedia", "encyclopedia", "a" * 500)
    b.add("Data", "https://www.wikidata.org/wiki/Q1", "Wikidata", "data", "Date of birth: 1930-01-01\nCountry: US")
    b.add("Report", "http://n/1", "BBC", "news", "A substantial report about the subject. " * 6)
    assert len(b.finish(Topic("documentary", "en", "s", "t", "S"), 3, 2).sources) == 3


class SearchClient(RemoteLike):
    """Google search answers only for the 60-day window (person not in the last days' headlines)."""
    def feed_bytes(self, url):
        self.searches = getattr(self, "searches", []) + [url]
        if "when%3A60d" in url:
            return (FIX / "rss_google.xml").read_bytes().replace(b"startup", b"Warren Buffett")
        return b"<rss><channel></channel></rss>"


def test_person_not_in_headlines_gets_independent_news_from_wider_search(monkeypatch):
    monkeypatch.setattr(newsmod, "AGGREGATOR_DELAY", 0)
    client = SearchClient()
    cfg = load()
    cfg.data["research"]["max_news_age_days"] = 10 ** 5  # fixture feed items are old; window logic is under test
    items = newsmod.search_news(cfg, "Warren Buffett", client=client, days=60,
                                now=dt.datetime(2030, 1, 1, tzinfo=dt.timezone.utc))
    assert any("when%3A60d" in u for u in client.searches) and isinstance(items, list)


def test_search_failure_counts_as_outage_when_evidence_is_missing(monkeypatch):
    monkeypatch.setattr(newsmod, "AGGREGATOR_DELAY", 0)

    class Down(RemoteLike):
        def feed_bytes(self, url):
            raise http_error(429)
    with pytest.raises(errors.SourcesDown):
        build_pack(load(), None, buffett_topic(), client=Down())


def test_mock_documentary_has_independent_fixture_news():
    pack = build_pack(load(mock=True), None, buffett_topic())
    assert {s.publisher for s in pack.sources if s.kind == "news"}
    assert any(s.text.startswith("RECENT DEVELOPMENT") for s in pack.sources)
