"""Offline tests for the Openverse provider, Commons video clips, pacing with motion and the failure drills."""
from __future__ import annotations

import copy
import json
import shutil
import time
from pathlib import Path

import pytest
from PIL import Image

from wealthdocs import visuals
from wealthdocs.config import load
from wealthdocs.models import Script, Segment, Topic, VisualAsset
from wealthdocs.visuals import collect as gmod, commons, media, openverse, relevance

FIX = Path(__file__).parent / "fixtures" / "visuals"
ALLOWED = ["Public domain", "CC0", "CC BY"]
OV = json.loads((FIX / "openverse_results.json").read_text())
VID = json.loads((FIX / "commons_video_pages.json").read_text())


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr(time, "sleep", lambda s: None)
    for k in ("PEXELS_API_KEY", "PIXABAY_API_KEY", "OPENVERSE_CLIENT_ID", "OPENVERSE_CLIENT_SECRET"):
        monkeypatch.delenv(k, raising=False)


# --- Openverse: evaluation ---------------------------------------------------------------------

def _res(**kw):
    r = copy.deepcopy(OV["wordpress"][0])
    r.update(kw)
    return r


def test_openverse_accepts_wordpress_cc0_and_records_attribution():
    cand, why = openverse.evaluate(_res(), ALLOWED)
    assert cand is not None, why
    assert cand.provider == "openverse" and cand.media == "image"
    assert cand.license.startswith("CC0") and cand.license_url.startswith("https://creativecommons.org")
    assert cand.author == "Topher" and cand.page_url.startswith("https://wordpress.org/photos/")
    assert cand.width >= 1600 and cand.key.startswith("ov:")


@pytest.mark.parametrize("patch,needle", [
    ({"license": "by-nc", "license_version": "4.0"}, "not allowed"),
    ({"license": "by-sa", "license_version": "4.0"}, "not allowed"),
    ({"license": "by-nd", "license_version": "4.0"}, "not allowed"),
    ({"mature": True}, "sensitive"),
    ({"unstable__sensitivity": ["sensitive_text"]}, "sensitive"),
    ({"category": "illustration"}, "photograph"),
    ({"width": 1200, "height": 800, "url": "https://x.example/a.jpg"}, "too small"),
    ({"width": 1200, "height": 1800}, "too small"),
    ({"width": 2400, "height": 2400}, "landscape"),
    ({"title": "Company logo on a wall"}, "logo"),
    ({"title": "Solar panels shutterstock preview"}, "watermark"),
    ({"license": "by", "license_version": "2.0", "creator": ""}, "creator"),
    ({"url": "http://insecure.example/a.jpg"}, "url"),
    ({"url": "https://x.example/a.svg"}, "jpeg"),
    ({"title": ""}, "title"),
])
def test_openverse_rejections(patch, needle):
    cand, why = openverse.evaluate(_res(**patch), ALLOWED)
    assert cand is None and needle in why, why


def test_openverse_cc_by_needs_allowed_list_and_real_pixel_size_from_url():
    by = _res(license="by", license_version="4.0", creator="Jane")
    assert openverse.evaluate(by, ALLOWED)[0].license == "CC BY 4.0"
    assert openverse.evaluate(by, ["CC0"])[0] is None
    # the file name says the served image is smaller than the index claims
    small = _res(url="https://pd.w.org/2025/08/abc-1024x576.jpeg", width=4000, height=2250)
    assert "too small" in openverse.evaluate(small, ALLOWED)[1]


def test_openverse_flickr_sized_and_rawpixel_samples_are_refused():
    assert openverse.evaluate(OV["flickr_like"][0], ALLOWED)[0] is None  # 1024 px
    assert openverse.evaluate(OV["rawpixel"][0], ALLOWED)[0] is None  # square crop


def test_openverse_machine_tags_do_not_count_for_relevance():
    r = _res(title="A quiet street at dusk", tags=[{"name": "solar", "accuracy": 0.98, "unstable__provider": "clarifai"},
                                                      {"name": "panel", "accuracy": 0.97, "unstable__provider": "clarifai"}])
    cand, _ = openverse.evaluate(r, ALLOWED)
    assert "solar" not in cand.categories
    assert commons.query_relevance("solar panel", cand) < 0.99


# --- Openverse: client behaviour ------------------------------------------------------------------

