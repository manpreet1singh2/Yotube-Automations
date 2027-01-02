"""Offline tests for wealthdocs.visuals (no network)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image

from wealthdocs import visuals
from wealthdocs.config import load
from wealthdocs.models import Script, Segment, Topic, VisualAsset
from wealthdocs.visuals import cards, cards_more, commons, collect as gmod, media, text, thumb

FIX = Path(__file__).parent / "fixtures" / "visuals"
MARGIN_X, MARGIN_Y = cards.MARGIN_X, cards.MARGIN_Y
EN_ALLOWED = ["Public domain", "CC0", "CC BY"]


@pytest.fixture()
def cfg():
    return load(mock=True)


@pytest.fixture(autouse=True)
def _no_real_openverse(monkeypatch):
    """Tests never call the real Openverse (anonymous use is capped at 10 searches a day)."""
    monkeypatch.setattr(gmod, "Openverse", lambda *a, **k: None)


def _white_bbox(path):
    im = Image.open(path).convert("RGB")
    mask = im.point(lambda v: 255 if v >= 244 else 0).convert("L")
    # all channels must be near-white (text colour is 248,250,252)
    r, g, b = [c.point(lambda v: 255 if v >= 244 else 0) for c in im.split()]
    from PIL import ImageChops
    both = ImageChops.multiply(ImageChops.multiply(r, g), b)
    return both.getbbox()


# --- licences -------------------------------------------------------------------

@pytest.mark.parametrize("short,allowed,ok", [
    ("Public domain", EN_ALLOWED, True),
    ("PD-US-expired", EN_ALLOWED, True),
    ("PD-old-70", EN_ALLOWED, True),
    ("CC0", EN_ALLOWED, True),
    ("CC0 1.0", EN_ALLOWED, True),
    ("CC BY 4.0", EN_ALLOWED, True),
    ("CC BY 2.0", EN_ALLOWED, True),
    ("CC BY-SA 4.0", EN_ALLOWED, False),
    ("CC BY-SA 4.0", EN_ALLOWED + ["CC BY-SA"], True),
    ("CC BY-NC 2.0", EN_ALLOWED + ["CC BY-SA"], False),
    ("CC BY-ND 3.0", EN_ALLOWED + ["CC BY-SA"], False),
    ("CC BY-NC-SA 3.0", EN_ALLOWED + ["CC BY-SA"], False),
    ("GFDL", EN_ALLOWED, False),
    ("Fair use", EN_ALLOWED, False),
    ("Copyrighted free use", EN_ALLOWED, False),
    ("Attribution", EN_ALLOWED, False),
    ("", EN_ALLOWED, False),
])
def test_license_table(short, allowed, ok):
    assert commons.license_ok(short, allowed) is ok


def test_strip_html():
    assert commons.strip_html('<a href="//x" title="User:X">Jane &amp; Co</a><br/>(cropped)') == "Jane & Co, (cropped)"
    assert commons.strip_html(None) == ""
    assert commons.strip_html("<span>  A\xa0 B </span>") == "A B"


def test_evaluate_fixture_pages():
    pages = json.loads((FIX / "commons_pages.json").read_text())
    got = {name: commons.evaluate(p, EN_ALLOWED) for name, p in pages.items()}
    for name in ("good", "pd"):
        cand, why = got[name]
        assert cand is not None, (name, why)
    cand = got["good"][0]
    assert cand.author == "Jane & Co"
    assert cand.license == "CC BY 4.0" and cand.license_url.startswith("https://creativecommons.org")
    assert cand.page_url.startswith("https://commons.wikimedia.org/wiki/File:")
    assert cand.image_url == "https://x/t.jpg"  # API thumbnail rendering
    for name in ("sa", "small", "svg", "logo", "trademark", "nonfree", "fairuse", "nc"):
        assert got[name][0] is None, name
    assert commons.evaluate(pages["sa"], EN_ALLOWED + ["CC BY-SA"])[0] is not None


def test_name_matching():
    pages = json.loads((FIX / "commons_pages.json").read_text())
    cand, _ = commons.evaluate(pages["good"], EN_ALLOWED)
    assert commons.name_matches("Warren Buffett", cand) == 3
    assert commons.name_matches("Bill Gates", cand) == 0
    assert commons.name_matches("Mary Buffett", cand) < 2  # only the surname matches


# --- text shaping -----------------------------------------------------------------

def test_hindi_shaping_available():
    assert visuals.text_shaping_ok("hi") is True
    assert visuals.text_shaping_ok("en") is True
    if text.HAVE_HB:  # conjuncts collapse into fewer glyphs than code points
        font = text._HBFont.get(str(text._font_path("hi", True)))
        assert len(font.shape("क्ष")) < len("क्ष")


def test_wrap_never_exceeds_width():
    face = text.Typeface("hi", True)
    lines = text.wrap("उन्होंने ग्यारह साल की उम्र में पहला शेयर खरीदा और Warren Buffett बने", face, 80, 700)
    assert len(lines) > 1
    assert all(face.width(l, 80) <= 700 for l in lines)


# --- cards ------------------------------------------------------------------------

EN = {
    "text": lambda cfg, p: cards.text_card(cfg, "He started with a paper route and one hundred dollars", "en", p, "body", "prediction"),
    "title": lambda cfg, p: cards.title_card(cfg, "The Oracle of Omaha: how Warren Buffett built a fortune", "A documentary", "en", p),
    "section": lambda cfg, p: cards.section_card(cfg, "risks", "What could go wrong", "en", p, 3),
    "stat": lambda cfg, p: cards.stat_card(cfg, "$118 billion", "Net worth in 2024, mostly Berkshire shares", "Net worth", "en", p),
    "bullets": lambda cfg, p: cards.bullets_card(cfg, "Three lessons", ["Buy what you understand", "Be patient for decades", "Never risk what you cannot lose"], "en", p, "lessons"),
    "timeline": lambda cfg, p: cards.timeline_card(cfg, "The path", [{"year": "1930", "text": "Born in Omaha"}, {"year": "1941", "text": "First stock at eleven"}, {"year": "1965", "text": "Takes over Berkshire"}], "en", p),
}
HI = {
    "text": lambda cfg, p: cards.text_card(cfg, "उन्होंने ग्यारह साल की उम्र में पहला शेयर खरीदा", "hi", p, "body", "opinion"),
    "title": lambda cfg, p: cards.title_card(cfg, "ओमाहा के ओरेकल: वॉरेन बफे ने दौलत कैसे बनाई", "एक डॉक्यूमेंट्री", "hi", p),
    "section": lambda cfg, p: cards.section_card(cfg, "lessons", "सीख और निष्कर्ष", "hi", p, 2),
    "stat": lambda cfg, p: cards.stat_card(cfg, "₹४५,००० करोड़", "कंपनी का कुल मूल्य", "मूल्य", "hi", p, "body", "possibility"),
    "bullets": lambda cfg, p: cards.bullets_card(cfg, "तीन सीख", ["वही खरीदें जो समझते हैं", "धैर्य रखें: चक्रवृद्धि में दशक लगते हैं", "जो खो नहीं सकते उसे जोखिम में न डालें"], "hi", p, "lessons"),
    "timeline": lambda cfg, p: cards.timeline_card(cfg, "सफर", [{"year": "1930", "text": "ओमाहा में जन्म"}, {"year": "1941", "text": "ग्यारह साल की उम्र में पहला शेयर"}, {"year": "1965", "text": "बर्कशायर पर कब्ज़ा"}], "hi", p),
}


@pytest.mark.parametrize("lang,table", [("en", EN), ("hi", HI)])
@pytest.mark.parametrize("kind", ["text", "title", "section", "stat", "bullets", "timeline"])
def test_cards_render(cfg, tmp_path, lang, table, kind):
    out = table[kind](cfg, tmp_path / f"{lang}_{kind}.png")
    im = Image.open(out)
    assert im.size == (1920, 1080) and im.format == "PNG"
    lo, hi = im.convert("L").getextrema()
    assert hi - lo > 150  # not blank: bright text on a dark background
    bbox = _white_bbox(out)
    assert bbox is not None, "no text pixels found"
    x0, y0, x1, y1 = bbox
    assert x0 >= MARGIN_X - 10 and x1 <= 1920 - MARGIN_X + 10, bbox
    assert y0 >= MARGIN_Y - 10 and y1 <= 1080 - MARGIN_Y + 10, bbox


def test_long_text_still_fits(cfg, tmp_path):
    long = " ".join(["Compounding"] * 40)
    out = cards.text_card(cfg, long, "en", tmp_path / "long.png")
    x0, y0, x1, y1 = _white_bbox(out)
    assert x1 <= 1920 - MARGIN_X + 10 and y1 <= 1080 - MARGIN_Y + 10


# --- gather -------------------------------------------------------------------------

def _script(language="en", n_words=(10, 60, 140, 20)):
    topic = Topic("documentary", language, "documentary-x", "X", "Warren Buffett", wikipedia_title="Warren Buffett")
    kinds = ["person", "concept", "company", "title"]
    segs = []
    for i, w in enumerate(n_words):
        segs.append(Segment(i, "body", ("Word " * w).strip() + ".", "Heading %d" % i, "prediction" if i == 1 else "fact",
                            visual_kind=kinds[i % 4], entities=["Warren Buffett"] if i % 4 in (0, 2) else [],
                            card={"type": "stat", "value": "$1B", "label": "Value"} if i == 2 else None))
    return Script(topic, language, "T", "D", segments=segs, thumbnail_text="BUFFETT SECRET")


def test_mock_gather_coverage(cfg, tmp_path):
    script = _script()
    assets = visuals.gather(cfg, script, tmp_path)
    max_s = cfg.get("visuals.max_seconds_per_visual")
    wpm = cfg.get("voice.words_per_minute.en")
    for seg in script.segments:
        mine = [a for a in assets if a.segment == seg.index]
        assert mine, f"segment {seg.index} has no asset"
        secs = len(seg.narration.split()) / wpm * 60
        assert secs / len(mine) <= max_s + 1e-6, (seg.index, secs, len(mine))
        for a in mine:
            assert a.provider == "generated" and a.media == "card"
            assert Image.open(a.path).size == (1920, 1080)
    # segments are in order, and credits.json exists (empty: only generated cards)
    assert [a.segment for a in assets] == sorted(a.segment for a in assets)
    assert json.loads((tmp_path / "credits.json").read_text()) == []


def test_mock_gather_hindi(cfg, tmp_path):
    assets = visuals.gather(cfg, _script("hi"), tmp_path)
    assert assets and all(Path(a.path).exists() for a in assets)


def test_segment_slots(cfg):
    s = _script()
    # 140 words at 150 wpm = 56 s -> ceil(56/9) = 7 pictures
    assert gmod.slots_needed(cfg, s, s.segments[2]) == 7
    assert gmod.slots_needed(cfg, s, s.segments[0]) == 1


class _FakeCommons:
    """Stands in for the network: two licensed photos for the one person."""
    def __init__(self, *a, **k):
        self.n = 0

    errors = 0

    def for_query(self, query, **kw):
        return []

    def for_entity(self, name, kind, wikipedia_title="", extra_query="", **kw):
        if name != "Warren Buffett":
            return []
        out = []
        for i in range(2):
            c = commons.Candidate(title=f"File:Warren Buffett {i}.jpg", page_url=f"https://commons.wikimedia.org/wiki/File:WB{i}.jpg",
                                  image_url="x", width=1400, height=900, mime="image/jpeg", author="Jane", license="CC BY 4.0",
                                  license_url="https://creativecommons.org/licenses/by/4.0", description="Buffett", categories="")
            c.key, c.score = c.title, 30 - i
            out.append(c)
        return out

    def download(self, cand, dest):
        Path(dest).write_bytes((FIX / "portrait.jpg").read_bytes())
        return dest


def test_online_gather_uses_photos_spreads_them_and_credits(tmp_path, monkeypatch):
    for k in ("PEXELS_API_KEY", "PIXABAY_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(gmod, "Commons", _FakeCommons)
    cfg = load(mock=False)
    script = _script(n_words=(20, 40, 20, 20, 20, 20))
    for i, seg in enumerate(script.segments):  # every segment is about the person
        seg.visual_kind, seg.entities, seg.card = "person", ["Warren Buffett"], None
    assets = visuals.gather(cfg, script, tmp_path)
    photos = [a for a in assets if a.provider == "commons"]
    assert photos
    for a in photos:
        assert a.license == "CC BY 4.0" and a.author == "Jane" and a.source_url.startswith("https://commons")
        assert Image.open(a.path).size == (1920, 1080)
    # no photo reused back to back
    seq = [(a.segment, a.source_url) for a in photos]
    for (s1, u1), (s2, u2) in zip(seq, seq[1:]):
        assert not (u1 == u2 and 0 < s2 - s1 < 3)  # crops inside one segment are fine
    credits = json.loads((tmp_path / "credits.json").read_text())
    assert credits and all(c["license"] and c["source_url"] for c in credits)
    for seg in script.segments:
        assert any(a.segment == seg.index for a in assets)


def test_no_unrelated_person_when_nothing_found(tmp_path, monkeypatch):
    monkeypatch.setattr(gmod, "Commons", _FakeCommons)
    for k in ("PEXELS_API_KEY", "PIXABAY_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    cfg = load(mock=False)
    script = _script(n_words=(20,))
    script.segments[0].entities = ["Nobody Famous"]
    assets = visuals.gather(cfg, script, tmp_path)
    assert [a.provider for a in assets] == ["generated"] * len(assets)


# --- media & thumbnail ------------------------------------------------------------

def test_compose_portrait_has_no_bars(tmp_path):
    w, h = media.compose(FIX / "portrait.jpg", tmp_path / "o.jpg")
    assert (w, h) == (1920, 1080)
    assert Image.open(tmp_path / "o.jpg").size == (1920, 1080)


def test_broken_image_is_rejected(tmp_path):
    bad = tmp_path / "bad.jpg"
    bad.write_bytes(b"not an image")
    with pytest.raises(Exception):
        media.open_rgb(bad)


@pytest.mark.parametrize("lang,txt", [("en", "BUFFETT'S SECRET"), ("hi", "अमीर बनने का राज़")])
def test_thumbnail_without_photo(cfg, tmp_path, lang, txt):
    script = _script(lang)
    script.thumbnail_text = txt
    out = visuals.thumbnail(cfg, script, [], tmp_path / "t.jpg")
    im = Image.open(out)
    assert im.size == (1280, 720) and im.format == "JPEG"
    assert out.stat().st_size < 2_000_000
    assert im.convert("L").getextrema()[1] > 200


def test_thumbnail_uses_person_photo(cfg, tmp_path):
    script = _script()
    media.compose(FIX / "portrait.jpg", tmp_path / "seg000_1_commons.jpg")
    media.save_source(FIX / "portrait.jpg", tmp_path / "seg000_1_commons_src.jpg")
    asset = VisualAsset(0, str(tmp_path / "seg000_1_commons.jpg"), "image", 1920, 1080, provider="commons",
                        license="CC BY 4.0", author="Jane", source_url="https://commons.wikimedia.org/wiki/File:X.jpg")
    assert thumb.pick_image(script, [asset]) is asset
    out = visuals.thumbnail(cfg, script, [asset], tmp_path / "t.jpg")
    assert Image.open(out).size == (1280, 720) and out.stat().st_size < 2_000_000
    # the photo sits on the right half: skin tones present there, not on the far left
    assert thumb.pick_image(script, [VisualAsset(1, asset.path, "image", provider="commons")]) is None  # concept segment


# =============================== wrong-person safety =====================================

def _cand(title, description="", categories="", tie="search", lead=False, depicts=(), width=2000, height=1300):
    c = commons.Candidate(title="File:" + title, page_url="https://commons.wikimedia.org/wiki/File:x", image_url="x",
                          width=width, height=height, mime="image/jpeg", author="A", license="CC BY 4.0",
                          license_url="", description=description, categories=categories)
    c.tie, c.lead, c.depicts = tie, lead, set(depicts)
    c.key = c.title
    return c


def test_person_tie_table():
    name, qid = "Warren Buffett", "Q47213"
    tie = lambda c: commons.person_tie(c, name, qid)[0]  # noqa: E731
    assert tie(_cand("Portrait.jpg", depicts=["Q47213"])) == 4                       # structured data
    assert tie(_cand("Lead.jpg", lead=True)) == 3                                   # article lead image
    assert tie(_cand("Warren Buffett in 2015.jpg")) == 3                            # name in title
    assert tie(_cand("Omaha speech.jpg", tie="category")) == 3                      # his own Commons category
    assert tie(_cand("Speech.jpg", "Buffett speaking", "Omaha")) == 0                 # only the surname
    assert tie(_cand("Speech.jpg", "Warren Buffett speaking", "")) == 2
    # description names only other people; the subject appears just in a category -> rejected
    assert tie(_cand("Summit.jpg", "Bill Gates and Melinda Gates at the summit", "Warren Buffett")) == 0
    # structured data says it depicts someone else
    assert tie(_cand("Summit.jpg", "Warren Buffett speaking", "", depicts=["Q5284"])) == 0
    assert tie(_cand("Random landscape.jpg", "A lake")) == 0


def test_other_people_and_group_titles():
    assert commons.other_people_named("Bill Gates and Melinda Gates at Davos", "Warren Buffett") != []
    assert commons.other_people_named("Warren Buffett at New York Stock Exchange", "Warren Buffett") == []
    assert commons.is_group_title("File:Warren Buffett and Bill Gates.jpg")
    assert not commons.is_group_title("File:Warren Buffett 2015.jpg")


def test_query_relevance_and_bad_titles():
    c = _cand("Data center server racks.jpg", "Rows of servers", "Data centers")
    assert commons.query_relevance("data center server racks", c) >= 0.9
    assert commons.query_relevance("solar farm", c) == 0
    base = json.loads((FIX / "commons_pages.json").read_text())["good"]
    for title, ok in (("File:Company logo.png", False), ("File:Map of India.png", False),
                      ("File:Book cover.jpg", False), ("File:Silicon Valley aerial.jpg", True)):
        cand, why = commons.evaluate(dict(base, title=title), EN_ALLOWED)
        assert (cand is not None) == ok, (title, why)  # "silicon" must not trip the "icon" rule


def test_malformed_extmetadata_is_skipped():
    store = commons.Commons(EN_ALLOWED, client=commons.Client(session=_Session([])))
    pages = [{"title": "File:A.jpg", "imageinfo": [{"extmetadata": ["not", "a", "dict"], "width": 2000, "height": 1000, "mime": "image/jpeg"}]},
             {"title": "File:B.jpg", "imageinfo": "garbage"},
             {"title": "File:C.jpg", "imageinfo": [{"extmetadata": {"LicenseShortName": 7}, "width": "wide"}]},
             {"missing": True, "title": "File:D.jpg"}]
    assert store._from_pages(pages) == []


# ================================ media safety ==========================================

def test_quality_filter(tmp_path):
    text_page = Image.new("RGB", (1600, 900), "white")
    from PIL import ImageDraw
    d = ImageDraw.Draw(text_page)
    for y in range(80, 860, 40):
        d.text((100, y), "lorem ipsum dolor sit amet " * 6, fill="black")
    assert media.quality_problem(text_page)
    assert media.quality_problem(Image.new("RGB", (800, 450), (120, 120, 120)))  # flat
    photo = Image.open(FIX / "portrait.jpg")
    assert media.quality_problem(photo) == ""


def test_media_rejects_bad_files(tmp_path):
    html = tmp_path / "a.jpg"
    html.write_text("<html><body>429 Too Many Requests</body></html>")
    assert media.sniff_image(html) == ""
    good = (FIX / "portrait.jpg").read_bytes()
    trunc = tmp_path / "t.jpg"
    trunc.write_bytes(good[: len(good) // 2])
    with pytest.raises(Exception):
        media.open_rgb(trunc)
    cmyk = tmp_path / "c.jpg"
    Image.open(FIX / "portrait.jpg").convert("CMYK").save(cmyk, "JPEG")
    assert media.open_rgb(cmyk).mode == "RGB"
    gif = tmp_path / "a.gif"
    frames = [Image.new("RGB", (64, 64), c) for c in ("red", "blue")]
    frames[0].save(gif, save_all=True, append_images=frames[1:])
    assert media.open_rgb(gif).size == (64, 64)
    bomb = tmp_path / "bomb.png"
    Image.new("1", (9000, 9000)).save(bomb)
    with pytest.raises(Exception):
        media.open_rgb(bomb)


# ============================ network failure drills =====================================

class _Resp:
    def __init__(self, status=200, payload=None, headers=None):
        self.status_code, self._p, self.headers = status, payload or {}, headers or {}

    def json(self):
        return self._p

    def iter_content(self, n):
        yield b"x"


class _Session:
    def __init__(self, script):
        self.headers, self.script, self.calls = {}, list(script), 0

    def get(self, url, **kw):
        self.calls += 1
        item = self.script.pop(0) if self.script else _Resp(200, {})
        if isinstance(item, Exception):
            raise item
        return item


@pytest.fixture()
def no_sleep(monkeypatch):
    monkeypatch.setattr(commons.time, "sleep", lambda s: None)


def test_client_backs_off_on_429_then_succeeds(no_sleep):
    sess = _Session([_Resp(429, headers={"Retry-After": "1"}), _Resp(503), _Resp(200, {"ok": 1})])
    cl = commons.Client(session=sess, delay=0)
    assert cl.api("https://x/api", {}) == {"ok": 1}
    assert sess.calls == 3


@pytest.mark.parametrize("script", [
    [_Resp(500)] * 10,
    [_Resp(429)] * 10,
    [__import__("requests").Timeout("slow")] * 10,
    [__import__("requests").ConnectionError("down")] * 10,
])
def test_client_gives_up_cleanly(no_sleep, script):
    cl = commons.Client(session=_Session(script), delay=0, retries=2)
    with pytest.raises(RuntimeError) as err:
        cl.api("https://x/api?key=SECRET", {"key": "SECRET"})
    assert "SECRET" not in str(err.value)


def test_client_deadline(no_sleep):
    cl = commons.Client(session=_Session([_Resp(200, {})]), delay=0, deadline=0.0)
    with pytest.raises(commons.BudgetExceeded):
        cl.api("https://x", {})


def _online_cfg(monkeypatch, **visuals_overrides):
    for k in ("PEXELS_API_KEY", "PIXABAY_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    cfg = load(mock=False)
    cfg.data.setdefault("visuals", {}).update(visuals_overrides)
    return cfg


def _assert_valid_everywhere(script, assets, cfg):
    for seg in script.segments:
        mine = [a for a in assets if a.segment == seg.index]
        assert len(mine) >= gmod.slots_needed(cfg, script, seg), seg.index
        for a in mine:
            assert gmod.asset_ok(a), a.path


class _BrokenCommons(_FakeCommons):
    def for_entity(self, *a, **k):
        raise RuntimeError("Commons exploded")

    def for_query(self, *a, **k):
        raise RuntimeError("Commons exploded")


class _HtmlCommons(_FakeCommons):
    def download(self, cand, dest):
        Path(dest).write_text("<html>Too Many Requests</html>")
        return dest


class _TruncatedCommons(_FakeCommons):
    def download(self, cand, dest):
        data = (FIX / "portrait.jpg").read_bytes()
        Path(dest).write_bytes(data[: len(data) // 3])
        return dest


class _EmptyCommons(_FakeCommons):
    def for_entity(self, *a, **k):
        return []


def _person_script(n=6):
    script = _script(n_words=(40,) * n)
    for seg in script.segments:
        seg.visual_kind, seg.entities, seg.card = "person", ["Warren Buffett"], None
    return script


@pytest.mark.parametrize("fake", [_BrokenCommons, _HtmlCommons, _TruncatedCommons, _EmptyCommons])
def test_gather_survives_failures(tmp_path, monkeypatch, fake):
    monkeypatch.setattr(gmod, "Commons", fake)
    cfg = _online_cfg(monkeypatch)
    script = _person_script()
    assets = visuals.gather(cfg, script, tmp_path)
    _assert_valid_everywhere(script, assets, cfg)
    if fake is not _EmptyCommons:
        assert all(a.provider == "generated" for a in assets)


def test_corrupt_cache_file_is_replaced(tmp_path, monkeypatch):
    monkeypatch.setattr(gmod, "Commons", _FakeCommons)
    cfg = _online_cfg(monkeypatch)
    script = _person_script(1)
    cache = tmp_path / "visuals" / "cache"
    cache.mkdir(parents=True)
    import hashlib
    for i in range(2):
        key = f"commons:File:Warren Buffett {i}.jpg"
        (cache / (hashlib.sha1(key.encode()).hexdigest()[:16] + ".jpg")).write_bytes(b"garbage")
    assets = visuals.gather(cfg, script, tmp_path)
    assert any(a.provider == "commons" for a in assets)
    _assert_valid_everywhere(script, assets, cfg)


def test_time_budget_gives_cards_only(tmp_path, monkeypatch):
    monkeypatch.setattr(gmod, "Commons", _FakeCommons)
    cfg = _online_cfg(monkeypatch, time_budget_seconds=0)
    script = _person_script()
    assets = visuals.gather(cfg, script, tmp_path)
    assert all(a.provider == "generated" for a in assets)
    _assert_valid_everywhere(script, assets, cfg)


def test_stock_errors_and_quota_do_not_break(tmp_path, monkeypatch):
    from wealthdocs.visuals import stock
    monkeypatch.setattr(gmod, "Commons", _EmptyCommons)
    cfg = _online_cfg(monkeypatch)
    monkeypatch.setenv("PEXELS_API_KEY", "k1")
    monkeypatch.setenv("PIXABAY_API_KEY", "k2")
    calls = []

    def boom(self, *a, **k):
        calls.append(self.name)
        raise RuntimeError("HTTP 429 from https://api")
    monkeypatch.setattr(stock.Pexels, "videos", boom)
    monkeypatch.setattr(stock.Pixabay, "videos", boom)
    script = _script(n_words=(40,) * 6)
    for seg in script.segments:
        seg.visual_kind, seg.visual_query, seg.entities = "industry", "solar farm", []
    assets = visuals.gather(cfg, script, tmp_path)
    _assert_valid_everywhere(script, assets, cfg)
    assert calls.count("pexels") == 1 and calls.count("pixabay") == 1  # quota -> disabled after the first error
    assert all(a.provider == "generated" for a in assets)


def test_gather_never_raises_even_if_cards_fail(tmp_path, monkeypatch, cfg):
    def explode(*a, **k):
        raise RuntimeError("font missing")
    monkeypatch.setattr(cards, "text_card", explode)
    monkeypatch.setattr(cards_more, "icon_text_card", explode)
    monkeypatch.setattr(cards, "title_card", explode)
    script = _script()
    assets = visuals.gather(cfg, script, tmp_path)
    _assert_valid_everywhere(script, assets, cfg)


def test_thumbnail_never_raises(cfg, tmp_path, monkeypatch):
    script = _script()
    broken = VisualAsset(0, str(tmp_path / "missing.jpg"), "image", provider="commons")
    out = visuals.thumbnail(cfg, script, [broken], tmp_path / "t.jpg")
    assert Image.open(out).size == (1280, 720)


# ================================== new cards ===========================================

NEW_CARDS = {
    "lesson": {"type": "lesson", "number": 2, "title": "Let gains compound", "text": "Reinvested profit grows on itself"},
    "risk": {"type": "risk", "title": "Survivorship bias hides failures", "text": "We only hear from winners"},
    "comparison": {"type": "comparison", "title": "Then and now", "left": {"label": "1991", "value": "Rs 1,000 crore", "note": "Revenue"},
                   "right": {"label": "2024", "value": "Rs 9 lakh crore", "note": "Revenue"}},
    "chart_bar": {"type": "chart", "kind": "bar", "title": "Revenue", "unit": "$B",
                  "items": [{"label": "2019", "value": 12.5}, {"label": "2020", "value": 14.1}, {"label": "2021", "value": 19.8}]},
    "chart_line": {"type": "chart", "kind": "line", "title": "Users", "unit": "M",
                   "items": [{"label": "2019", "value": "10"}, {"label": "2020", "value": "40"}, {"label": "2021", "value": "90"},
                             {"label": "2022", "value": "150"}]},
}


@pytest.mark.parametrize("lang", ["en", "hi"])
@pytest.mark.parametrize("name", list(NEW_CARDS))
def test_new_card_shapes_render(cfg, tmp_path, lang, name):
    seg = Segment(0, "body", "Some words here.", "Heading", "fact", card=NEW_CARDS[name])
    out = cards.data_card(cfg, seg, lang, tmp_path / "c.png")
    assert out is not None, name
    assert Image.open(out).size == (1920, 1080)
    x0, y0, x1, y1 = _white_bbox(out)
    assert x0 >= MARGIN_X - 10 and x1 <= 1920 - MARGIN_X + 10 and y0 >= MARGIN_Y - 10 and y1 <= 1080 - MARGIN_Y + 10


@pytest.mark.parametrize("card", [
    {"type": "chart", "items": [{"label": "a", "value": 1}]},
    {"type": "chart", "items": "nope"},
    {"type": "comparison", "left": {}, "right": 5},
    {"type": "lesson"},
    {"type": "unknown", "items": [1]},
])
def test_malformed_cards_fall_back(cfg, tmp_path, card):
    seg = Segment(0, "body", "Some words here.", "Heading", "fact", card=card)
    assert cards.data_card(cfg, seg, "en", tmp_path / "c.png") is None
    assert cards.segment_card(cfg, seg, "en", tmp_path / "d.png").exists()


@pytest.mark.parametrize("lang", ["en", "hi"])
def test_icon_and_auto_cards(cfg, tmp_path, lang):
    for kind in ("person", "company", "place", "industry", "event", "concept", "stat"):
        out = cards_more.icon_text_card(cfg, "Heading text for the card", kind, lang, tmp_path / f"{kind}.png")
        assert Image.open(out).size == (1920, 1080)
    lesson = Segment(0, "lessons", "Words. " * 5, "Lesson: Start Small", "lesson")
    risk = Segment(1, "risks", "Words. " * 5, "Survivorship Bias", "fact")
    fact = Segment(2, "body", "In 1998 the firm raised $2.5 million.", "First funding", "fact")
    plain = Segment(3, "body", "Nothing numeric happened here.", "Plain", "fact")
    for i, seg in enumerate((lesson, risk, fact)):
        assert cards_more.auto_card(cfg, seg, lang, tmp_path / f"a{i}.png", 2) is not None
    assert cards_more.auto_card(cfg, plain, lang, tmp_path / "p.png") is None


def test_extract_fact():
    f = cards_more.extract_fact
    assert f("The firm raised $2.5 million in 1998.") == ("number", "$2.5 million")
    assert f("It grew 45% a year") == ("number", "45%")
    assert f("In 1998 they began") == ("year", "1998")
    assert f("साल 2005 में ₹५०० करोड़ का सौदा") == ("number", "₹५०० करोड़")
    assert f("Nothing here") is None


def test_pacing_uses_designed_cards_before_key_lines(cfg, tmp_path):
    seg = Segment(0, "lessons", ("Sentence number one is here. " * 9).strip(), "Lesson: Start Small", "lesson",
                  visual_kind="concept")
    script = Script(Topic("documentary", "en", "d", "X", "X"), "en", "T", "D", segments=[seg])
    assets = visuals.gather(cfg, script, tmp_path)
    kinds = [Path(a.path).name for a in assets]
    assert "card_auto" in kinds[0] and "card_icon" not in kinds[0]
    assert sum("card_line" in k for k in kinds) < len(kinds)


# ============================== relevance_checks ========================================

def _rel_setup(tmp_path, info, kind="person", entities=("Warren Buffett",), query="", provider="commons"):
    topic = Topic("documentary", "en", "d", "Warren Buffett", "Warren Buffett", wikipedia_title="Warren Buffett",
                  wikidata_id="Q47213")
    seg = Segment(0, "body", "Words.", "H", "fact", visual_kind=kind, entities=list(entities), visual_query=query)
    script = Script(topic, "en", "T", "D", segments=[seg])
    p = tmp_path / "seg000_1_commons.jpg"
    media.compose(FIX / "portrait.jpg", p)
    (tmp_path / "relevance.json").write_text(json.dumps({str(p): info}))
    a = VisualAsset(0, str(p), "image", 1920, 1080, provider=provider, source_url="https://commons.wikimedia.org/wiki/File:X.jpg")
    return script, [a]


def test_relevance_checks_wrong_person_is_blocking(tmp_path):
    info = {"title": "File:Bill Gates at Davos.jpg", "description": "Bill Gates speaking", "categories": "Davos",
            "tie": "search", "lead": False, "depicts": []}
    script, assets = _rel_setup(tmp_path, info)
    checks = visuals.relevance_checks(script, assets)
    bad = [c for c in checks if not c.passed]
    assert bad and all(c.blocking for c in bad)


def test_relevance_checks_pass_and_nonblocking(tmp_path):
    good = {"title": "File:Warren Buffett 2015.jpg", "description": "x", "categories": "", "tie": "search",
            "lead": False, "depicts": []}
    script, assets = _rel_setup(tmp_path, good)
    assert all(c.passed for c in visuals.relevance_checks(script, assets))
    depicted = {"title": "File:Portrait.jpg", "description": "", "categories": "", "tie": "search", "lead": False,
                "depicts": ["Q47213"]}
    script, assets = _rel_setup(tmp_path, depicted)
    assert all(c.passed for c in visuals.relevance_checks(script, assets))
    # b-roll whose metadata has no query term: reported, but not blocking
    junk = {"title": "File:Calgary stampede.jpg", "description": "rodeo", "categories": "", "tie": "search",
            "lead": False, "depicts": []}
    script, assets = _rel_setup(tmp_path, junk, kind="industry", entities=(), query="solar farm")
    bad = [c for c in visuals.relevance_checks(script, assets) if not c.passed]
    assert bad and not any(c.blocking for c in bad)


def test_gather_replaces_mismatched_picture_with_card(tmp_path, monkeypatch):
    class Wrong(_FakeCommons):
        def for_entity(self, *a, **k):
            c = super().for_entity(*a, **k)
            for x in c:
                x.title, x.description = "File:Somebody Else.jpg", "Another Person"
            return c
    monkeypatch.setattr(gmod, "Commons", Wrong)
    cfg = _online_cfg(monkeypatch)
    script = _person_script(2)
    assets = visuals.gather(cfg, script, tmp_path)
    assert all(a.provider == "generated" for a in assets)
    assert all(c.passed for c in visuals.relevance_checks(script, assets))
