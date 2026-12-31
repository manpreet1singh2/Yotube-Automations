"""Render the video with ffmpeg: per-segment pieces (stream-copied together), one normalised audio track."""
from __future__ import annotations

import dataclasses
import hashlib
import logging
import shutil
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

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


class RenderError(RuntimeError):
    pass


# --------------------------------------------------------------------------- picture preparation

def _is_wide_enough(w: int, h: int, out_w: int) -> bool:
    """True if the picture can simply fill the frame (cover-crop) without looking stretched or tiny."""
    if w <= 0 or h <= 0:
        return False
    ar = w / float(h)
    return 1.45 <= ar <= 2.2 and w >= 0.5 * out_w


def prepare_canvas(src: str, cw: int, ch: int, out: Path) -> Path:
    """Build a cw x ch canvas: cover-crop for good 16:9-ish pictures, otherwise the picture fitted over a
    blurred, darkened enlarged copy of itself. The Ken Burns move is applied to this canvas."""
    if out.exists():
        return out
    im = ImageOps.exif_transpose(Image.open(src)).convert("RGB")
    w, h = im.size
    if _is_wide_enough(w, h, cw // 2):
        im = ImageOps.fit(im, (cw, ch), Image.LANCZOS, centering=(0.5, 0.5))
        im.save(out, quality=93)
        return out
    bg = ImageOps.fit(im, (max(16, cw // 8), max(9, ch // 8)), Image.BILINEAR)
    bg = bg.filter(ImageFilter.GaussianBlur(3)).resize((cw, ch), Image.BICUBIC)
    bg = Image.eval(bg, lambda v: int(v * 0.5))
    scale = max(0.05, min(cw * 0.9 / w, ch * 0.92 / h, 2.2 * cw / 1920.0 * 0.5 * 2))
    fg = im.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.LANCZOS)
    bg.paste(fg, ((cw - fg.width) // 2, (ch - fg.height) // 2))
    bg.save(out, quality=93)
    return out


def make_card_background(width: int, height: int, out: Path) -> Path:
    img = Image.new("RGB", (width, height))
    top, bottom = (40, 64, 118), (22, 36, 72)
    px = ImageDraw.Draw(img)
    for y in range(height):
        f = y / float(height - 1)
        px.line([(0, y), (width, y)], fill=tuple(int(top[i] + (bottom[i] - top[i]) * f) for i in range(3)))
    d = ImageDraw.Draw(img)
    bar = max(2, height // 180)
    d.rectangle([width // 2 - width // 10, int(height * 0.62), width // 2 + width // 10, int(height * 0.62) + bar],
                fill=(232, 178, 60))
    img.save(out)
    return out


# --------------------------------------------------------------------------- ffmpeg pieces

def _encode_args(cfg) -> List[str]:
    fps = int(cfg.get("video.fps", 30))
    preset = cfg.get("video.preset", "veryfast")
    crf = str(cfg.get("video.crf", 20))
    maxrate = cfg.get("video.maxrate", "10M")
    return ["-c:v", "libx264", "-preset", preset, "-crf", crf, "-maxrate", maxrate, "-bufsize", "20M",
            "-profile:v", "high", "-level", "4.2", "-pix_fmt", "yuv420p", "-r", str(fps),
            "-g", str(fps * 2), "-bf", "2", "-an"]


def _ken_burns(k: int, frames: int, card: bool) -> str:
    """zoompan expression set for visual number k. Runs on a 2x canvas, so rounding steps are half a pixel."""
    z = 0.025 if card else ZOOM
    n = max(1, frames)
    mode = k % 4
    if mode == 0:     # slow zoom in, centred
        return "z='1+%.4f*on/%d':x='(iw-iw/zoom)/2':y='(ih-ih/zoom)/2'" % (z, n)
    if mode == 1:     # pan left to right
        return "z='1+%.4f':x='(iw-iw/zoom)*on/%d':y='(ih-ih/zoom)/2'" % (z * 1.2, n)
    if mode == 2:     # zoom out
        return "z='1+%.4f-%.4f*on/%d':x='(iw-iw/zoom)/2':y='(ih-ih/zoom)/2'" % (z, z, n)
    return "z='1+%.4f':x='(iw-iw/zoom)*(1-on/%d)':y='(ih-ih/zoom)/2'" % (z * 1.2, n)


def _video_fit(k: int, w: int, h: int, src_w: int, src_h: int) -> str:
    if _is_wide_enough(src_w, src_h, w):
        return "scale=%d:%d:force_original_aspect_ratio=increase,crop=%d:%d" % (w, h, w, h)
    return ("split[a%d][b%d];[a%d]scale=%d:%d:force_original_aspect_ratio=increase,crop=%d:%d,"
            "scale=%d:-2,boxblur=3:1,scale=%d:%d,eq=brightness=-0.2[bg%d];"
            "[b%d]scale=%d:%d:force_original_aspect_ratio=decrease[fg%d];[bg%d][fg%d]overlay=(W-w)/2:(H-h)/2" % (
                k, k, k, w, h, w, h, max(16, w // 8), w, h, k, k, int(w * 0.9), int(h * 0.92), k, k, k))


def _piece_ass_events(ass: AssBuilder, cfg, script: Script, seg, seg_idx: int, plan: Plan, cues, label: Optional[str],
                      show_heading: bool) -> None:
    start = plan.starts[seg_idx]
    length = plan.segments[seg_idx] / float(plan.fps)
    if cfg.get("video.burn_captions", True):
        for c in cues:
            if c.end > start and c.start < start + length:
                ass.add("Caption", max(0.0, c.start - start), min(length, c.end - start), c.text)
    if label:
        ass.add("Label", 0.0, length, label)
    if show_heading and seg.on_screen:
        ass.add("Heading", 0.3, max(0.8, min(4.5, length - 0.3)), seg.on_screen, fade=(300, 400))


def _render_segment(cfg, parts: Path, canvases: Path, name: str, vis: List[VisualAsset], length: int, plan: Plan,
                    W_: int, H_: int, ass_text: str) -> Path:
    fps = plan.fps
    n = len(vis)
    xf = crossfade_frames(length, n, fps)
    per = split_visual_frames(length, n, xf)
    ass_path = parts / (name + ".ass")
    ass_path.write_text(ass_text, encoding="utf-8")
    inputs: List[str] = []
    filt: List[str] = []
    for k, (a, f) in enumerate(zip(vis, per)):
        if a.media == "video":
            inputs += ["-stream_loop", "-1", "-t", "%.3f" % (f / float(fps) + 1.0), "-i", a.path]
            sw, sh = a.width, a.height
            if not sw or not sh:
                info = tools.probe(a.path)
                sw, sh = (info["video"] or {}).get("width", 0), (info["video"] or {}).get("height", 0)
            filt.append("[%d:v]fps=%d,%s,setsar=1,trim=end_frame=%d,setpts=PTS-STARTPTS,format=yuv420p[v%d]" % (
                k, fps, _video_fit(k, W_, H_, sw, sh), f, k))
        else:
            key = hashlib.sha1(("%s|%d|%d" % (a.path, W_, H_)).encode()).hexdigest()[:16]
            canvas = prepare_canvas(a.path, W_ * 2, H_ * 2, canvases / (key + ".jpg"))
            inputs += ["-i", str(canvas)]
            filt.append("[%d:v]zoompan=%s:d=%d:s=%dx%d:fps=%d,setsar=1,format=yuv420p[v%d]" % (
                k, _ken_burns(k, f, a.media == "card"), f, W_, H_, fps, k))
    cur = "v0"
    acc = per[0]
    for k in range(1, n):
        off = (acc - xf) / float(fps)
        filt.append("[%s][v%d]xfade=transition=fade:duration=%.4f:offset=%.4f[x%d]" % (cur, k, xf / float(fps), off, k))
        cur = "x%d" % k
        acc = acc - xf + per[k]
    filt.append("[%s]ass=filename=%s:fontsdir=fonts:shaping=complex,format=yuv420p[vout]" % (cur, ass_path.name))
    out = parts / (name + ".mp4")
    tools.run(inputs + ["-filter_complex", ";".join(filt), "-map", "[vout]", "-frames:v", str(length)]
              + _encode_args(cfg) + ["-y", str(out)], cwd=parts)
    return out


def _render_card(cfg, parts: Path, name: str, bg: Path, length: int, plan: Plan, ass_text: str) -> Path:
    ass_path = parts / (name + ".ass")
    ass_path.write_text(ass_text, encoding="utf-8")
    out = parts / (name + ".mp4")
    tools.run(["-loop", "1", "-framerate", str(plan.fps), "-i", str(bg),
               "-vf", "ass=filename=%s:fontsdir=fonts:shaping=complex,format=yuv420p" % ass_path.name,
               "-frames:v", str(length)] + _encode_args(cfg) + ["-y", str(out)], cwd=parts)
    return out


# --------------------------------------------------------------------------- audio

def build_narration(clips_by_seg: Dict[int, AudioClip], script: Script, plan: Plan, out: Path) -> Path:
    import numpy as np
    fps = plan.fps
    pieces = [W.silence(plan.intro / float(fps))]
    for seg, frames in zip(script.segments, plan.segments):
        n = int(round(frames * W.SR / float(fps)))
        x, sr = W.read_wav(Path(clips_by_seg[seg.index].path).resolve())
        if sr != W.SR:
            x = W.resample(x, sr, W.SR)
        x = x[:n] if len(x) >= n else np.concatenate([x, np.zeros(n - len(x), dtype=np.float32)])
        pieces.append(x.astype(np.float32))
    pieces.append(W.silence(plan.outro / float(fps)))
    W.write_wav(out, np.concatenate(pieces))
    return out


def encode_audio(narration: Path, out: Path, target_lufs: float = -16.0) -> Dict[str, float]:
    """Two-pass loudnorm (linear) to about -16 LUFS with a -1.5 dBTP ceiling, AAC 192k, 48 kHz."""
    m = tools.measure_loudness(narration)
    af = ("loudnorm=I=%g:TP=-1.5:LRA=11:measured_I=%g:measured_TP=%g:measured_LRA=%g:measured_thresh=%g:offset=%g:"
          "linear=true,alimiter=limit=0.89:level=false,aresample=48000" % (
              target_lufs, m["i"], m["tp"], m["lra"], m["thresh"], m["offset"]))
    tools.run(["-i", str(narration), "-af", af, "-ac", "2", "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
               "-y", str(out)])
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


def render(cfg, script: Script, clips: Sequence[AudioClip], assets: Sequence[VisualAsset], workdir) -> RenderResult:
    started = time.time()
    workdir = Path(workdir).resolve()
    parts = workdir / "parts"
    canvases = workdir / "canvases"
    for d in (workdir, parts, canvases):
        d.mkdir(parents=True, exist_ok=True)
    if not tools.has_libass():
        raise RenderError("This ffmpeg has no libass (subtitles filter): install a full ffmpeg build")
    fonts_link = parts / "fonts"
    if not fonts_link.exists():
        try:
            fonts_link.symlink_to(Path(cfg.fonts_dir).resolve(), target_is_directory=True)
        except OSError:
            shutil.copytree(str(cfg.fonts_dir), str(fonts_link))

    W_, H_ = int(cfg.get("video.width", 1920)), int(cfg.get("video.height", 1080))
    plan = make_plan(cfg, script, clips)
    fps = plan.fps
    lang = script.language if script.language in LABELS else "en"
    by_seg_clip = {c.segment: c for c in clips}
    by_seg_assets: Dict[int, List[VisualAsset]] = {}
    for a in assets:
        if Path(a.path).exists():
            by_seg_assets.setdefault(a.segment, []).append(dataclasses.replace(a, path=str(Path(a.path).resolve())))
    missing = [s.index for s in script.segments if not by_seg_assets.get(s.index)]
    if missing:
        raise RenderError("Segments without any visual: %s" % missing)

    cues = build_cues(script, clips, plan)
    srt_path = workdir / "captions.srt"
    srt_path.write_text(srt_text(cues), encoding="utf-8")

    piece_files: List[Path] = []
    t_pieces = time.time()
    # intro
    bg = make_card_background(W_, H_, parts / "card_bg.png")
    ass = AssBuilder(W_, H_, lang)
    ilen = plan.intro / float(fps)
    ass.add("Title", 0.2, ilen, script.title, fade=(500, 400))
    ass.add_at("Sub", 0.6, ilen, str(cfg.get("channel.name", "")), W_ / 2, 800, fade=(500, 400))
    piece_files.append(_render_card(cfg, parts, "p_intro", bg, plan.intro, plan, ass.render()))

    prev_section = None
    for i, seg in enumerate(script.segments):
        ass = AssBuilder(W_, H_, lang)
        label = LABELS[lang].get(seg.claim_kind) if seg.claim_kind in LABEL_KINDS else None
        _piece_ass_events(ass, cfg, script, seg, i, plan, cues, label, show_heading=(seg.section != prev_section))
        prev_section = seg.section
        piece_files.append(_render_segment(cfg, parts, canvases, "p_%03d" % seg.index, by_seg_assets[seg.index],
                                           plan.segments[i], plan, W_, H_, ass.render()))
        log.info("rendered segment %d/%d", i + 1, len(script.segments))

    # outro / sources card
    ass = AssBuilder(W_, H_, lang)
    olen = plan.outro / float(fps)
    texts = OUTRO[lang]
    ass.add_at("CardTitle", 0.2, olen, texts["title"], W_ / 2, 190, fade=(400, 400))
    for j, line in enumerate(_credits(assets)):
        ass.add_at("Credit", 0.4, olen, line, W_ / 2, 300 + j * 56, fade=(400, 400))
    ass.add_at("Sub", 0.4, olen, texts["note"], W_ / 2, 800, fade=(400, 400))
    ass.add_at("Sub", 0.4, olen, texts["thanks"], W_ / 2, 880, fade=(400, 400))
    piece_files.append(_render_card(cfg, parts, "p_outro", bg, plan.outro, plan, ass.render()))
    t_pieces = time.time() - t_pieces

    concat = parts / "concat.txt"
    concat.write_text("".join("file '%s'\n" % p.name for p in piece_files), encoding="utf-8")
    video_only = workdir / "video_only.mp4"
    tools.run(["-f", "concat", "-safe", "0", "-i", str(concat), "-c", "copy", "-y", str(video_only)], cwd=parts)

    narration = build_narration(by_seg_clip, script, plan, workdir / "narration.wav")
    audio_aac = workdir / "narration.m4a"
    loud = encode_audio(narration, audio_aac)
    slug = script.topic.slug or "video"
    final = workdir / ("%s.mp4" % slug)
    tools.run(["-i", str(video_only), "-i", str(audio_aac), "-map", "0:v:0", "-map", "1:a:0", "-c", "copy",
               "-movflags", "+faststart", "-y", str(final)])

    info = tools.probe(final)
    LAST_STATS.clear()
    LAST_STATS.update({"total_seconds": time.time() - started, "pieces_seconds": t_pieces,
                       "video_seconds": plan.duration, "width": W_, "height": H_, "segments": len(script.segments),
                       "input_loudness": loud})
    log.info("Rendered %.1fs video in %.1fs", plan.duration, time.time() - started)
    return RenderResult(path=str(final), duration=info["duration"] or plan.duration, width=W_, height=H_,
                        srt_path=str(srt_path), chapters=chapters(script, plan))
