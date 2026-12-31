"""Render the video with ffmpeg: per-segment pieces (stream-copied together), one normalised audio track.

Failure policy: one bad picture or clip never fails the render. It is dropped (the segment's other visuals take its
time) or replaced by a branded fallback frame, and the replacement is recorded in `render_notes.json` next to the
video (verify() reports it as a non-blocking check). Only audio and timeline problems fail the render.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import os
import re
import shutil
import time
import warnings
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageOps

from ..audio import wav as W
from ..models import AudioClip, RenderResult, Script, VisualAsset
from . import tools
from .captions import LABELS, OUTRO, AssBuilder, build_cues, srt_text
from .timeline import Plan, chapters, crossfade_frames, make_plan, split_visual_frames

log = logging.getLogger("wealthdocs.video")
LAST_STATS: Dict[str, Any] = {}

LABEL_KINDS = ("prediction", "possibility", "opinion")
ZOOM = 0.07
MAX_STILL_SIDE = 4096          # larger photos are shrunk before processing (memory)
MIN_VISUAL_SECONDS = 1.5       # never cut a segment into visuals shorter than this
NO_ATTRIBUTION = re.compile(r"public domain|\bcc0\b|\bpdm?\b|generated|no known copyright", re.I)


class RenderError(RuntimeError):
    pass


# --------------------------------------------------------------------------- picture preparation

def load_still(path: str, max_side: int = MAX_STILL_SIDE) -> Image.Image:
    """Open any still the stock providers might send and return a clean RGB image.

    Handles CMYK, greyscale, palette, 16-bit, alpha (flattened on dark navy), animated GIF/WebP (first frame),
    EXIF rotation and huge photos (shrunk). Raises on corrupt or empty files."""
    if os.path.getsize(path) == 0:
        raise ValueError("zero-byte file")
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        im = Image.open(path)
        im.load() if im.format not in ("JPEG", "MPO") else im.draft("RGB", (max_side, max_side))
        if getattr(im, "is_animated", False):
            im.seek(0)
        im.load()
    try:
        im = ImageOps.exif_transpose(im)
    except Exception:  # noqa: BLE001  (broken EXIF is not fatal)
        pass
    mode = im.mode
    if mode in ("I;16", "I;16L", "I;16B", "I", "F"):
        arr = np.asarray(im, dtype=np.float64)
        lo, hi = float(arr.min()), float(arr.max())
        arr = (arr - lo) / (hi - lo) * 255.0 if hi > lo else np.zeros_like(arr)
        im = Image.fromarray(arr.astype(np.uint8))
    if im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info):
        rgba = im.convert("RGBA")
        base = Image.new("RGBA", rgba.size, (24, 32, 58, 255))
        im = Image.alpha_composite(base, rgba)
    im = im.convert("RGB")
    if min(im.size) < 8:
        raise ValueError("picture too small: %dx%d" % im.size)
    if max(im.size) > max_side:
        im.thumbnail((max_side, max_side), Image.LANCZOS)
    probe = np.asarray(im.resize((32, 32)).convert("L"), dtype=np.float32)
    if probe.mean() < 10 or probe.std() < 2.0:
        raise ValueError("blank or near-black picture")
    return im


def _is_wide_enough(w: int, h: int, out_w: int) -> bool:
    """True if the picture can simply fill the frame (cover-crop) without looking stretched or tiny."""
    if w <= 0 or h <= 0:
        return False
    ar = w / float(h)
    return 1.45 <= ar <= 2.2 and w >= 0.5 * out_w


def compose_canvas(im: Image.Image, cw: int, ch: int) -> Image.Image:
    """cw x ch canvas: cover-crop for good 16:9-ish pictures, otherwise the picture fitted over a blurred,
    darkened enlargement of itself (never stretched)."""
    w, h = im.size
    if _is_wide_enough(w, h, cw // 2):
        return ImageOps.fit(im, (cw, ch), Image.LANCZOS, centering=(0.5, 0.5))
    bg = ImageOps.fit(im, (max(16, cw // 8), max(9, ch // 8)), Image.BILINEAR)
    bg = bg.filter(ImageFilter.GaussianBlur(3)).resize((cw, ch), Image.BICUBIC)
    bg = Image.eval(bg, lambda v: int(v * 0.5))
    scale = max(0.02, min(cw * 0.9 / w, ch * 0.92 / h, 2.2 * cw / 1920.0))
    fg = im.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.LANCZOS)
    bg.paste(fg, ((cw - fg.width) // 2, (ch - fg.height) // 2))
    return bg


def prepare_canvas(src: str, cw: int, ch: int, out: Path) -> Path:
    if out.exists():
        return out
    compose_canvas(load_still(src), cw, ch).save(out, quality=93)
    return out


def make_card_background(width: int, height: int, out: Path, line_at: float = 0.62,
                         backdrop: Optional[Image.Image] = None) -> Path:
    """Branded navy card; with `backdrop` (a darkened, blurred picture) behind it. Gold rule at line_at."""
    if backdrop is not None:
        img = ImageOps.fit(backdrop, (width, height), Image.BILINEAR)
        img = img.filter(ImageFilter.GaussianBlur(max(2, height // 90)))
        navy = Image.new("RGB", (width, height), (18, 30, 62))
        img = Image.blend(img, navy, 0.72)
    else:
        arr = np.zeros((height, width, 3), dtype=np.float32)
        f = np.linspace(0, 1, height, dtype=np.float32)[:, None]
        top, bottom = np.array([40, 64, 118], np.float32), np.array([22, 36, 72], np.float32)
        arr[:] = (top[None, None, :] + (bottom - top)[None, None, :] * f[:, :, None])
        img = Image.fromarray(arr.astype(np.uint8))
    d = ImageDraw.Draw(img)
    bar = max(2, height // 180)
    y = int(height * line_at)
    d.rectangle([width // 2 - width // 10, y, width // 2 + width // 10, y + bar], fill=(232, 178, 60))
    img.save(out)
    return out


def make_shade(width: int, height: int, out: Path) -> Path:
    """Transparent overlay: darker band under the captions and a faint one behind the top labels."""
    y = np.linspace(0, 1, height, dtype=np.float32)[:, None]
    bottom = np.clip((y - 0.62) / 0.38, 0, 1) ** 1.4 * 0.62
    top = np.clip((0.14 - y) / 0.14, 0, 1) ** 1.2 * 0.35
    alpha = np.clip(bottom + top, 0, 1)
    arr = np.zeros((height, width, 4), dtype=np.uint8)
    arr[:, :, 3] = np.repeat(alpha * 255, width, axis=1).astype(np.uint8)
    Image.fromarray(arr).save(out)
    return out


# --------------------------------------------------------------------------- ffmpeg pieces

def _threads(cfg) -> int:
    return int(cfg.get("video.threads", min(4, os.cpu_count() or 2)))


def _encode_args(cfg) -> List[str]:
    fps = int(cfg.get("video.fps", 30))
    preset = cfg.get("video.preset", "veryfast")
    crf = str(cfg.get("video.crf", 20))
    maxrate = cfg.get("video.maxrate", "10M")
    return ["-threads", str(_threads(cfg)), "-c:v", "libx264", "-preset", preset, "-crf", crf, "-maxrate", maxrate,
            "-bufsize", "20M", "-profile:v", "high", "-level", "4.2", "-pix_fmt", "yuv420p", "-r", str(fps),
            "-g", str(fps * 2), "-bf", "2", "-an"]


def _ken_burns(k: int, frames: int, card: bool) -> str:
    """zoompan expressions for visual number k (global running count, so neighbours differ). Runs on a 2x canvas,
    so rounding steps are half a pixel and the motion stays smooth."""
    z = 0.025 if card else ZOOM
    n = max(1, frames)
    mode = k % 6
    cx, cy = "(iw-iw/zoom)/2", "(ih-ih/zoom)/2"
    pz = "1+%.4f" % (z * 1.3)
    if mode == 0:     # slow zoom in
        return "z='1+%.4f*on/%d':x='%s':y='%s'" % (z, n, cx, cy)
    if mode == 1:     # pan left to right
        return "z='%s':x='(iw-iw/zoom)*on/%d':y='%s'" % (pz, n, cy)
    if mode == 2:     # zoom out
        return "z='1+%.4f-%.4f*on/%d':x='%s':y='%s'" % (z, z, n, cx, cy)
    if mode == 3:     # pan right to left
        return "z='%s':x='(iw-iw/zoom)*(1-on/%d)':y='%s'" % (pz, n, cy)
    if mode == 4:     # zoom in drifting up
        return "z='1+%.4f*on/%d':x='%s':y='(ih-ih/zoom)*(1-0.5*on/%d)'" % (z, n, cx, n)
    return "z='1+%.4f*on/%d':x='(iw-iw/zoom)*(0.35+0.3*on/%d)':y='%s'" % (z, n, n, cy)


def _video_fit(k: int, w: int, h: int, src_w: int, src_h: int) -> str:
    if _is_wide_enough(src_w, src_h, w):
        return "scale=%d:%d:force_original_aspect_ratio=increase,crop=%d:%d" % (w, h, w, h)
    return ("split[a%d][b%d];[a%d]scale=%d:%d:force_original_aspect_ratio=increase,crop=%d:%d,"
            "scale=%d:-2,boxblur=3:1,scale=%d:%d,eq=brightness=-0.2[bg%d];"
            "[b%d]scale=%d:%d:force_original_aspect_ratio=decrease[fg%d];[bg%d][fg%d]overlay=(W-w)/2:(H-h)/2" % (
                k, k, k, w, h, w, h, max(16, w // 8), w, h, k, k, int(w * 0.9), int(h * 0.92), k, k, k))


def _needs_attribution(a: VisualAsset) -> bool:
    if a.provider == "generated" or a.media == "card":
        return False
    if not (a.author or a.license):
        return False
    return not NO_ATTRIBUTION.search(a.license or "")


def _chip_text(a: VisualAsset) -> str:
    noun = "Video" if a.media == "video" else "Photo"
    who = (a.author or "").strip()
    lic = (a.license or "").strip()
    bits = " / ".join(x for x in (who, lic) if x)
    return ("%s: %s" % (noun, bits))[:80]


class Item:
    """One visual that has passed validation: a prepared still canvas or a checked video."""

    def __init__(self, kind: str, path: str, asset: VisualAsset, w: int = 0, h: int = 0):
        self.kind, self.path, self.asset, self.w, self.h = kind, path, asset, w, h


def _render_piece(cfg, parts: Path, name: str, items: List[Item], length: int, plan: Plan, W_: int, H_: int,
                  ass_builder: AssBuilder, k0: int, shade: Optional[Path], timeout: int, chips: bool = True) -> Path:
    fps = plan.fps
    n = len(items)
    xf = crossfade_frames(length, n, fps)
    per = split_visual_frames(length, n, xf)
    if chips:
        t = 0
        for it, f in zip(items, per):
            if _needs_attribution(it.asset):
                ass_builder.add("Chip", t / float(fps), (t + f) / float(fps), _chip_text(it.asset), fade=(250, 250))
            t += f - xf
    ass_path = parts / (name + ".ass")
    ass_path.write_text(ass_builder.render(), encoding="utf-8")
    inputs: List[str] = []
    filt: List[str] = []
    for k, (it, f) in enumerate(zip(items, per)):
        if it.kind == "video":
            inputs += ["-stream_loop", "-1", "-t", "%.3f" % (f / float(fps) + 1.0), "-i", it.path]
            filt.append("[%d:v]fps=%d,%s,setsar=1,trim=end_frame=%d,setpts=PTS-STARTPTS,format=yuv420p[v%d]" % (
                k, fps, _video_fit(k, W_, H_, it.w, it.h), f, k))
        else:
            inputs += ["-i", it.path]
            filt.append("[%d:v]zoompan=%s:d=%d:s=%dx%d:fps=%d,setsar=1,format=yuv420p[v%d]" % (
                k, _ken_burns(k0 + k, f, it.asset.media == "card"), f, W_, H_, fps, k))
    cur = "v0"
    acc = per[0]
    for k in range(1, n):
        off = (acc - xf) / float(fps)
        filt.append("[%s][v%d]xfade=transition=fade:duration=%.4f:offset=%.4f[x%d]" % (cur, k, xf / float(fps), off, k))
        cur = "x%d" % k
        acc = acc - xf + per[k]
    if shade is not None:
        inputs += ["-i", str(shade)]
        filt.append("[%s][%d:v]overlay=0:0:format=auto[sh]" % (cur, n))
        cur = "sh"
    filt.append("[%s]ass=filename=%s:fontsdir=fonts:shaping=complex,format=yuv420p[vout]" % (cur, ass_path.name))
    out = parts / (name + ".mp4")
    tools.run(inputs + ["-filter_complex", ";".join(filt), "-map", "[vout]", "-frames:v", str(length)]
              + _encode_args(cfg) + ["-y", str(out)], cwd=parts, timeout=timeout)
    return out


def _render_card(cfg, parts: Path, name: str, bg: Path, length: int, plan: Plan, ass_text: str, timeout: int) -> Path:
    ass_path = parts / (name + ".ass")
    ass_path.write_text(ass_text, encoding="utf-8")
    out = parts / (name + ".mp4")
    tools.run(["-loop", "1", "-framerate", str(plan.fps), "-i", str(bg),
               "-vf", "ass=filename=%s:fontsdir=fonts:shaping=complex,format=yuv420p" % ass_path.name,
               "-frames:v", str(length)] + _encode_args(cfg) + ["-y", str(out)], cwd=parts, timeout=timeout)
    return out


# --------------------------------------------------------------------------- audio

def build_narration(clips_by_seg: Dict[int, AudioClip], script: Script, plan: Plan, out: Path) -> Path:
    """One WAV on the exact frame grid: every clip is padded to its whole number of frames, so audio and video
    segment boundaries coincide and nothing can drift however many segments there are."""
    fps = plan.fps
    spf = W.SR / float(fps)  # samples per frame
    edges = [0, plan.intro]
    for f in plan.segments:
        edges.append(edges[-1] + f)
    edges.append(edges[-1] + plan.outro)
    sample_edge = [int(round(e * spf)) for e in edges]  # rounded once from the absolute frame, so no accumulation
    pieces = [np.zeros(sample_edge[1], dtype=np.float32)]
    for i, seg in enumerate(script.segments):
        want = sample_edge[i + 2] - sample_edge[i + 1]
        x, sr = W.read_wav(Path(clips_by_seg[seg.index].path).resolve())
        if sr != W.SR:
            x = W.resample(x, sr, W.SR)
        x = x[:want] if len(x) >= want else np.concatenate([x, np.zeros(want - len(x), dtype=np.float32)])
        pieces.append(x.astype(np.float32))
    pieces.append(np.zeros(sample_edge[-1] - sample_edge[-2], dtype=np.float32))
    W.write_wav(out, np.concatenate(pieces))
    return out


def encode_audio(narration: Path, out: Path, target_lufs: float = -16.0) -> Dict[str, float]:
    """Two-pass loudnorm (linear) to about -16 LUFS with a -1.5 dBTP ceiling, AAC 192k, 48 kHz."""
    m = tools.measure_loudness(narration)
    af = ("loudnorm=I=%g:TP=-1.5:LRA=11:measured_I=%g:measured_TP=%g:measured_LRA=%g:measured_thresh=%g:offset=%g:"
          "linear=true,alimiter=limit=0.89:level=false,aresample=48000" % (
              target_lufs, m["i"], m["tp"], m["lra"], m["thresh"], m["offset"]))
    tools.run(["-i", str(narration), "-af", af, "-ac", "2", "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
               "-y", str(out)], timeout=900)
    return m


# --------------------------------------------------------------------------- orchestration

def _credits(assets: Sequence[VisualAsset], limit: int = 6) -> List[str]:
    seen, lines = set(), []
    for a in assets:
        if a.provider == "generated" or a.media == "card":
            continue
        who = (a.author or "").strip()
        lic = (a.license or "").strip()
        if not who and not lic:
            continue
        line = "%s \u2014 %s" % (who or "Unknown", lic) if who and lic else (who or lic)
        key = line.lower()
        if key not in seen:
            seen.add(key)
            lines.append(line[:90])
        if len(lines) >= limit:
            break
    return lines


def _takeaway(script: Script) -> str:
    from ..audio.text import split_sentences
    for seg in reversed(script.segments):
        if seg.section in ("conclusion", "lessons") and seg.narration.strip():
            sents = split_sentences(seg.narration)
            if sents and len(sents[0]) <= 150:
                return sents[0]
            if seg.on_screen:
                return seg.on_screen
    return ""


def _fallback_item(parts: Path, canvases: Path, W_: int, H_: int, seg_index_: int, asset_stub: VisualAsset) -> Item:
    out = canvases / ("fallback_%03d.jpg" % seg_index_)
    if not out.exists():
        make_card_background(W_ * 2, H_ * 2, canvases / "_fb.png", line_at=0.5)
        Image.open(canvases / "_fb.png").convert("RGB").save(out, quality=92)
    return Item("image", str(out), dataclasses.replace(asset_stub, media="card", provider="generated"))


def _validate(a: VisualAsset, canvases: Path, W_: int, H_: int, notes: List[Dict[str, Any]]) -> Optional[Item]:
    """Turn one asset into a ready Item, or None (and a note) if it cannot be used."""
    try:
        if a.media == "video":
            info = tools.probe(a.path)
            v = info.get("video")
            if not v or v["width"] < 16 or v["height"] < 16 or info["duration"] < 0.3 or not tools.decodes(a.path):
                raise ValueError("unusable video stream")
            w, h = v["width"], v["height"]
            if abs(v.get("rotation", 0)) % 180 == 90:
                w, h = h, w
            return Item("video", a.path, a, w, h)
        key = hashlib.sha1(("%s|%d|%d" % (a.path, W_, H_)).encode("utf-8")).hexdigest()[:16]
        canvas = prepare_canvas(a.path, W_ * 2, H_ * 2, canvases / (key + ".jpg"))
        return Item("image", str(canvas), a)
    except Exception as exc:  # noqa: BLE001
        notes.append({"segment": a.segment, "asset": a.path, "problem": "%s: %s" % (type(exc).__name__, str(exc)[:160]),
                      "action": "dropped"})
        log.warning("Visual dropped (segment %s): %s", a.segment, exc)
        return None


def render(cfg, script: Script, clips: Sequence[AudioClip], assets: Sequence[VisualAsset], workdir) -> RenderResult:
    started = time.time()
    workdir = Path(workdir).resolve()
    parts = workdir / "parts"
    canvases = workdir / "canvases"
    for d in (workdir, parts, canvases):
        d.mkdir(parents=True, exist_ok=True)
    if not tools.has_libass():
        raise RenderError("This ffmpeg has no libass (ass filter): install a full ffmpeg build")
    fonts_link = parts / "fonts"
    if not fonts_link.exists():
        try:
            fonts_link.symlink_to(Path(cfg.fonts_dir).resolve(), target_is_directory=True)
        except OSError:
            shutil.copytree(str(cfg.fonts_dir), str(fonts_link))
    for needed in ("NotoSans-Bold.ttf", "NotoSansDevanagari-Bold.ttf"):
        if not (Path(cfg.fonts_dir) / needed).exists():
            raise RenderError("Missing font %s in %s" % (needed, cfg.fonts_dir))

    W_, H_ = int(cfg.get("video.width", 1920)), int(cfg.get("video.height", 1080))
    plan = make_plan(cfg, script, clips)
    fps = plan.fps
    lang = script.language if script.language in LABELS else "en"
    by_seg_clip = {c.segment: c for c in clips}
    for c in clips:
        if not Path(c.path).exists():
            raise RenderError("Audio file missing for segment %s: %s" % (c.segment, c.path))
    notes: List[Dict[str, Any]] = []
    by_seg_assets: Dict[int, List[VisualAsset]] = {}
    for a in assets:
        if a.path and Path(a.path).exists():
            by_seg_assets.setdefault(a.segment, []).append(dataclasses.replace(a, path=str(Path(a.path).resolve())))
        elif a.path:
            notes.append({"segment": a.segment, "asset": a.path, "problem": "file missing", "action": "dropped"})

    cues = build_cues(script, clips, plan)
    srt_path = workdir / "captions.srt"
    srt_path.write_text(srt_text(cues), encoding="utf-8")
    shade = make_shade(W_, H_, parts / "shade.png")
    total_frames = float(plan.total_frames)

    piece_files: List[Path] = []
    t_pieces = time.time()
    frame_pos = 0

    def progress(ass: AssBuilder, f0: int, f1: int) -> None:
        ass.add_bar((f1 - f0) / float(fps), f0 / total_frames, f1 / total_frames)

    # validated visuals per segment (first, so the intro can borrow a picture as its backdrop)
    seg_items: List[List[Item]] = []
    for i, seg in enumerate(script.segments):
        length_s = plan.segments[i] / float(fps)
        cap = max(1, int(length_s // MIN_VISUAL_SECONDS))
        items: List[Item] = []
        for a in by_seg_assets.get(seg.index, []):
            if len(items) >= cap:
                break
            it = _validate(a, canvases, W_, H_, notes)
            if it:
                items.append(it)
        if not items:
            stub = (by_seg_assets.get(seg.index) or [VisualAsset(seg.index, "")])[0]
            items = [_fallback_item(parts, canvases, W_, H_, seg.index, stub)]
            notes.append({"segment": seg.index, "problem": "no usable visual", "action": "branded fallback frame"})
        seg_items.append(items)

    backdrop = None
    for items in seg_items:
        for it in items:
            if it.kind == "image" and it.asset.media != "card":
                try:
                    backdrop = Image.open(it.path).convert("RGB")
                    backdrop.thumbnail((W_, H_))
                except Exception:  # noqa: BLE001
                    backdrop = None
                break
        if backdrop is not None:
            break

    # intro
    bg_intro = make_card_background(W_, H_, parts / "card_intro.png", 0.575, backdrop)
    bg_outro = make_card_background(W_, H_, parts / "card_outro.png", 0.70)
    ass = AssBuilder(W_, H_, lang)
    ilen = plan.intro / float(fps)
    ass.add_at("Title", 0.2, ilen, script.title, W_ / 2, 400, fade=(500, 400))
    subject = (script.topic.subject or "").strip()
    if subject and subject.lower() not in script.title.lower():
        ass.add_at("Sub", 0.7, ilen, subject, W_ / 2, 690, fade=(500, 400))
    ass.add_at("Credit", 0.9, ilen, str(cfg.get("channel.name", "")), W_ / 2, 960, fade=(500, 400))
    progress(ass, 0, plan.intro)
    piece_files.append(_render_card(cfg, parts, "p_intro", bg_intro, plan.intro, plan, ass.render(), 300))
    frame_pos = plan.intro

    prev_section = None
    k_run = 0
    for i, seg in enumerate(script.segments):
        label = LABELS[lang].get(seg.claim_kind) if seg.claim_kind in LABEL_KINDS else None
        length = plan.segments[i]

        def build_ass() -> AssBuilder:
            ass = AssBuilder(W_, H_, lang)
            start = plan.starts[i]
            length_s = length / float(fps)
            if cfg.get("video.burn_captions", True):
                for c in cues:
                    if c.end > start and c.start < start + length_s:
                        ass.add("Caption", max(0.0, c.start - start), min(length_s, c.end - start), c.text)
            if label:
                ass.add("Label", 0.0, length_s, label)
            if seg.section != prev_section and seg.on_screen:
                ass.add("Heading", 0.3, max(0.8, min(4.5, length_s - 0.3)), seg.on_screen, fade=(300, 400))
            progress(ass, frame_pos, frame_pos + length)
            return ass

        timeout = int(300 + 12 * length / fps)
        items = seg_items[i]
        attempts = [items,
                    [it for it in items if it.kind == "image"][:1] or None,
                    [_fallback_item(parts, canvases, W_, H_, seg.index, items[0].asset)]]
        piece = None
        for n_try, cand in enumerate(attempts):
            if not cand:
                continue
            try:
                piece = _render_piece(cfg, parts, "p_%03d" % seg.index, cand, length, plan, W_, H_, build_ass(), k_run,
                                      shade, timeout)
                if n_try:
                    notes.append({"segment": seg.index, "problem": "ffmpeg failed on the original visuals",
                                  "action": "re-rendered with %s" % ("one still" if n_try == 1 else "fallback frame")})
                break
            except tools.FFmpegError as exc:
                log.warning("Segment %s render attempt %d failed: %s", seg.index, n_try, str(exc)[:300])
                if n_try == len(attempts) - 1:
                    raise RenderError("Segment %s could not be rendered even with a fallback frame: %s" % (
                        seg.index, str(exc)[:300])) from exc
        piece_files.append(piece)
        k_run += len(items)
        prev_section = seg.section
        frame_pos += length
        log.info("rendered segment %d/%d", i + 1, len(script.segments))

    # outro / sources card
    ass = AssBuilder(W_, H_, lang)
    olen = plan.outro / float(fps)
    texts = OUTRO[lang]
    ass.add_at("CardTitle", 0.2, olen, texts["title"], W_ / 2, 120, fade=(400, 400))
    for j, line in enumerate(_credits(assets)):
        ass.add_at("Credit", 0.4, olen, line, W_ / 2, 200 + j * 46, fade=(400, 400))
    take = _takeaway(script)
    if take:
        ass.add_at("Takeaway", 0.5, olen, take, W_ / 2, 560, fade=(400, 400))
    ass.add_at("Sub", 0.4, olen, texts["note"], W_ / 2, 830, fade=(400, 400))
    ass.add_at("Sub", 0.4, olen, texts["thanks"], W_ / 2, 910, fade=(400, 400))
    progress(ass, frame_pos, plan.total_frames)
    piece_files.append(_render_card(cfg, parts, "p_outro", bg_outro, plan.outro, plan, ass.render(), 300))
    t_pieces = time.time() - t_pieces

    concat = parts / "concat.txt"
    concat.write_text("".join("file '%s'\n" % p.name for p in piece_files), encoding="utf-8")
    video_only = workdir / "video_only.mp4"
    tools.run(["-f", "concat", "-safe", "0", "-i", str(concat), "-c", "copy", "-y", str(video_only)], cwd=parts,
              timeout=900)
    if not cfg.get("video.keep_intermediates", False):
        for p in piece_files:  # bound temp disk use: pieces are no longer needed once joined
            try:
                p.unlink()
            except OSError:
                pass

    narration = build_narration(by_seg_clip, script, plan, workdir / "narration.wav")
    audio_aac = workdir / "narration.m4a"
    loud = encode_audio(narration, audio_aac)
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", script.topic.slug or "video").strip("-") or "video"
    final = workdir / ("%s.mp4" % slug)
    tools.run(["-i", str(video_only), "-i", str(audio_aac), "-map", "0:v:0", "-map", "1:a:0", "-c", "copy",
               "-movflags", "+faststart", "-y", str(final)], timeout=900)

    info = tools.probe(final)
    (workdir / "render_notes.json").write_text(json.dumps(notes, ensure_ascii=False, indent=1), encoding="utf-8")
    if not cfg.get("video.keep_intermediates", False):
        for junk in (video_only, audio_aac, narration):
            try:
                junk.unlink()
            except OSError:
                pass
        shutil.rmtree(str(canvases), ignore_errors=True)
        shutil.rmtree(str(parts), ignore_errors=True)
    LAST_STATS.clear()
    LAST_STATS.update({"total_seconds": time.time() - started, "pieces_seconds": t_pieces,
                       "video_seconds": plan.duration, "width": W_, "height": H_, "segments": len(script.segments),
                       "input_loudness": loud, "notes": notes})
    log.info("Rendered %.1fs video in %.1fs (%d visual problems handled)", plan.duration, time.time() - started,
             len(notes))
    return RenderResult(path=str(final), duration=info["duration"] or plan.duration, width=W_, height=H_,
                        srt_path=str(srt_path), chapters=chapters(script, plan))
