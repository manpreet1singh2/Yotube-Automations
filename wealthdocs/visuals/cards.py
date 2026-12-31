"""Generated cards (Pillow): dark premium finance look, 1920x1080 PNG.

Card types: title, stat, bullets, timeline, section header, text (guaranteed fallback).
Pure white (248, 250, 252) is used only for text, so tests can find text pixels.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image, ImageChops, ImageDraw, ImageFilter

from ..models import Segment
from .text import Typeface, draw_text, fit_text, wrap

W, H = 1920, 1080
MARGIN_X, MARGIN_Y = 120, 90
TEXT = (248, 250, 252)
MUTED = (148, 163, 184)
BG_TOP, BG_BOTTOM = (13, 19, 36), (6, 9, 17)
ACCENTS = {
    "default": (245, 196, 81),   # gold
    "lessons": (45, 212, 191),   # teal
    "risks": (251, 113, 133),    # coral
}
SECTION_NAMES = {
    "en": {"hook": "The hook", "intro": "Introduction", "body": "The story", "lessons": "Lessons",
           "risks": "Risks", "conclusion": "Conclusion"},
    "hi": {"hook": "शुरुआत", "intro": "परिचय", "body": "कहानी", "lessons": "सीख",
           "risks": "जोखिम", "conclusion": "निष्कर्ष"},
}
# claim_kind -> (label per language, pill colour). Facts and lessons carry no label.
CLAIM_LABELS = {
    "prediction": ({"en": "PREDICTION", "hi": "अनुमान"}, (251, 191, 36)),
    "possibility": ({"en": "POSSIBILITY", "hi": "संभावना"}, (167, 139, 250)),
    "opinion": ({"en": "OPINION", "hi": "राय"}, (56, 189, 248)),
}
CLAIM_NOTES = {
    "prediction": {"en": "A forecast, not a certainty", "hi": "यह पूर्वानुमान है, पक्का नहीं"},
    "possibility": {"en": "One possible outcome", "hi": "एक संभावित नतीजा"},
    "opinion": {"en": "Our view, not a fact", "hi": "हमारी राय, तथ्य नहीं"},
}


def _accent(section: str) -> Tuple[int, int, int]:
    return ACCENTS.get(section, ACCENTS["default"])


@lru_cache(maxsize=8)
def _background(accent: Tuple[int, int, int]) -> Image.Image:
    grad = Image.linear_gradient("L").resize((W, H), Image.BILINEAR)
    top = Image.new("RGB", (W, H), BG_TOP)
    bottom = Image.new("RGB", (W, H), BG_BOTTOM)
    img = Image.composite(bottom, top, grad).convert("RGBA")
    # soft coloured glows
    glow = Image.radial_gradient("L").point(lambda v: int(255 * (max(0, 181 - v) / 181.0) ** 2)).resize((1500, 1500), Image.BICUBIC)
    for colour, pos, strength in (
        (accent, (W - 1000, -520), 40),
        ((56, 80, 160), (-520, H - 900), 70),
    ):
        layer = Image.new("RGBA", glow.size, colour + (0,))
        layer.putalpha(glow.point(lambda v, s=strength: v * s // 255))
        _alpha_clip(img, layer, pos)
    # fine rings and a dot grid on the right: depth without noise
    scale = 2
    deco = Image.new("RGBA", (W * scale, H * scale), (0, 0, 0, 0))
    d = ImageDraw.Draw(deco)
    cx, cy = (W - 180) * scale, (H // 2 - 60) * scale
    for i, r in enumerate((330, 470, 610, 750, 890)):
        alpha = 34 - i * 5
        d.ellipse([cx - r * scale, cy - r * scale, cx + r * scale, cy + r * scale],
                  outline=accent + (alpha,), width=2 * scale)
    for gx in range(0, 9):
        for gy in range(0, 6):
            x, y = (W - 520 + gx * 40) * scale, (H - 330 + gy * 40) * scale
            d.ellipse([x - 3, y - 3, x + 3, y + 3], fill=(148, 163, 184, 38))
    deco = deco.resize((W, H), Image.LANCZOS)
    img.alpha_composite(deco)
    return img


def _alpha_clip(img: Image.Image, layer: Image.Image, pos: Tuple[int, int]) -> None:
    x, y = pos
    sx, sy = max(0, -x), max(0, -y)
    ex, ey = min(layer.width, img.width - x), min(layer.height, img.height - y)
    if ex > sx and ey > sy:
        img.alpha_composite(layer.crop((sx, sy, ex, ey)), (x + sx, y + sy))


def _shape(img: Image.Image, draw_fn) -> None:
    """Draw semi-transparent shapes (ImageDraw overwrites alpha on RGBA images, so use a layer)."""
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    draw_fn(ImageDraw.Draw(layer))
    img.alpha_composite(layer)


class _Canvas:
    def __init__(self, cfg, language: str, section: str, claim_kind: str):
        self.cfg = cfg
        self.language = language
        self.accent = _accent(section)
        self.img = _background(self.accent).copy()
        self.bold = Typeface(language, True)
        self.reg = Typeface(language, False)
        self.latin_bold = Typeface("en", True)
        self.latin_reg = Typeface("en", False)
        self.claim_kind = claim_kind
        self._footer(section)

    # --- shared furniture ---------------------------------------------------
    def _footer(self, section: str) -> None:
        name = str(self.cfg.get("channel.name", "Wealth Stories") or "")
        y = H - MARGIN_Y - 36
        d = ImageDraw.Draw(self.img)
        d.rounded_rectangle([MARGIN_X, y + 8, MARGIN_X + 10, y + 34], radius=3, fill=self.accent)
        draw_text(self.img, (MARGIN_X + 26, y), name.upper() if self.language == "en" else name,
                  self.latin_bold if self.language == "en" else self.bold, 28, fill=MUTED)
        if self.claim_kind in CLAIM_LABELS:
            labels, colour = CLAIM_LABELS[self.claim_kind]
            self.pill(labels[self.language], colour, right=W - MARGIN_X, y=y - 6)

    def pill(self, label: str, colour, right: int, y: int) -> None:
        size = 28
        face = self.bold
        tw = int(face.width(label, size))
        note = CLAIM_NOTES.get(self.claim_kind, {}).get(self.language, "")
        nw = int(self.reg.width(note, 24)) if note else 0
        pw = tw + 56
        x1 = right
        if note:
            x1 = right - nw - 22
            draw_text(self.img, (right, y + 10), note, self.reg, 24, fill=MUTED, anchor="r")
        x0 = x1 - pw
        def shapes(d):
            d.rounded_rectangle([x0, y, x1, y + 52], radius=26, fill=colour + (46,), outline=colour + (200,), width=2)
            d.ellipse([x0 + 18, y + 20, x0 + 30, y + 32], fill=colour + (255,))
        _shape(self.img, shapes)
        draw_text(self.img, (x0 + 40, y + 7), label, face, size, fill=colour)

    def eyebrow(self, text: str, x: int, y: int) -> int:
        """Small accent heading with a short rule. Returns y below it."""
        if not text:
            return y
        d = ImageDraw.Draw(self.img)
        d.rounded_rectangle([x, y + 16, x + 56, y + 20], radius=2, fill=self.accent)
        size = 32
        face = self.bold
        text = text.upper() if self.language == "en" else text
        draw_text(self.img, (x + 76, y), text, face, size, fill=self.accent)
        return y + face.line_height(size) + 26

    def lines(self, lines: List[str], x: int, y: int, size: int, face: Typeface, fill=TEXT,
              spacing: float = 1.08, anchor: str = "l", shadow: bool = True) -> int:
        lh = face.line_height(size, spacing)
        for line in lines:
            draw_text(self.img, (x, y), line, face, size, fill=fill, anchor=anchor,
                      shadow=(10, (0, 0, 0, 150), 4) if shadow else None)
            y += lh
        return y

    def save(self, path: Path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.img.convert("RGB").save(path, "PNG", optimize=False)
        return path


def _block_height(lines: List[str], face: Typeface, size: int, spacing: float = 1.08) -> int:
    return len(lines) * face.line_height(size, spacing)


# --- card types ----------------------------------------------------------------

def text_card(cfg, text: str, language: str, out: Path, section: str = "body", claim_kind: str = "fact",
              eyebrow: Optional[str] = None) -> Path:
    c = _Canvas(cfg, language, section, claim_kind)
    face = c.bold
    max_w = 1380
    size, lines = fit_text(text, face, max_w, 560, 112, min_size=48, max_lines=5)
    if eyebrow is None:
        eyebrow = SECTION_NAMES[language].get(section, "")
    block = _block_height(lines, face, size) + 90
    y = max(MARGIN_Y + 20, (H - 120 - block) // 2)
    y = c.eyebrow(eyebrow, MARGIN_X + 40, y) + 10
    c.lines(lines, MARGIN_X + 40, y, size, face, spacing=1.1)
    return c.save(out)


def title_card(cfg, title: str, subtitle: str, language: str, out: Path, section: str = "hook",
               claim_kind: str = "fact") -> Path:
    c = _Canvas(cfg, language, section, claim_kind)
    face = c.bold
    size, lines = fit_text(title, face, 1460, 480, 128, min_size=54, max_lines=4)
    sub_size, sub_lines = (0, [])
    if subtitle:
        sub_size, sub_lines = fit_text(subtitle, c.reg, 1360, 160, 46, min_size=30, max_lines=2)
    total = _block_height(lines, face, size, 1.1) + 70 + (_block_height(sub_lines, c.reg, sub_size) + 20 if sub_lines else 0)
    y = max(MARGIN_Y + 10, (H - 120 - total) // 2)
    y = c.lines(lines, MARGIN_X + 40, y, size, face, spacing=1.1)
    ImageDraw.Draw(c.img).rounded_rectangle([MARGIN_X + 40, y + 16, MARGIN_X + 40 + 240, y + 24], radius=4, fill=c.accent)
    if sub_lines:
        c.lines(sub_lines, MARGIN_X + 40, y + 60, sub_size, c.reg, fill=MUTED, shadow=False)
    return c.save(out)


def section_card(cfg, section: str, heading: str, language: str, out: Path, number: int = 0) -> Path:
    c = _Canvas(cfg, language, section, "fact")
    name = SECTION_NAMES[language].get(section, section)
    y0 = 300
    if number:
        draw_text(c.img, (MARGIN_X + 40, y0 - 60), f"{number:02d}", c.latin_bold, 220, fill=c.accent + (60,))
    c.eyebrow(name, MARGIN_X + 40, y0 + 160)
    size, lines = fit_text(heading or name, c.bold, 1380, 300, 104, min_size=48, max_lines=3)
    c.lines(lines, MARGIN_X + 40, y0 + 240, size, c.bold, spacing=1.1)
    return c.save(out)


def stat_card(cfg, value: str, label: str, heading: str, language: str, out: Path,
              section: str = "body", claim_kind: str = "fact") -> Path:
    c = _Canvas(cfg, language, section, claim_kind)
    face = c.latin_bold if _ascii_mostly(value) else c.bold
    vsize, vlines = fit_text(value, face, 1500, 330, 300, min_size=90, max_lines=2, spacing=1.0)
    lsize, llines = fit_text(label, c.reg, 1280, 260, 60, min_size=34, max_lines=3)
    head_h = 0
    total = _block_height(vlines, face, vsize, 1.0) + 40 + _block_height(llines, c.reg, lsize, 1.12)
    y = max(MARGIN_Y + 30, (H - 140 - total) // 2)
    if heading:
        y = max(MARGIN_Y + 20, y - 30)
        y = c.eyebrow(heading, MARGIN_X + 40, y - 20)
    y = c.lines(vlines, MARGIN_X + 40, y, vsize, face, fill=c.accent, spacing=1.0)
    ImageDraw.Draw(c.img).rounded_rectangle([MARGIN_X + 40, y + 10, MARGIN_X + 40 + 160, y + 16], radius=3, fill=c.accent)
    c.lines(llines, MARGIN_X + 40, y + 40, lsize, c.reg, spacing=1.12)
    return c.save(out)


def bullets_card(cfg, title: str, items: List[str], language: str, out: Path,
                 section: str = "body", claim_kind: str = "fact") -> Path:
    items = [str(i) for i in items if str(i).strip()][:6] or [title]
    c = _Canvas(cfg, language, section, claim_kind)
    tsize, tlines = fit_text(title, c.bold, 1500, 200, 80, min_size=44, max_lines=2)
    title_h = _block_height(tlines, c.bold, tsize) + 50
    gap = 22
    size = 56
    wrapped: List[List[str]] = []
    avail = H - 2 * MARGIN_Y - 40 - title_h
    while size >= 30:
        wrapped = [wrap(it, c.bold, size, 1330) for it in items]
        used = sum(len(w) * c.bold.line_height(size, 1.05) for w in wrapped) + gap * (len(items) - 1)
        if used <= avail and all(len(w) <= 3 for w in wrapped):
            break
        size -= 2
    used = sum(len(w) * c.bold.line_height(size, 1.05) for w in wrapped) + gap * (len(items) - 1)
    top = max(MARGIN_Y + 20, (H - 100 - title_h - used) // 2)
    y = c.lines(tlines, MARGIN_X + 40, top, tsize, c.bold, spacing=1.08)
    d = ImageDraw.Draw(c.img)
    d.rounded_rectangle([MARGIN_X + 40, y + 8, MARGIN_X + 40 + 180, y + 14], radius=3, fill=c.accent)
    y += 50
    for idx, lines in enumerate(wrapped):
        lh = c.bold.line_height(size, 1.05)
        r = 26
        cy = y + lh // 2 + (4 if language == "hi" else 2)
        d.ellipse([MARGIN_X + 40, cy - r, MARGIN_X + 40 + 2 * r, cy + r], fill=c.accent + (255,))
        num = str(idx + 1)
        nw = c.latin_bold.width(num, 30)
        draw_text(c.img, (MARGIN_X + 40 + r - nw / 2, cy - c.latin_bold.line_height(30) / 2 + 3), num,
                  c.latin_bold, 30, fill=(12, 16, 28))
        for line in lines:
            draw_text(c.img, (MARGIN_X + 130, y), line, c.bold, size, fill=TEXT,
                      shadow=(8, (0, 0, 0, 140), 3))
            y += lh
        y += gap
    return c.save(out)


def timeline_card(cfg, title: str, items: List[Dict[str, str]], language: str, out: Path,
                  section: str = "body", claim_kind: str = "fact") -> Path:
    items = [i for i in items if isinstance(i, dict)][:6] or [{"year": "", "text": title}]
    c = _Canvas(cfg, language, section, claim_kind)
    top = MARGIN_Y + 30
    y = top
    if title:
        tsize, tlines = fit_text(title, c.bold, 1560, 170, 72, min_size=40, max_lines=2)
        top += max(0, (H - 2 * MARGIN_Y - _block_height(tlines, c.bold, tsize) - 190 - 300) // 3)
        y = c.lines(tlines, MARGIN_X + 40, top, tsize, c.bold)
    n = len(items)
    span = W - 2 * MARGIN_X - 80
    col = span // n
    line_y = y + 190
    _shape(c.img, lambda dd: dd.rounded_rectangle(
        [MARGIN_X + 40, line_y - 3, MARGIN_X + 40 + span, line_y + 3], radius=3, fill=c.accent + (110,)))
    d = ImageDraw.Draw(c.img)
    ysz = 66 if n <= 4 else 54
    tsz = 36 if n <= 4 else 30
    for i, item in enumerate(items):
        x = MARGIN_X + 40 + i * col
        year = str(item.get("year", ""))
        text = str(item.get("text", ""))
        ysize = ysz
        while c.latin_bold.width(year, ysize) > col - 30 and ysize > 28:
            ysize -= 2
        draw_text(c.img, (x, line_y - 40 - c.latin_bold.line_height(ysize)), year, c.latin_bold, ysize,
                  fill=c.accent)
        d.ellipse([x, line_y - 14, x + 28, line_y + 14], fill=c.accent + (255,))
        d.ellipse([x + 8, line_y - 6, x + 20, line_y + 6], fill=BG_BOTTOM + (255,))
        size = tsz
        lines = wrap(text, c.bold, size, col - 36)
        while (len(lines) > 7 or len(lines) * c.bold.line_height(size, 1.1) > H - MARGIN_Y - 110 - (line_y + 50)) \
                and size > 24:
            size -= 2
            lines = wrap(text, c.bold, size, col - 36)
        c.lines(lines, x, line_y + 50, size, c.bold, spacing=1.1, shadow=False)
    return c.save(out)


def _ascii_mostly(s: str) -> bool:
    return sum(1 for ch in s if ord(ch) < 0x0900) >= len(s) / 2


# --- dispatcher --------------------------------------------------------------

def fallback_text(seg: Segment) -> str:
    if seg.on_screen.strip():
        return seg.on_screen.strip()
    first = seg.narration.strip().split("।")[0].split(". ")[0].strip()
    words = first.split()
    return " ".join(words[:12]) + ("\u2026" if len(words) > 12 else "")


def data_card(cfg, seg: Segment, language: str, out: Path) -> Optional[Path]:
    """Render the segment's ``card`` spec if it has a valid one."""
    card = seg.card
    if not isinstance(card, dict):
        return None
    kind = card.get("type")
    try:
        if kind == "stat" and card.get("value"):
            return stat_card(cfg, str(card["value"]), str(card.get("label", "")), seg.on_screen, language, out,
                             seg.section, seg.claim_kind)
        if kind == "bullets" and card.get("items"):
            return bullets_card(cfg, str(card.get("title") or seg.on_screen), list(card["items"]), language, out,
                                seg.section, seg.claim_kind)
        if kind == "timeline" and card.get("items"):
            return timeline_card(cfg, str(card.get("title") or seg.on_screen), list(card["items"]), language, out,
                                 seg.section, seg.claim_kind)
        from . import cards_more as more
        if kind == "lesson" and card.get("title"):
            return more.lesson_card(cfg, int(card.get("number") or 0), str(card["title"]), str(card.get("text", "")),
                                    language, out, claim_kind=seg.claim_kind)
        if kind == "risk" and card.get("title"):
            return more.risk_card(cfg, str(card["title"]), str(card.get("text", "")), language, out, seg.claim_kind)
        if kind == "comparison" and isinstance(card.get("left"), dict) and isinstance(card.get("right"), dict):
            return more.comparison_card(cfg, str(card.get("title", "")), card["left"], card["right"], language, out,
                                        seg.section, seg.claim_kind)
        if kind == "chart" and isinstance(card.get("items"), list):
            return more.chart_card(cfg, str(card.get("title", "")), card["items"], str(card.get("unit", "")),
                                   str(card.get("kind", "bar")), language, out, seg.section, seg.claim_kind)
    except Exception:  # a malformed card must never break the video
        return None
    return None


def key_lines(narration: str, limit: int = 18) -> List[str]:
    """Short on-screen lines taken from the narration sentences (used when a long segment
    needs more than one generated card)."""
    import re
    parts = [p.strip() for p in re.split(r"(?<=[.!?\u0964])\s+", narration.strip()) if p.strip()]
    out = []
    for p in parts:
        words = p.split()
        if len(words) > limit:
            cut = " ".join(words[:limit])
            m = max(cut.rfind(","), cut.rfind(";"), cut.rfind("\u2014"))
            cut = cut[:m] if m > len(cut) // 2 else cut
            p = cut.rstrip(",;\u2014 ") + "\u2026"
        if len(p.split()) >= 3:
            out.append(p)
    return out


def segment_card(cfg, seg: Segment, language: str, out: Path) -> Path:
    """Best generated card for a segment: its data card, a title card, or a text card."""
    made = data_card(cfg, seg, language, out)
    if made:
        return made
    text = fallback_text(seg)
    if seg.visual_kind == "title":
        return title_card(cfg, text, "", language, out, seg.section, seg.claim_kind)
    return text_card(cfg, text, language, out, seg.section, seg.claim_kind)