class _Resp:
    def __init__(self, status=200, payload=None, headers=None, text=None):
        self.status_code, self._p, self.headers, self._t = status, payload, headers or {}, text

    def json(self):
        if self._t is not None:
            raise ValueError("not json")
        return self._p

    def iter_content(self, n):
        yield b""


class _FakeClient:
    """Stands in for commons.Client: queued (status|exception|payload) answers."""
    def __init__(self, answers):
        self.answers, self.calls, self.session = list(answers), [], None

    def request(self, url, params=None, stream=False, headers=None):
        self.calls.append((url, params, headers))
        a = self.answers.pop(0) if self.answers else _Resp(200, {"results": []})
        if isinstance(a, Exception):
            raise a
        return a


def _ov(answers, **kw):
    return openverse.Openverse(ALLOWED, _FakeClient(answers), **kw)


def _page(*results, left="9"):
    return _Resp(200, {"results": list(results)}, {"x-ratelimit-available-anon_search": left})


def test_openverse_query_filters_and_parameters():
    o = _ov([_page(*OV["wordpress"])])
    got = o.for_query("solar panel array")
    assert got and all("solar" in c.description.lower() for c in got)
    url, params, headers = o.client.calls[0]
    assert url.endswith("/images/") and params["license"] == "pdm,cc0,by" or set(params["license"].split(",")) == {"pdm", "cc0", "by"}
    assert "wikimedia" not in params["source"] and "flickr" not in params["source"]
    assert params["mature"] == "false" and "aspect_ratio" not in params and headers == {}
    # strict: a photo of sunflowers must not satisfy "solar panel array" unless every word is there
    assert all(commons.query_relevance("solar panel array", c) >= 0.99 for c in got)


@pytest.mark.parametrize("answer", [RuntimeError("request failed (HTTP 429): x"), RuntimeError("HTTP 401 from x"),
                                   RuntimeError("HTTP 403 from x")])
def test_openverse_429_and_auth_errors_disable_silently(answer):
    o = _ov([answer])
    assert o.for_query("solar panel array") == []
    assert o.disabled and not o.alive
    assert o.for_query("wind turbine farm") == [] and len(o.client.calls) == 1


def test_openverse_repeated_errors_disable_and_malformed_json_is_tolerated():
    o = _ov([_Resp(200, text="<html>nope</html>"), _Resp(200, {"oops": 1}), RuntimeError("request failed (Timeout)")])
    for q in ("solar panel array", "wind turbine farm", "power plant chimney"):
        assert o.for_query(q) == []
    assert not o.alive


def test_openverse_zero_results_and_garbage_entries():
    o = _ov([_page()])
    assert o.for_query("solar panel array") == []
    o = _ov([_page(None, "x", 5, {"license": None}, {"title": ["bad"]})])
    assert o.for_query("solar panel array") == []


def test_openverse_anonymous_query_cap_and_header_limit(tmp_path):
    o = _ov([_page(), _page(), _page()], max_queries=40, anon_max_queries=2)
    for q in ("solar panel array", "wind turbine farm", "power plant chimney"):
        o.for_query(q)
    assert len(o.client.calls) == 2  # anonymous cap
    o = _ov([_page(left="0")])
    o.for_query("solar panel array")
    assert o.disabled  # the daily anonymous limit is used up


def test_openverse_disk_cache_saves_requests(tmp_path):
    o = _ov([_page(*OV["wordpress"])], cache_dir=tmp_path)
    first = o.for_query("solar panel array")
    o2 = _ov([], cache_dir=tmp_path)
    assert [c.key for c in o2.for_query("solar panel array")] == [c.key for c in first]
    assert not o2.client.calls


# --- Commons video: evaluation ---------------------------------------------------------------------

def _vpage(**vi):
    page = copy.deepcopy(VID["good"])
    page["videoinfo"][0].update(vi)
    return page


def test_video_fixture_is_accepted_with_1080p_derivative():
    cand, why = commons.evaluate_video(VID["good"], ALLOWED)
    assert cand is not None, why
    assert cand.media == "video" and cand.provider == "commons" and cand.key.startswith("video:")
    assert cand.extra["derivative"] == "1080p.vp9.webm" and cand.width == 1920
    assert cand.license == "CC0" and cand.page_url.startswith("https://commons.wikimedia.org/")
    assert 25 < cand.duration < 35


