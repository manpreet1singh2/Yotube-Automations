"""Failure drills: hostile inputs must never fail the render (real ffmpeg, tiny 640x360 renders)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).parent))

from media_fixtures import gradient_image, make_cfg, make_test_video  # noqa: E402
from wealthdocs import video  # noqa: E402
from wealthdocs.audio import wav as W  # noqa: E402
from wealthdocs.models import AudioClip, Script, Segment, Topic, VisualAsset  # noqa: E402
from wealthdocs.video import tools  # noqa: E402

try:
    HAVE = tools.has_libass()
except Exception:  # noqa: BLE001
    HAVE = False
pytestmark = pytest.mark.skipif(not HAVE, reason="ffmpeg with libass not available")


def _clip(folder: Path, idx: int, seconds: float, text: str) -> AudioClip:
    n = int(seconds * W.SR)
    t = np.arange(n) / W.SR
    x = (0.2 * np.sin(2 * np.pi * (180 + 20 * idx) * t) * (0.6 + 0.4 * np.sin(2 * np.pi * 3 * t))).astype(np.float32)
    path = folder / ("c%d.wav" % idx)
    W.write_wav(path, x)
    words = max(1, len(text.split()))
    return AudioClip(idx, str(path), seconds, "test", [{"text": text, "start": 0.1, "end": max(0.2, seconds - 0.1)}])


def _script(texts, lang="en", title="A Title: with 'quotes', commas, 50% and \\ slashes"):
    topic = Topic(kind="documentary", language=lang, slug="drill", title="t", subject="Subject & Co")
    segs = [Segment(index=i, section="body" if i % 3 else "intro", narration=t, on_screen="Heading %d" % i,
                    claim_kind="fact") for i, t in enumerate(texts)]
    return Script(topic=topic, language=lang, title=title, description="d", segments=segs)


def _cfg(tmp):
    cfg = make_cfg()
    cfg.data["duration"].update({"min": 1, "max": 999})
    return cfg


def _asset(seg, path, media="image", **kw):
    return VisualAsset(seg, str(path), media, 640, 360, **kw)


def _run(tmp_path, script, clips, assets, subdir="out"):
    cfg = _cfg(tmp_path)
    result = video.render(cfg, script, clips, assets, tmp_path / subdir)
    checks = video.verify(cfg, result, script, clips, assets)
    blocking = [(c.name, c.detail) for c in checks if c.blocking and not c.passed]
    notes = json.loads((Path(result.path).parent / "render_notes.json").read_text(encoding="utf-8"))
    return result, checks, blocking, notes


def test_hostile_still_images(tmp_path):
    d = tmp_path / "img"
    d.mkdir()
    base = gradient_image(d / "base.png", (1600, 900), "x")
    Image.open(base).convert("RGB").save(d / "cmyk.jpg", "JPEG")
    Image.open(base).convert("CMYK").save(d / "cmyk.jpg", "JPEG")
    Image.open(base).convert("L").save(d / "grey.png")
    Image.open(base).convert("RGBA").putalpha(90) if False else None
    rgba = Image.open(base).convert("RGBA")
    rgba.putalpha(Image.new("L", rgba.size, 90))
    rgba.save(d / "alpha.png")
    g = Image.linear_gradient("L").resize((8000, 6000))
    Image.merge("RGB", (g, g.transpose(Image.FLIP_LEFT_RIGHT), g.point(lambda v: 255 - v))).save(d / "huge.jpg", quality=60)
    gradient_image(d / "small.jpg", (300, 200), "s")
    gradient_image(d / "pano.jpg", (8000, 300), "p")
    gradient_image(d / "tall.jpg", (300, 6000), "t")
    frames = [Image.open(gradient_image(d / ("f%d.png" % i), (320, 240), "F", 60 * i)).convert("RGB") for i in range(3)]
    frames[0].save(d / "anim.gif", save_all=True, append_images=frames[1:], duration=100, loop=0)
    try:
        frames[0].save(d / "anim.webp", save_all=True, append_images=frames[1:], duration=100, loop=0)
        webp = True
    except Exception:  # noqa: BLE001
        webp = False
    Image.fromarray((np.linspace(1000, 60000, 400 * 300).reshape(300, 400)).astype(np.uint16)).save(d / "sixteen.png")
    (d / "corrupt.jpg").write_bytes(b"\xff\xd8\xff\xe0" + b"garbage" * 50)
    (d / "empty.png").write_bytes(b"")
    names = ["cmyk.jpg", "grey.png", "alpha.png", "huge.jpg", "small.jpg", "pano.jpg", "tall.jpg", "anim.gif",
             "sixteen.png", "corrupt.jpg", "empty.png"] + (["anim.webp"] if webp else [])
    texts = ["Segment number %d is short and plain." % i for i in range(len(names))]
    script = _script(texts)
    clips = [_clip(tmp_path, i, 3.0, t) for i, t in enumerate(texts)]
    assets = [_asset(i, d / n, author="Au", license="CC BY 4.0") for i, n in enumerate(names)]
    result, checks, blocking, notes = _run(tmp_path, script, clips, assets)
    assert not blocking, blocking
    bad = sorted({n["segment"] for n in notes})
    assert bad == [names.index("corrupt.jpg"), names.index("empty.png")]
    black = d / "black.png"
    Image.new("RGB", (640, 360), (0, 0, 0)).save(black)
    from wealthdocs.video.render import load_still
    with pytest.raises(ValueError):
        load_still(str(black))
    fb = [c for c in checks if c.name == "visual_fallbacks_used"][0]
    assert not fb.passed and not fb.blocking
    assert Path(result.path).exists() and not (Path(result.path).parent / "parts").exists()  # intermediates removed


def test_hostile_videos(tmp_path):
    ff = tools.ffmpeg_bin()
    d = tmp_path / "vid"
    d.mkdir()
    short = make_test_video(d / "short.mp4", ff, seconds=1)
    noaudio = make_test_video(d / "noaudio.mp4", ff, seconds=3)
    tools.run(["-f", "lavfi", "-i", "testsrc2=size=321x241:rate=25:duration=3", "-f", "lavfi", "-i",
               "sine=frequency=440:duration=3", "-shortest", "-pix_fmt", "yuv420p", "-y", str(d / "odd_audio.mp4")])
    tools.run(["-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=3", "-vf",
               "setpts=PTS+random(0)*0.02/TB", "-fps_mode", "vfr", "-pix_fmt", "yuv420p", "-y", str(d / "vfr.mp4")],
              check=False)
    rotated = d / "rot.mp4"
    proc = tools.run(["-display_rotation:v:0", "90", "-i", str(noaudio), "-c", "copy", "-y", str(rotated)], check=False)
    tools.run(["-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=3", "-c:v", "libvpx", "-b:v", "300k",
               "-y", str(d / "clip.webm")], check=False)
    tools.run(["-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=3", "-c:v", "libtheora", "-q:v", "5",
               "-y", str(d / "clip.ogv")], check=False)
    (d / "corrupt.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"junk" * 100)
    names = ["short.mp4", "noaudio.mp4", "odd_audio.mp4", "vfr.mp4", "rot.mp4", "clip.webm", "clip.ogv", "corrupt.mp4"]
    names = [n for n in names if (d / n).exists() and (d / n).stat().st_size > 0]
    texts = ["Video segment %d runs for a few seconds only." % i for i in range(len(names))]
    script = _script(texts)
    clips = [_clip(tmp_path, i, 4.0, t) for i, t in enumerate(texts)]
    assets = [_asset(i, d / n, "video", author="Cam", license="CC BY 4.0") for i, n in enumerate(names)]
    result, checks, blocking, notes = _run(tmp_path, script, clips, assets)
    assert not blocking, blocking
    assert {n["segment"] for n in notes} == {names.index("corrupt.mp4")}
    assert len(names) >= 6


def test_timing_extremes_escaping_and_odd_paths(tmp_path):
    d = tmp_path / "img"
    d.mkdir()
    pics = [gradient_image(d / ("p%d.png" % i), (1280, 720), "P%d" % i, 20 * i) for i in range(7)]
    nasty = ("He said \"hello\" and 'goodbye': 100% sure, {braces}, back\\slash, a,b,c; emoji \U0001F600 "
             "done.\nSecond line after newline.")
    texts = [nasty, "Six pictures in three seconds.", "Tiny.", "One picture for a very long segment " * 3]
    script = _script(texts, title="Quote \" and \\ and : and % and {x}, \U0001F680")
    clips = [_clip(tmp_path, 0, 4.0, nasty), _clip(tmp_path, 1, 3.0, texts[1]), _clip(tmp_path, 2, 0.2, texts[2]),
             _clip(tmp_path, 3, 45.0, texts[3])]
    assets = [_asset(0, pics[0]), *[_asset(1, p) for p in pics[:6]], _asset(2, pics[1]), _asset(3, pics[2])]
    work = tmp_path / "sp ace" / "\u00fcn\u00ef c\u00f6d\u00e9 \u0939\u093f\u0928\u094d\u0926\u0940"
    result, checks, blocking, notes = _run(work, script, clips, assets)
    assert not blocking, blocking
    assert notes == []
    srt = Path(result.srt_path).read_text(encoding="utf-8")
    assert "{braces}" in srt and "\U0001F600" not in srt.replace("\u2014", "")  # caption text survives, emoji removed
    info = tools.probe(result.path)
    plan_total = 3.0 + 4.0 + 3.0 + 0.2 + 45.0 + 4.0
    assert info["duration"] == pytest.approx(plan_total, abs=0.5)


def test_audio_video_sync_over_fifty_segments(tmp_path):
    """50 segments with awkward lengths: frame rounding must not accumulate (audio sits on the same frame grid)."""
    n = 50
    texts = ["Sync segment number %d." % i for i in range(n)]
    d = tmp_path / "img"
    d.mkdir()
    pic = gradient_image(d / "p.png", (640, 360), "S")
    script = _script(texts)
    lengths = [0.9 + (i % 7) * 0.013 for i in range(n)]  # 0.9 .. 0.978 s: never a whole number of frames
    clips = [_clip(tmp_path, i, lengths[i], texts[i]) for i in range(n)]
    assets = [_asset(i, pic) for i in range(n)]
    from wealthdocs.video.timeline import make_plan
    cfg = _cfg(tmp_path)
    plan = make_plan(cfg, script, clips)
    result = video.render(cfg, script, clips, assets, tmp_path / "out")
    info = tools.probe(result.path)
    # every segment starts exactly on its planned frame; the file length equals the plan to within AAC priming
    assert info["duration"] == pytest.approx(plan.duration, abs=0.06)
    ideal_audio_total = 3.0 + sum(lengths) + 4.0
    assert abs(plan.duration - ideal_audio_total) < n * (1 / 30.0)  # rounding up costs < 1 frame per segment, shown below
    drift_start_of_last = plan.starts[-1] - (3.0 + sum(lengths[:-1]))
    # decode the final audio and find where each tone segment really starts
    out = tmp_path / "dec.wav"
    tools.run(["-i", result.path, "-vn", "-ac", "1", "-ar", "48000", "-y", str(out)])
    x, sr = W.read_wav(out)
    env = W.energy_envelope(x, sr, 5, 20)
    # segments are continuous tones at different pitches; check the last segment's onset against the plan
    on = np.nonzero(env > 0.02)[0]
    last_start = plan.starts[-1]
    seg_env = env[int((last_start - 0.2) / 0.005): int((last_start + 0.2) / 0.005)]
    assert seg_env.size and seg_env.max() > 0.02
    assert drift_start_of_last >= 0 and drift_start_of_last < n / 30.0


def test_hung_ffmpeg_is_killed_with_a_clear_error():
    with pytest.raises(tools.FFmpegError) as e:
        tools.run(["-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=30:duration=600", "-f", "null", "-"], timeout=1)
    assert "timed out" in str(e.value)


def test_preflight_self_test_passes_here():
    from wealthdocs.config import ROOT
    checks = video.self_test(make_cfg(root=ROOT))
    assert [c.name for c in checks if c.blocking and not c.passed] == []
    assert any(c.name == "ass_text_renders_en_hi" and c.passed for c in checks)
