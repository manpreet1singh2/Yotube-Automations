"""Caption cues (sentence level, at most two lines), SRT writer and ASS documents.

Text is rendered by libass (HarfBuzz) so Devanagari is shaped correctly.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence

from ..models import AudioClip, Script
from .timeline import Plan

LABELS = {
    "en": {"prediction": "PREDICTION \u2014 not a guarantee", "possibility": "POSSIBILITY \u2014 may not happen",
           "opinion": "OPINION \u2014 not a proven fact"},
    "hi": {"prediction": "\u0905\u0928\u0941\u092e\u093e\u0928 \u2014 \u0917\u093e\u0930\u0902\u091f\u0940 \u0928\u0939\u0940\u0902",
           "possibility": "\u0938\u0902\u092d\u093e\u0935\u0928\u093e \u2014 \u091c\u093c\u0930\u0942\u0930\u0940 \u0928\u0939\u0940\u0902 \u0915\u093f \u0939\u094b",
           "opinion": "\u0930\u093e\u092f \u2014 \u0938\u093f\u0926\u094d\u0927 \u0924\u0925\u094d\u092f \u0928\u0939\u0940\u0902"},
}
OUTRO = {
    "en": {"title": "Sources and image credits", "note": "Full list of sources in the description",
           "thanks": "Thanks for watching"},
    "hi": {"title": "\u0938\u094d\u0930\u094b\u0924 \u0914\u0930 \u091a\u093f\u0924\u094d\u0930-\u0936\u094d\u0930\u0947\u092f",
           "note": "\u0938\u092d\u0940 \u0938\u094d\u0930\u094b\u0924\u094b\u0902 \u0915\u0940 \u0938\u0942\u091a\u0940 \u0935\u093f\u0935\u0930\u0923 \u092e\u0947\u0902 \u0939\u0948",
           "thanks": "\u0926\u0947\u0916\u0928\u0947 \u0915\u0947 \u0932\u093f\u090f \u0927\u0928\u094d\u092f\u0935\u093e\u0926"},
}
MAX_LINE = {"en": 42, "hi": 32}
# Devanagari has a smaller x-height than Latin at the same point size; scale it up so both look the same size.
HI_SCALE = 1.2


@dataclass
class Cue:
    start: float
    end: float
    text: str  # lines joined with "\n"


def _balance(text: str, max_line: int) -> str:
    """Break into at most two balanced lines."""
    if len(text) <= max_line:
        return text
    words = text.split(" ")
    best, best_diff = None, None
    for i in range(1, len(words)):
        a, b = " ".join(words[:i]), " ".join(words[i:])
        diff = abs(len(a) - len(b))
        if best_diff is None or diff < best_diff:
            best, best_diff = (a, b), diff
    return "%s\n%s" % best if best else text


def split_chunks(text: str, language: str) -> List[str]:
    """Split one sentence into chunks that each fit on two lines."""
    max_line = MAX_LINE.get(language, 40)
    cap = 2 * max_line
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= cap:
        return [text] if text else []
    n = int(math.ceil(len(text) / float(cap * 0.85)))
    words = text.split(" ")
    target = len(text) / float(n)
    chunks, cur = [], []
    for w in words:
        cur_len = len(" ".join(cur + [w]))
        if cur and cur_len > target * 1.1 and len(chunks) < n - 1:
            chunks.append(" ".join(cur))
            cur = []
        cur.append(w)
        # prefer breaking after punctuation once near the target
        if cur and len(" ".join(cur)) >= target * 0.8 and re.search(r"[,;:\u2014.!?\u0964]$", w) and len(chunks) < n - 1:
            chunks.append(" ".join(cur))
            cur = []
    if cur:
        chunks.append(" ".join(cur))
    return chunks


def _sentences_of(clip: AudioClip, narration: str, language: str) -> List[Dict[str, Any]]:
    if clip.sentences:
        return clip.sentences
    from ..audio.text import split_sentences
    sents = split_sentences(narration)
    total = sum(max(1, len(s)) for s in sents) or 1
    lead, tail = 0.12, 0.3
    span = max(0.1, clip.duration - lead - tail)
    out, t = [], lead
    for s in sents:
        d = span * max(1, len(s)) / total
        out.append({"text": s, "start": t, "end": t + d})
        t += d
    return out


def build_cues(script: Script, clips: Sequence[AudioClip], plan: Plan) -> List[Cue]:
    """Cues on the FINAL timeline (intro offset included)."""
    by_seg = {c.segment: c for c in clips}
    cues: List[Cue] = []
    for seg, start in zip(script.segments, plan.starts):
        clip = by_seg[seg.index]
        for sent in _sentences_of(clip, seg.narration, script.language):
            from ..audio.text import clean_text
            chunks = split_chunks(clean_text(sent["text"]), script.language)
            if not chunks:
                continue
            weights = [max(1, len(c)) for c in chunks]
            total = float(sum(weights))
            t0, t1 = float(sent["start"]), float(sent["end"])
            acc = 0.0
            for chunk, w in zip(chunks, weights):
                a = t0 + (t1 - t0) * acc / total
                acc += w
                b = t0 + (t1 - t0) * acc / total
                cues.append(Cue(start + a, start + b, _balance(chunk, MAX_LINE.get(script.language, 40))))
    # tidy: no overlaps, minimum length
    for i, c in enumerate(cues):
        nxt = cues[i + 1].start if i + 1 < len(cues) else float("inf")
        c.end = max(c.start + 0.3, min(c.end + 0.05, nxt))
        c.end = min(c.end, nxt)
    return cues


def _srt_time(t: float) -> str:
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return "%02d:%02d:%02d,%03d" % (h, m, s, ms)


def srt_text(cues: Sequence[Cue]) -> str:
    return "".join("%d\n%s --> %s\n%s\n\n" % (i, _srt_time(c.start), _srt_time(c.end), c.text)
                   for i, c in enumerate(cues, 1))


def parse_srt(text: str) -> List[Cue]:
    cues = []
    for block in re.split(r"\n\s*\n", text.strip()):
        lines = block.strip().split("\n")
        if len(lines) < 3:
            continue
        m = re.match(r"(\d+):(\d+):(\d+),(\d+) --> (\d+):(\d+):(\d+),(\d+)", lines[1])
        if not m:
            continue
        g = [int(x) for x in m.groups()]
        cues.append(Cue(g[0] * 3600 + g[1] * 60 + g[2] + g[3] / 1000.0,
                        g[4] * 3600 + g[5] * 60 + g[6] + g[7] / 1000.0, "\n".join(lines[2:])))
    return cues


# --------------------------------------------------------------------------- ASS

def _ass_time(t: float) -> str:
    t = max(0.0, t)
    cs = int(round(t * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return "%d:%02d:%02d.%02d" % (h, m, s, cs)


_LATIN_RUN = re.compile(r"[A-Za-z][A-Za-z0-9 .'&\-]*[A-Za-z0-9]|[A-Za-z]|[\u2014\u2013\u2019\u2018\u201c\u201d]+")


def _esc(text: str, devanagari: bool = False) -> str:
    from ..audio.text import _CTRL, _EMOJI
    text = _CTRL.sub(" ", _EMOJI.sub("", text.replace("\r", "")))
    text = text.replace("\\", "\u29f5").replace("{", "(").replace("}", ")")
    if devanagari:
        # the Devanagari font has no Latin letters or typographic dashes: switch font for those runs explicitly
        text = _LATIN_RUN.sub(lambda m: "{\\fnNoto Sans\\fscx90\\fscy90}%s{\\fnNoto Sans Devanagari\\fscx100\\fscy100}" % m.group(0), text)
    return text.replace("\n", "\\N")


class AssBuilder:
    def __init__(self, width: int, height: int, language: str):
        self.w, self.h = width, height
        self.deva = language == "hi"
        self.font = "Noto Sans Devanagari" if self.deva else "Noto Sans"
        self.events: List[str] = []
        s = height / 1080.0
        self.s = s
        k = HI_SCALE if self.deva else 1.0

        def style(name, size, primary, outline_c, back, outline, shadow, align, mv, ml=0, mr=0, border=1, bold=-1):
            return ("Style: %s,%s,%d,%s,&H000000FF,%s,%s,%d,0,0,0,100,100,0,0,%d,%.1f,%.1f,%d,%d,%d,%d,1" % (
                name, self.font, round(size * k * s), primary, outline_c, back, bold, border, outline * s, shadow * s,
                align, round(ml * s), round(mr * s), round(mv * s)))

        self.styles = [
            style("Caption", 54, "&H00FFFFFF", "&H00000000", "&H96000000", 3.2, 1.5, 2, 70, 140, 140),
            style("Label", 34, "&H00101010", "&H0000B4F5", "&H00000000", 10, 0, 9, 48, 40, 48, border=3),
            style("Heading", 50, "&H00FFFFFF", "&H00000000", "&H96000000", 3.0, 1.5, 7, 48, 60, 60),
            style("Title", 78, "&H00FFFFFF", "&H00000000", "&H96000000", 3.0, 2.0, 5, 0, 160, 160),
            style("Sub", 40, "&H00DCC8A0", "&H00000000", "&H96000000", 2.0, 1.0, 5, 0, 160, 160, bold=0),
            style("CardTitle", 56, "&H00FFFFFF", "&H00000000", "&H96000000", 2.5, 1.0, 5, 0, 160, 160),
            style("Chip", 24, "&H00F0F0F0", "&H00000000", "&H00000000", 6, 0, 3, 16, 24, 24, border=3, bold=0),
            style("Takeaway", 52, "&H00FFFFFF", "&H00000000", "&H96000000", 2.5, 1.0, 5, 0, 200, 200),
            style("Credit", 30, "&H00E6E6E6", "&H00000000", "&H96000000", 1.5, 0.5, 5, 0, 160, 160, bold=0),
        ]

    def add(self, style: str, start: float, end: float, text: str, fade: Optional[tuple] = None,
            extra: str = "") -> None:
        tag = ""
        if fade:
            tag = "{\\fad(%d,%d)%s}" % (fade[0], fade[1], extra)
        elif extra:
            tag = "{%s}" % extra
        self.events.append("Dialogue: 0,%s,%s,%s,,0,0,0,,%s%s" % (
            _ass_time(start), _ass_time(end), style, tag, _esc(text, self.deva)))

    def add_at(self, style: str, start: float, end: float, text: str, x: int, y: int, fade=(300, 300)) -> None:
        s = self.s
        self.events.append("Dialogue: 0,%s,%s,%s,,0,0,0,,{\\an5\\pos(%d,%d)\\fad(%d,%d)}%s" % (
            _ass_time(start), _ass_time(end), style, round(x), round(y * s), fade[0], fade[1], _esc(text, self.deva)))

    def add_bar(self, duration: float, p0: float, p1: float) -> None:
        """Thin gold progress bar along the bottom edge: grows from p0 to p1 (fractions of the whole film)."""
        h = max(2, int(round(5 * self.s)))
        w = self.w
        self.events.append(
            "Dialogue: 5,%s,%s,Caption,,0,0,0,,{\\an7\\pos(0,%d)\\bord0\\shad0\\1c&H3CB4E8&\\1a&H50&\\fscx%.2f\\t(0,%d,\\fscx%.2f)\\p1}m 0 0 l %d 0 l %d %d l 0 %d{\\p0}" % (
                _ass_time(0), _ass_time(duration), self.h - h, p0 * 100, int(duration * 1000), p1 * 100, w, w, h, h))

    def render(self) -> str:
        head = ("[Script Info]\nScriptType: v4.00+\nPlayResX: %d\nPlayResY: %d\nWrapStyle: 0\nScaledBorderAndShadow: yes\n\n"
                "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
                "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
                "Alignment, MarginL, MarginR, MarginV, Encoding\n" % (self.w, self.h))
        ev = "\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        return head + "\n".join(self.styles) + "\n" + ev + "\n".join(self.events) + "\n"
