"""Post-render checks on the real file."""
from __future__ import annotations

from pathlib import Path
from typing import List, Sequence

from ..models import AudioClip, Check, RenderResult, Script, VisualAsset
from . import tools
from .captions import parse_srt
from .timeline import make_plan


def verify(cfg, result: RenderResult, script: Script, clips: Sequence[AudioClip],
           assets: Sequence[VisualAsset]) -> List[Check]:
    checks: List[Check] = []
    path = Path(result.path)
    lo, hi = cfg.get("duration.min", 480), cfg.get("duration.max", 600)
    plan = make_plan(cfg, script, clips)
    exp_w, exp_h = int(cfg.get("video.width", 1920)), int(cfg.get("video.height", 1080))

    if not path.exists() or path.stat().st_size < 1000:
        return [Check("video_file_exists", False, "missing or empty: %s" % path)]
    try:
        info = tools.probe(path)
    except Exception as exc:  # noqa: BLE001
        return [Check("video_file_decodes", False, "cannot probe: %s" % exc)]
    proc = tools.run(["-v", "error", "-i", str(path), "-f", "null", "-"], check=False)
    errs = [l for l in proc.stderr.splitlines() if l.strip()]
    checks.append(Check("video_file_decodes", proc.returncode == 0 and not errs,
                        "; ".join(errs[:3]) or "decoded cleanly"))

    dur = info["duration"]
    checks.append(Check("video_duration_in_range", lo <= dur <= hi, "%.1fs (allowed %s-%ss)" % (dur, lo, hi)))
    checks.append(Check("video_matches_timeline", abs(dur - plan.duration) <= 1.0,
                        "file %.2fs vs planned %.2fs" % (dur, plan.duration)))

    v, a = info["video"], info["audio"]
    ok_v = bool(v) and v["codec"] == "h264" and (v["width"], v["height"]) == (exp_w, exp_h) \
        and v["pix_fmt"] == "yuv420p" and abs(v["fps"] - plan.fps) < 0.5
    checks.append(Check("video_stream_ok", ok_v, str(v)))
    ok_a = bool(a) and a["codec"] == "aac" and a["sample_rate"] == 48000
    checks.append(Check("audio_stream_ok", ok_a, str(a)))
    if v and a and v.get("duration") and a.get("duration"):
        checks.append(Check("audio_video_in_sync", abs(v["duration"] - a["duration"]) <= 0.15,
                            "video %.3fs, audio %.3fs" % (v["duration"], a["duration"])))

    # silence inside the narration (intro and outro cards are silent on purpose)
    n0, n1 = plan.narration_start + 0.3, plan.narration_end - 0.3
    gaps = [s for s in tools.detect_silence(path, -45.0, 3.0)
            if min(s["end"], n1) - max(s["start"], n0) > 3.0]
    checks.append(Check("no_long_silence_in_narration", not gaps,
                        "silent gaps: %s" % [(round(g["start"], 1), round(min(g["end"], dur), 1)) for g in gaps[:4]]
                        if gaps else "none over 3 s"))

    black = tools.detect_black(path, 2.0)
    checks.append(Check("no_black_frames", not black, "black runs: %s" % black[:3] if black else "none over 2 s"))

    try:
        loud = tools.measure_loudness(path)
        checks.append(Check("audio_loudness_ok", -19.0 <= loud["i"] <= -13.0 and loud["tp"] <= -0.5,
                            "%.1f LUFS, true peak %.1f dBTP" % (loud["i"], loud["tp"])))
    except Exception as exc:  # noqa: BLE001
        checks.append(Check("audio_loudness_ok", False, str(exc)))

    srt = Path(result.srt_path) if result.srt_path else None
    if cfg.get("video.burn_captions", True) or srt:
        if not srt or not srt.exists():
            checks.append(Check("captions_cover_narration", False, "no SRT file"))
        else:
            cues = parse_srt(srt.read_text(encoding="utf-8"))
            speech = sum((s["end"] - s["start"]) for c in clips for s in c.sentences) or \
                sum(c.duration for c in clips) * 0.85
            covered = sum(c.end - c.start for c in cues)
            span_ok = bool(cues) and cues[0].start <= plan.narration_start + 6 and cues[-1].end >= plan.narration_end - 6 \
                and cues[-1].end <= dur + 0.5
            ratio = covered / speech if speech else 0
            checks.append(Check("captions_cover_narration", span_ok and ratio >= 0.7,
                                "%d cues, covering %.0f%% of speech, %.1f-%.1fs" % (
                                    len(cues), ratio * 100, cues[0].start if cues else 0, cues[-1].end if cues else 0)))

    have = {x.segment for x in assets if Path(x.path).exists()}
    miss = [s.index for s in script.segments if s.index not in have]
    checks.append(Check("every_segment_has_visual", not miss, "missing: %s" % miss if miss else "all segments covered"))

    notes_file = path.parent / "render_notes.json"
    if notes_file.exists():
        try:
            import json
            notes = json.loads(notes_file.read_text(encoding="utf-8"))
        except ValueError:
            notes = []
        checks.append(Check("visual_fallbacks_used", not notes,
                            "%d visuals dropped or replaced: %s" % (len(notes), "; ".join(
                                "seg %s %s (%s)" % (n.get("segment"), n.get("problem", "")[:60], n.get("action")) for n in notes[:4]))
                            if notes else "none", blocking=False))

    ch = result.chapters
    ok = bool(ch) and abs(ch[0]["start"]) < 0.01 and all(
        (ch[i + 1]["start"] if i + 1 < len(ch) else dur) - c["start"] >= 10 for i, c in enumerate(ch))
    checks.append(Check("chapters_valid", ok, "%d chapters" % len(ch), blocking=False))
    checks.append(Check("youtube_chapters_min_three", len(ch) >= 3, "%d chapters" % len(ch), blocking=False))
    return checks
