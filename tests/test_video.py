from __future__ import annotations

import sys
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).parent))

from media_fixtures import make_assets, make_cfg, make_script  # noqa: E402
from wealthdocs import audio, video  # noqa: E402
from wealthdocs.audio import engines  # noqa: E402
from wealthdocs.config import ROOT  # noqa: E402
from wealthdocs.models import AudioClip  # noqa: E402
from wealthdocs.video import captions as C, timeline as TL, tools  # noqa: E402
from wealthdocs.video.render import prepare_canvas  # noqa: E402


def _have_ffmpeg() -> bool:
    try:
        return tools.has_libass()
    except Exception:  # noqa: BLE001
        return False


def _clips(script, seconds=6.0):
    out = []
    for seg in script.segments:
        sents = C.split_chunks(seg.narration, script.language)
        step = (seconds - 0.5) / max(1, len(sents))
        out.append(AudioClip(seg.index, "x.wav", seconds, "piper",
                             [{"text": s, "start": 0.12 + i * step, "end": 0.12 + (i + 1) * step - 0.1}
                              for i, s in enumerate(sents)]))
    return out


# ------------------------------------------------------------------ timeline maths

def test_frames_round_up():
    assert TL.frames(1.0, 30) == 30 and TL.frames(1.01, 30) == 31 and TL.frames(0.0, 30) == 1


@pytest.mark.parametrize("total,n", [(300, 1), (300, 2), (301, 3), (97, 4), (500, 7)])
def test_visual_split_sums_to_piece_length(total, n):
    xf = TL.crossfade_frames(total, n, 30)
    parts = TL.split_visual_frames(total, n, xf)
    assert len(parts) == n and sum(parts) - (n - 1) * xf == total
    assert max(parts) - min(parts) <= 1


def test_plan_is_frame_exact():
    cfg = make_cfg()
    script = make_script("en")
    clips = _clips(script, 6.01)
    plan = TL.make_plan(cfg, script, clips)
    assert plan.intro == 90 and plan.outro == 120
    assert plan.segments == [181] * 6
    assert plan.starts[0] == 3.0 and plan.total_frames == 90 + 181 * 6 + 120
    assert plan.duration == pytest.approx(plan.total_frames / 30.0)


def test_chapters_first_at_zero_and_each_at_least_ten_seconds():
    cfg = make_cfg()
    script = make_script("en")
    for i, seg in enumerate(script.segments):
        seg.section = ["hook", "intro", "body", "body", "lessons", "conclusion"][i]
    plan = TL.make_plan(cfg, script, _clips(script, 8.0))
    ch = TL.chapters(script, plan)
    assert ch[0]["start"] == 0.0
    starts = [c["start"] for c in ch] + [plan.duration]
    assert all(b - a >= 10 for a, b in zip(starts, starts[1:]))
    assert len(ch) < len({s.section for s in script.segments})  # the 8 s hook merged into its neighbour


# ------------------------------------------------------------------ captions

@pytest.mark.parametrize("lang", ["en", "hi"])
def test_caption_chunks_fit_two_lines(lang):
    long = ("Warren spent decades quietly buying wonderful businesses at fair prices and then refused to sell them, "
            "even when everyone around him said the market was too expensive to ignore") if lang == "en" else \
        ("उसने दशकों तक चुपचाप अच्छी कंपनियाँ उचित दाम पर खरीदीं और फिर उन्हें बेचने से मना कर दिया, "
         "जबकि उसके आसपास हर कोई कह रहा था कि बाज़ार बहुत महँगा हो चुका है")
    chunks = C.split_chunks(long, lang)
    assert len(chunks) >= 2 and " ".join(chunks).split() == long.split()
    for ch in chunks:
        lines = C._balance(ch, C.MAX_LINE[lang]).split("\n")
        assert len(lines) <= 2 and all(len(l) <= C.MAX_LINE[lang] + 6 for l in lines)


def test_cues_follow_sentence_timings_and_srt_roundtrips():
    cfg = make_cfg()
    script = make_script("en")
    clips = _clips(script, 6.0)
    plan = TL.make_plan(cfg, script, clips)
    cues = C.build_cues(script, clips, plan)
    assert cues and all(a.end <= b.start + 1e-6 for a, b in zip(cues, cues[1:]))
    assert cues[0].start >= plan.narration_start and cues[-1].end <= plan.narration_end + 0.5
    back = C.parse_srt(C.srt_text(cues))
    assert len(back) == len(cues)
    assert back[3].text == cues[3].text and back[3].start == pytest.approx(cues[3].start, abs=0.002)


def test_cues_without_sentence_timings_are_apportioned_by_characters():
    cfg = make_cfg()
    script = make_script("en", n=1)
    clip = AudioClip(0, "x.wav", 8.0, "piper", [])
    plan = TL.make_plan(cfg, script, [clip])
    cues = C.build_cues(script, [clip], plan)
    assert len(cues) >= 2 and cues[0].start >= 3.0 and cues[-1].end <= 3.0 + 8.0