def test_video_small_budget_falls_back_to_720p_or_nothing():
    page = _vpage()
    page["videoinfo"][0]["derivatives"].append({"src": "https://x/720.webm", "type": 'video/webm; codecs="vp9"',
                                                "transcodekey": "720p.vp9.webm", "width": 1280, "height": 720,
                                                "bandwidth": 1_000_000})
    cand, _ = commons.evaluate_video(page, ALLOWED, max_bytes=2_000_000)
    assert cand is not None and cand.extra["derivative"] == "720p.vp9.webm"
    cand, why = commons.evaluate_video(VID["good"], ALLOWED, max_bytes=100_000)
    assert cand is None and "derivative" in why


@pytest.mark.parametrize("patch,needle", [
    ({"duration": 2.5}, "too short"),
    ({"width": 640, "height": 360}, "720p"),
    ({"width": 1080, "height": 1920}, "720p"),
    ({"mime": "image/gif"}, "mime"),
])
def test_video_rejections_by_technical_data(patch, needle):
    cand, why = commons.evaluate_video(_vpage(**patch), ALLOWED)
    assert cand is None and needle in why, why


def test_video_rejections_by_metadata():
    for meta_key, value, needle in [("LicenseShortName", "CC BY-SA 4.0", "not allowed"),
                                    ("LicenseShortName", "CC BY-NC 2.0", "not allowed"),
                                    ("NonFree", "true", "non-free"),
                                    ("Restrictions", "trademarked", "trademark"),
                                    ("ImageDescription", "Screen recording of the dashboard", "screen recording"),
                                    ("ImageDescription", "Slideshow of the plant", "slideshow"),
                                    ("ImageDescription", "Lecture on solar power", "lecture"),
                                    ("ImageDescription", "CEO speaks at the plant", "ceo"),
                                    ("Categories", "Videos of people speaking|Solar", "category"),
                                    ("Categories", "Videos with hardcoded subtitles", "category"),
                                    ("Categories", "Computer animations", "category")]:
        page = copy.deepcopy(VID["good"])
        page["videoinfo"][0]["extmetadata"][meta_key] = {"value": value}
        cand, why = commons.evaluate_video(page, ALLOWED)
        assert cand is None and needle in why.lower(), (meta_key, value, why)
    mpd_only = _vpage(derivatives=[{"src": "x", "type": "application/dash+xml", "transcodekey": "a.mpd", "width": 1920,
                                    "height": 1080, "bandwidth": -1}], size=900_000_000)
    assert commons.evaluate_video(mpd_only, ALLOWED)[0] is None


def test_search_video_survives_malformed_pages():
    class C(commons.Commons):
        def _pages(self, params):
            return [VID["good"], {"title": "File:x.webm", "videoinfo": "garbage"}, {"missing": True}, None and {}, {"title": 3}]
    c = C(ALLOWED, client=None)
    got = c.search_video("solar")
    assert len(got) == 1


def test_for_video_strict_relevance_and_variants():
    class C(commons.Commons):
        def _pages(self, params):
            return [VID["good"]]
    c = C(ALLOWED, client=None)
    assert c.for_video("agrivoltaics solar plant")
    assert c.for_video("modern agrivoltaics plant")  # the leading adjective is dropped on the second try
    assert c.for_video("stock exchange trading floor") == []  # no query word in the metadata


# --- media helpers -------------------------------------------------------------------------------------

def test_is_video_sniffing(tmp_path):
    ok = tmp_path / "a.webm"
    ok.write_bytes(b"\x1a\x45\xdf\xa3" + b"\0" * 30_000)
    assert media.is_video(ok)
    (tmp_path / "b.ogv").write_bytes(b"OggS" + b"\0" * 30_000)
    assert media.is_video(tmp_path / "b.ogv")
    (tmp_path / "c.webm").write_bytes(b"<html>429 Too Many Requests</html>" * 2000)
    assert not media.is_video(tmp_path / "c.webm")
    (tmp_path / "d.webm").write_bytes(b"\x1a\x45\xdf\xa3")
    assert not media.is_video(tmp_path / "d.webm")  # far too small
    assert not media.is_video(tmp_path / "missing.webm")


