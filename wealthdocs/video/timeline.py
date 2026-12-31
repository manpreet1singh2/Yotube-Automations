"""Timeline maths (frame-exact so audio and video never drift) and chapters."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Sequence

from ..models import AudioClip, Script

SECTION_TITLES = {
    "en": {"hook": "The hook", "intro": "Introduction", "body": "The story", "lessons": "Lessons",
           "risks": "Risks", "conclusion": "Conclusion"},
    "hi": {"hook": "शुरुआत", "intro": "परिचय", "body": "कहानी", "lessons": "सीख",
           "risks": "जोखिम", "conclusion": "निष्कर्ष"},
}


def frames(seconds: float, fps: int) -> int:
    return max(1, int(math.ceil(seconds * fps - 1e-6)))


@dataclass
class Plan:
    fps: int
    intro: int
    segments: List[int]  # frames per segment (audio clip length rounded up to whole frames)
    outro: int
    starts: List[float] = field(default_factory=list)  # seconds, per segment, on the final timeline

    @property
    def total_frames(self) -> int:
        return self.intro + sum(self.segments) + self.outro

    @property
    def duration(self) -> float:
        return self.total_frames / float(self.fps)

    @property
    def narration_start(self) -> float:
        return self.intro / float(self.fps)

    @property
    def narration_end(self) -> float:
        return (self.intro + sum(self.segments)) / float(self.fps)


def make_plan(cfg, script: Script, clips: Sequence[AudioClip]) -> Plan:
    fps = int(cfg.get("video.fps", 30))
    by_seg = {c.segment: c for c in clips}
    missing = [s.index for s in script.segments if s.index not in by_seg]
    if missing:
        raise ValueError("No audio clip for segments %s" % missing)
    seg_frames = [frames(by_seg[s.index].duration, fps) for s in script.segments]
    plan = Plan(fps=fps, intro=frames(cfg.get("duration.intro_seconds", 3.0), fps), segments=seg_frames,
                outro=frames(cfg.get("duration.outro_seconds", 4.0), fps))
    t = plan.intro
    for f in seg_frames:
        plan.starts.append(t / float(fps))
        t += f
    return plan


def split_visual_frames(total: int, n: int, xf: int) -> List[int]:
    """Frames for each of n visuals so that with n-1 crossfades of xf frames the piece is exactly `total`."""
    if n <= 1:
        return [total]
    need = total + (n - 1) * xf
    base, rem = divmod(need, n)
    return [base + (1 if i < rem else 0) for i in range(n)]


def crossfade_frames(total: int, n: int, fps: int) -> int:
    if n <= 1:
        return 0
    per = total / float(n)
    return int(max(0, min(round(0.4 * fps), per / 3.0)))


def chapters(script: Script, plan: Plan, min_len: float = 10.0) -> List[Dict[str, Any]]:
    """One chapter per section change; first at 0:00; each >= min_len (YouTube rule)."""
    lang = script.language if script.language in SECTION_TITLES else "en"
    groups: List[Dict[str, Any]] = []
    for seg, start in zip(script.segments, plan.starts):
        if groups and groups[-1]["section"] == seg.section:
            continue
        title = (seg.on_screen or "").strip() or SECTION_TITLES[lang].get(seg.section, seg.section.title())
        groups.append({"section": seg.section, "start": 0.0 if not groups else start, "title": title})
    end = plan.duration

    def merged(gs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        gs = [dict(g) for g in gs]
        while len(gs) > 1:
            short = None
            for i, g in enumerate(gs):
                nxt = gs[i + 1]["start"] if i + 1 < len(gs) else end
                if nxt - g["start"] < min_len:
                    short = i
                    break
            if short is None:
                break
            if short == 0:
                gs[1]["start"] = 0.0  # first chapter must start at 0:00
                del gs[0]
            else:
                del gs[short]  # the previous chapter absorbs it
        return gs

    out = merged(groups)
    if len(out) < 3 and plan.duration > 90:
        # YouTube wants at least three chapters: fall back to segment boundaries about every minute
        out = [{"start": 0.0, "title": groups[0]["title"] if groups else "Start", "section": ""}]
        last = 0.0
        for seg, start in zip(script.segments, plan.starts):
            if start - last >= 60 and end - start >= min_len:
                title = (seg.on_screen or "").strip() or SECTION_TITLES[lang].get(seg.section, seg.section.title())
                out.append({"start": start, "title": title, "section": seg.section})
                last = start
    return [{"start": round(g["start"], 1), "title": g["title"]} for g in out]