def test_ass_has_label_heading_and_escapes():
    b = C.AssBuilder(1920, 1080, "hi")
    b.add("Label", 0, 5, C.LABELS["hi"]["prediction"])
    b.add("Caption", 1, 2, "Amazon {x}\nदूसरी पंक्ति")
    doc = b.render()
    assert "PlayResX: 1920" in doc and "Noto Sans Devanagari" in doc
    dialogue = [l for l in doc.splitlines() if l.startswith("Dialogue") and "Caption" in l][0]
    assert "\\N" in dialogue and "{x}" not in dialogue and "\\fnNoto Sans\\fscx90\\fscy90}Amazon" in dialogue
    assert C.LABELS["en"]["prediction"].startswith("PREDICTION") and "not a guarantee" in C.LABELS["en"]["prediction"]


# ------------------------------------------------------------------ pictures

def test_portrait_image_goes_over_blurred_copy(tmp_path):
    src = tmp_path / "p.png"
    img = Image.new("RGB", (600, 900), (250, 30, 30))
    for x in range(0, 600, 40):
        img.paste((250, 90, 30), (x, 0, x + 20, 900))  # stripes: a perfectly flat picture is rejected as blank
    img.save(src)
    out = prepare_canvas(str(src), 640, 360, tmp_path / "c.jpg")
    im = Image.open(out)
    assert im.size == (640, 360)
    centre, corner = im.getpixel((320, 180)), im.getpixel((5, 5))
    assert centre[0] > 200 and corner[0] < 160 and corner[0] > 20  # sharp picture in the middle, darker blur behind


def test_wide_image_fills_frame_without_distortion(tmp_path):
    src = tmp_path / "w.png"
    img = Image.new("RGB", (1600, 900), (10, 200, 10))
    for x in range(0, 1600, 80):
        img.paste((10, 230, 10), (x, 0, x + 40, 900))
    img.save(src)
    im = Image.open(prepare_canvas(str(src), 640, 360, tmp_path / "c.jpg"))
    assert im.size == (640, 360) and im.getpixel((2, 2))[1] > 150 and im.getpixel((637, 357))[1] > 150


# ------------------------------------------------------------------ ffmpeg-backed tests

@pytest.mark.skipif(not _have_ffmpeg(), reason="ffmpeg with libass not available")
def test_probe_fallback_without_ffprobe(tmp_path, monkeypatch):
    from media_fixtures import make_test_video
    v = make_test_video(tmp_path / "v.mp4", tools.ffmpeg_bin(), seconds=2)
    monkeypatch.setattr(tools, "ffprobe_bin", lambda: None)
    info = tools.probe(v)
    assert info["duration"] == pytest.approx(2.0, abs=0.2)
    assert (info["video"]["width"], info["video"]["height"], info["video"]["codec"]) == (320, 240, "h264")
    assert info["audio"] is None


def test_render_fails_loudly_when_a_segment_has_no_visual(tmp_path):
    if not _have_ffmpeg():
        pytest.skip("ffmpeg with libass not available")
    cfg = make_cfg(root=tmp_path)
    script = make_script("en", n=2)
    assets = make_assets(script, tmp_path / "a")[:1]
    wav_clips = audio.synthesize(make_cfg(root=tmp_path, mock=True), script, tmp_path / "au")
    with pytest.raises(video.RenderError):
        video.render(cfg, script, wav_clips, assets, tmp_path / "r")


def _real_ready(lang):
    return _have_ffmpeg() and engines.PiperEngine.available_offline(make_cfg(root=ROOT), lang)


@pytest.mark.skipif(not (_real_ready("en") and _real_ready("hi")),
                    reason="needs ffmpeg with libass and the cached Piper voices (.cache/piper)")
@pytest.mark.parametrize("lang", ["en", "hi"])
def test_real_render_and_verify(lang, tmp_path):
    cfg = make_cfg(root=ROOT)
    cfg.data["voice"]["engine_order"] = ["piper"]
    cfg.data["duration"].update({"min": 20, "max": 90})
    script = make_script(lang)
    clips = audio.synthesize(cfg, script, tmp_path / "audio")
    assets = make_assets(script, tmp_path / "assets", tools.ffmpeg_bin())
    result = video.render(cfg, script, clips, assets, tmp_path / "out")
    assert Path(result.path).exists() and Path(result.srt_path).read_text(encoding="utf-8").strip()
    assert (result.width, result.height) == (640, 360) and result.chapters[0]["start"] == 0.0
    checks = video.verify(cfg, result, script, clips, assets)
    failed = [c for c in checks if c.blocking and not c.passed]
    assert not failed, [(c.name, c.detail) for c in failed]
    names = {c.name for c in checks}
    assert {"video_file_decodes", "no_long_silence_in_narration", "no_black_frames", "audio_loudness_ok",
            "captions_cover_narration", "every_segment_has_visual", "video_matches_timeline"} <= names
    # frames saved for eyeballing when KEEP_FRAMES is set is done by hand; here just prove a frame decodes
    png = tmp_path / "f.png"
    tools.run(["-ss", "20", "-i", result.path, "-frames:v", "1", "-y", str(png)])
    assert png.exists()


def test_verify_flags_missing_file(tmp_path):
    cfg = make_cfg()
    script = make_script("en", n=1)
    from wealthdocs.models import RenderResult
    res = video.verify(cfg, RenderResult(str(tmp_path / "nope.mp4"), 0, 640, 360), script, _clips(script), [])
    assert not res[0].passed and res[0].name == "video_file_exists"