def _make_clip(path: Path, seconds: float = 6.0) -> bool:
    try:
        from wealthdocs.video import tools
        tools.run(["-y", "-f", "lavfi", "-i", "testsrc=size=1280x720:rate=10", "-t", "%.1f" % seconds, "-c:v", "libvpx",
                   "-b:v", "150k", "-deadline", "realtime", "-cpu-used", "8", str(path)], timeout=120)
        return path.exists()
    except Exception:
        return False


@pytest.fixture(scope="module")
def real_clip(tmp_path_factory):
    p = tmp_path_factory.mktemp("clip") / "src.webm"
    if not _make_clip(p):
        pytest.skip("ffmpeg/libvpx not available")
    return p


def test_cut_clip_handles_complete_truncated_and_broken_files(real_clip, tmp_path):
    out = tmp_path / "a.webm"
    info = gmod._cut_clip(real_clip, out, 4.0, complete=True)
    assert info and info["width"] == 1280 and 3.5 <= info["duration"] <= 4.6
    assert gmod.asset_ok(VisualAsset(0, str(out), "video"))
    data = real_clip.read_bytes()
    cut = tmp_path / "cut.webm"
    cut.write_bytes(data[: int(len(data) * 0.7)])  # download stopped half way
    out2 = tmp_path / "b.webm"
    info2 = gmod._cut_clip(cut, out2, 12.0, complete=False)
    assert info2 is None or info2["duration"] >= 3.5
    junk = tmp_path / "junk.webm"
    junk.write_bytes(b"\x1a\x45\xdf\xa3" + b"\xff" * 40_000)
    assert gmod._cut_clip(junk, tmp_path / "c.webm", 4.0, complete=True) is None
    assert not (tmp_path / "c.webm").exists()


# --- gather with the new providers (fakes) ---------------------------------------------------------------------

def _cand(title, media_kind="image", provider="commons", key=None, desc="", width=2400, height=1400, duration=0.0):
    c = commons.Candidate(title="File:" + title, page_url="https://example.org/" + title.replace(" ", "_"),
                          image_url="x", width=width, height=height, mime="image/jpeg", author="Jane",
                          license="CC BY 4.0", license_url="https://creativecommons.org/licenses/by/4.0",
                          description=desc or title, categories="", provider=provider, media=media_kind, duration=duration)
    c.key = key or ("%s:%s" % (provider, title))
    c.score = 20
    c.extra.update({"derivative": "1080p.vp9.webm", "bandwidth": 5_000_000})
    return c


class FakeCommons:
    errors = 0
    video_payload = "ok"  # ok | html | truncated | oversize | empty | boom

    def __init__(self, *a, **k):
        self.video_calls = 0

    def for_entity(self, *a, **k):
        return []

    def for_query(self, query, **kw):
        return []

    def for_video(self, query, **kw):
        self.video_calls += 1
        mode = type(self).video_payload
        if mode == "boom":
            raise RuntimeError("Commons exploded")
        if mode == "empty":
            return []
        return [_cand("%s footage %d.webm" % (query, i), "video", key="video:%s %d" % (query, i), desc=query,
                      duration=20.0)
                for i in range(3)]

    def download_video(self, cand, dest, max_bytes=0):
        mode = type(self).video_payload
        if mode == "html":
            Path(dest).write_text("<html>Too Many Requests</html>" * 3000)
        elif mode == "oversize":
            raise RuntimeError("video too large")
        elif mode == "truncated":
            Path(dest).write_bytes(b"\x1a\x45\xdf\xa3" + b"\0" * 25_000)
        else:
            shutil.copy(str(CLIP[0]), str(dest))
        return dest

    def download(self, cand, dest):
        shutil.copy(str(FIX / "portrait.jpg"), str(dest))
        return dest


CLIP = [None]


def _big_photo(path) -> None:
    im = Image.effect_noise((2048, 1152), 60).convert("RGB")
    im.save(path, "JPEG", quality=85)


class FakeOpenverse:
    def __init__(self, *a, **k):
        self.alive, self.min_width, self.calls = True, 1600, 0
        self.mode = "ok"

    def for_query(self, query):
        self.calls += 1
        if self.mode == "boom":
            raise RuntimeError("Openverse exploded")
        if self.mode == "empty":
            return []
        c = _cand("%s sunset photo.jpg" % query, provider="openverse", key="ov:" + query, desc=query)
        c.width, c.height = 2048, 1152
        return [c]

    def download(self, cand, dest):
        _big_photo(dest)
        return dest


