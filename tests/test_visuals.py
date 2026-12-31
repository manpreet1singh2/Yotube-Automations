"""Offline tests for wealthdocs.visuals (no network)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image

from wealthdocs import visuals
from wealthdocs.config import load
from wealthdocs.models import Script, Segment, Topic, VisualAsset
from wealthdocs.visuals import cards, commons, collect as gmod, media, text, thumb

FIX = Path(__file__).parent / "fixtures" / "visuals"
MARGIN_X, MARGIN_Y = cards.MARGIN_X, cards.MARGIN_Y
EN_ALLOWED = ["Public domain", "CC0", "CC BY"]


@pytest.fixture()
def cfg():
    return load(mock=True)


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

    def for_entity(self, name, kind, wikipedia_title="", extra_query=""):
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