def _script(n=6, kind="industry", words=30, query="solar farm power"):
    topic = Topic("opportunity", "en", "t", "Solar", "Solar")
    segs = [Segment(i, "body", ("word " * words).strip(), "H", "fact", visual_kind=kind,
                    visual_query="%s %d" % (query, i)) for i in range(n)]
    return Script(topic, "en", "T", "D", segments=segs)


def _cfg(monkeypatch, fake_commons=FakeCommons, fake_ov=FakeOpenverse, **v):
    monkeypatch.setattr(gmod, "Commons", fake_commons)
    monkeypatch.setattr(gmod, "Openverse", fake_ov)
    cfg = load(mock=False)
    cfg.data.setdefault("visuals", {}).update(v)
    return cfg


@pytest.fixture()
def clip(real_clip):
    CLIP[0] = real_clip
    FakeCommons.video_payload = "ok"
    yield real_clip
    FakeCommons.video_payload = "ok"


def _valid_everywhere(cfg, script, assets):
    for seg in script.segments:
        mine = [a for a in assets if a.segment == seg.index]
        assert len(mine) >= gmod.slots_needed(cfg, script, seg), seg.index
        assert all(gmod.asset_ok(a) for a in mine)


def test_broll_prefers_motion_and_records_credits(clip, tmp_path, monkeypatch):
    cfg = _cfg(monkeypatch)
    script = _script(4, "industry", words=20)  # one slot each
    assets = visuals.gather(cfg, script, tmp_path)
    _valid_everywhere(cfg, script, assets)
    vids = [a for a in assets if a.media == "video"]
    assert len(vids) == 4
    for a in vids:
        assert a.provider == "commons" and a.license and a.author and a.source_url.startswith("http")
        assert a.width >= 1200 and a.duration >= 3.5 and Path(a.path).suffix == ".webm"
    credits = json.loads((tmp_path / "credits.json").read_text())
    assert len(credits) == 4 and all(c["license_url"] for c in credits)
    side = json.loads((tmp_path / "visuals" / "relevance.json").read_text())
    assert all(v["media"] == "video" for v in side.values())


def test_person_segments_never_get_video_or_openverse(clip, tmp_path, monkeypatch):
    cfg = _cfg(monkeypatch)
    script = _script(3, "person", words=20)
    for s in script.segments:
        s.entities = ["Warren Buffett"]
    assets = visuals.gather(cfg, script, tmp_path)
    _valid_everywhere(cfg, script, assets)
    assert all(a.provider == "generated" for a in assets)


def test_no_clip_or_photo_more_than_twice_and_clip_cap(clip, tmp_path, monkeypatch):
    class One(FakeCommons):
        def for_video(self, query, **kw):
            return [_cand("single.webm", "video", key="video:single", desc=query, duration=20.0)]
    cfg = _cfg(monkeypatch, One)
    script = _script(8, "concept", words=20)
    for s in script.segments:
        s.visual_query = "solar farm power"
    assets = visuals.gather(cfg, script, tmp_path)
    _valid_everywhere(cfg, script, assets)
    from collections import Counter
    uses = Counter(a.source_url for a in assets if a.provider != "generated")
    assert uses and max(uses.values()) <= 2


def test_clip_count_and_total_byte_caps(clip, tmp_path, monkeypatch):
    cfg = _cfg(monkeypatch, video={"max_clips": 2, "max_total_mb": 300})
    script = _script(6, "industry", words=20)
    assets = visuals.gather(cfg, script, tmp_path)
    _valid_everywhere(cfg, script, assets)
    assert len([a for a in assets if a.media == "video"]) == 2
    tiny = tmp_path / "t"
    cfg = _cfg(monkeypatch, video={"max_clips": 9, "max_total_mb": 0.001})
    assets = visuals.gather(cfg, script, tiny)
    _valid_everywhere(cfg, script, assets)
    assert not [a for a in assets if a.media == "video"]


def test_openverse_fills_when_no_clip(clip, tmp_path, monkeypatch):
    FakeCommons.video_payload = "empty"
    cfg = _cfg(monkeypatch)
    script = _script(3, "concept", words=20)
    assets = visuals.gather(cfg, script, tmp_path)
    _valid_everywhere(cfg, script, assets)
    ov = [a for a in assets if a.provider == "openverse"]
    assert len(ov) == 3 and all(a.license and a.author and a.source_url for a in ov)
    assert all(Path(a.path).name.endswith("_openverse.jpg") for a in ov)
    assert all(c.passed for c in visuals.relevance_checks(script, assets))


def test_openverse_photo_that_does_not_match_the_segment_is_replaced(clip, tmp_path, monkeypatch):
    FakeCommons.video_payload = "empty"

    class Wrong(FakeOpenverse):
        def for_query(self, query):
            c = _cand("Birthday cake candles.jpg", provider="openverse", key="ov:cake")
            return [c]
    cfg = _cfg(monkeypatch, fake_ov=Wrong)
    script = _script(2, "concept", words=20)
    assets = visuals.gather(cfg, script, tmp_path)
    assert all(a.provider == "generated" for a in assets)


# --- failure drills --------------------------------------------------------------------------------------------

@pytest.mark.parametrize("mode", ["boom", "html", "truncated", "oversize", "empty"])
def test_video_drills_never_raise_and_keep_valid_assets(clip, tmp_path, monkeypatch, mode):
    FakeCommons.video_payload = mode
    cfg = _cfg(monkeypatch, fake_ov=lambda *a, **k: None)
    script = _script(5, "industry", words=45)
    t0 = time.time()
    assets = visuals.gather(cfg, script, tmp_path)
    assert time.time() - t0 < 60
    _valid_everywhere(cfg, script, assets)
    assert not [a for a in assets if a.media == "video"]
    assert all(a.provider == "generated" for a in assets)


@pytest.mark.parametrize("mode", ["boom", "empty"])
def test_openverse_drills(clip, tmp_path, monkeypatch, mode):
    FakeCommons.video_payload = "empty"

    class Ov(FakeOpenverse):
        def __init__(self, *a, **k):
            super().__init__()
            self.mode = mode
    cfg = _cfg(monkeypatch, fake_ov=Ov)
    script = _script(4, "concept", words=30)
    assets = visuals.gather(cfg, script, tmp_path)
    _valid_everywhere(cfg, script, assets)
    assert all(a.provider == "generated" for a in assets)


def test_openverse_html_and_truncated_downloads(clip, tmp_path, monkeypatch):
    FakeCommons.video_payload = "empty"
    for kind in ("html", "truncated"):
        class Ov(FakeOpenverse):
            def download(self, cand, dest, kind=kind):
                if kind == "html":
                    Path(dest).write_text("<html>429</html>")
                else:
                    data = (FIX / "portrait.jpg").read_bytes()
                    Path(dest).write_bytes(data[: len(data) // 3])
                return dest
        cfg = _cfg(monkeypatch, fake_ov=Ov)
        script = _script(3, "concept", words=30)
        assets = visuals.gather(cfg, script, tmp_path / kind)
        _valid_everywhere(cfg, script, assets)
        assert all(a.provider == "generated" for a in assets)


def test_real_classes_survive_dead_network(tmp_path, monkeypatch):
    """The real Commons/Openverse classes with every request failing: cards only, bounded time."""
    import requests

    def dead(*a, **k):
        raise requests.ConnectionError("offline")
    monkeypatch.setattr(requests.Session, "get", dead)
    monkeypatch.setattr(requests.Session, "post", dead)
    cfg = load(mock=False)
    cfg.data.setdefault("visuals", {})["time_budget_seconds"] = 30
    script = _script(4, "industry", words=30)
    t0 = time.time()
    assets = visuals.gather(cfg, script, tmp_path)
    assert time.time() - t0 < 45
    _valid_everywhere(cfg, script, assets)
    assert all(a.provider == "generated" for a in assets)


def test_time_budget_zero_gives_cards_only_with_new_providers(clip, tmp_path, monkeypatch):
    cfg = _cfg(monkeypatch, time_budget_seconds=0)
    script = _script(3, "industry", words=30)
    assets = visuals.gather(cfg, script, tmp_path)
    _valid_everywhere(cfg, script, assets)
    assert all(a.provider == "generated" for a in assets)
