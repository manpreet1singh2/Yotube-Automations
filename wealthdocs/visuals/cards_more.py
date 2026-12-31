"""Extra card designs that add information: icon heading, lesson, risk, comparison, chart, and
auto cards pulled from the narration (a year or a number).

Accepted ``Segment.card`` shapes (existing ones are unchanged, see cards.data_card):
  {"type": "lesson", "number": 1, "title": "...", "text": "optional one short line"}
  {"type": "risk", "title": "...", "text": "optional one short line"}
  {"type": "comparison", "title": "optional",
   "left":  {"label": "Before", "value": "$1 million", "note": "optional"},
   "right": {"label": "After",  "value": "$100 million", "note": "optional"}}
  {"type": "chart", "kind": "bar" | "line", "title": "Revenue", "unit": "$B",
   "items": [{"label": "2019", "value": 12.5}, ...]}        # 2 to 8 numeric items
"""
from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image, ImageDraw

from . import cards
from .cards import (H, MARGIN_X, MARGIN_Y, MUTED, TEXT, W, _Canvas, _block_height, _shape, SECTION_NAMES)
from .text import draw_text, fit_text, wrap

LABELS = {
    "lesson": {"en": "Lesson", "hi": "सीख"},
    "risk": {"en": "Risk", "hi": "जोखिम"},
    "vs": {"en": "VS", "hi": "बनाम"},
}
CORAL = cards.ACCENTS["risks"]


# --- icons -----------------------------------------------------------------------------

def _icon_layer(kind: str, colour: Tuple[int, int, int], px: int) -> Image.Image:
    """Flat icon on a transparent square of ``px`` pixels (drawn 4x then reduced)."""
    S = 400
    im = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    c = colour + (255,)
    clear = (0, 0, 0, 0)
    u = S / 100.0

    def R(x0, y0, x1, y1):
        return [x0 * u, y0 * u, x1 * u, y1 * u]

    if kind == "person":
        d.ellipse(R(34, 14, 66, 46), fill=c)
        d.ellipse(R(18, 54, 82, 130), fill=c)
    elif kind == "company":
        d.rectangle(R(28, 14, 70, 92), fill=c)
        d.rectangle(R(10, 46, 28, 92), fill=c)
        d.rectangle(R(70, 36, 90, 92), fill=c)
        for gy in range(4):
            for gx in range(3):
                d.rectangle(R(34 + gx * 12, 22 + gy * 16, 41 + gx * 12, 31 + gy * 16), fill=clear)
        d.rectangle(R(44, 76, 54, 92), fill=clear)
    elif kind == "place":
        d.ellipse(R(26, 8, 74, 56), fill=c)
        d.polygon([(27 * u, 40 * u), (73 * u, 40 * u), (50 * u, 94 * u)], fill=c)
        d.ellipse(R(40, 22, 60, 42), fill=clear)
    elif kind == "industry":
        cx = cy = 50 * u
        for i in range(8):
            a = math.radians(i * 45)
            ca, sa = math.cos(a), math.sin(a)
            hw, r0, r1 = 7 * u, 30 * u, 46 * u
            pts = [(cx + ca * r0 - sa * hw, cy + sa * r0 + ca * hw), (cx + ca * r1 - sa * hw, cy + sa * r1 + ca * hw),
                   (cx + ca * r1 + sa * hw, cy + sa * r1 - ca * hw), (cx + ca * r0 + sa * hw, cy + sa * r0 - ca * hw)]
            d.polygon(pts, fill=c)
        d.ellipse(R(20, 20, 80, 80), fill=c)
        d.ellipse(R(38, 38, 62, 62), fill=clear)
    elif kind == "event":
        d.rounded_rectangle(R(14, 20, 86, 90), radius=int(6 * u), fill=c)
        d.rectangle(R(14, 40, 86, 42), fill=clear)
        d.rounded_rectangle(R(28, 8, 35, 28), radius=int(3 * u), fill=c)
        d.rounded_rectangle(R(65, 8, 72, 28), radius=int(3 * u), fill=c)
        for gy in range(3):
            for gx in range(4):
                d.rectangle(R(24 + gx * 15, 50 + gy * 12, 32 + gx * 15, 57 + gy * 12), fill=clear)
    elif kind == "stat":
        d.rectangle(R(14, 56, 32, 90), fill=c)
        d.rectangle(R(41, 36, 59, 90), fill=c)
        d.rectangle(R(68, 12, 86, 90), fill=c)
        d.rectangle(R(8, 92, 92, 96), fill=c)
    elif kind == "warning":
        d.polygon([(50 * u, 8 * u), (96 * u, 90 * u), (4 * u, 90 * u)], fill=c)
        d.rounded_rectangle(R(46, 34, 54, 66), radius=int(3 * u), fill=clear)
        d.ellipse(R(45, 72, 55, 82), fill=clear)
    else:  # concept: light bulb
        d.ellipse(R(24, 8, 76, 60), fill=c)
        d.polygon([(34 * u, 48 * u), (66 * u, 48 * u), (60 * u, 74 * u), (40 * u, 74 * u)], fill=c)
        d.rounded_rectangle(R(38, 78, 62, 84), radius=int(3 * u), fill=c)
        d.rounded_rectangle(R(43, 87, 57, 93), radius=int(3 * u), fill=c)
        d.rectangle(R(42, 56, 58, 60), fill=clear)
    return im.resize((px, px), Image.LANCZOS)


ICON_FOR_KIND = {"person": "person", "company": "company", "place": "place", "industry": "industry",
                 "event": "event", "stat": "stat", "concept": "concept", "title": ""}


def icon_tile(canvas: _Canvas, kind: str, cx: int, cy: int, size: int = 360, colour=None) -> None:
    colour = colour or canvas.accent
    half = size // 2

    def shapes(d):
        d.rounded_rectangle([cx - half, cy - half, cx + half, cy + half], radius=64,
                            fill=colour + (26,), outline=colour + (150,), width=3)
        d.rounded_rectangle([cx - half + 26, cy - half + 26, cx + half - 26, cy + half - 26], radius=44,
                            outline=colour + (50,), width=2)
    _shape(canvas.img, shapes)
    icon = _icon_layer(kind, colour, int(size * 0.56))
    canvas.img.alpha_composite(icon, (cx - icon.width // 2, cy - icon.height // 2))


# --- cards -----------------------------------------------------------------------------

def icon_text_card(cfg, text: str, visual_kind: str, language: str, out: Path, section: str = "body",
                   claim_kind: str = "fact", eyebrow: Optional[str] = None) -> Path:
    """Heading card with an icon tile for the segment's visual kind (replaces the plain text card)."""
    kind = ICON_FOR_KIND.get(visual_kind, "concept")
    if not kind:
        return cards.text_card(cfg, text, language, out, section, claim_kind, eyebrow)
    c = _Canvas(cfg, language, section, claim_kind)
    size, lines = fit_text(text, c.bold, 1000, 540, 100, min_size=48, max_lines=5)
    if eyebrow is None:
        eyebrow = SECTION_NAMES[language].get(section, "")
    block = _block_height(lines, c.bold, size) + 90
    y = max(MARGIN_Y + 20, (H - 120 - block) // 2)
    y = c.eyebrow(eyebrow, MARGIN_X + 40, y) + 10
    c.lines(lines, MARGIN_X + 40, y, size, c.bold, spacing=1.1)
    icon_tile(c, kind, 1500, 470)
    return c.save(out)


def lesson_card(cfg, number: int, title: str, text: str, language: str, out: Path,
                section: str = "lessons", claim_kind: str = "lesson") -> Path:
    c = _Canvas(cfg, language, "lessons", claim_kind)
    label = LABELS["lesson"][language]
    num = f"{int(number):02d}" if number else ""
    x_text = MARGIN_X + 40
    if num:
        draw_text(c.img, (MARGIN_X + 30, 250), num, c.latin_bold, 400, fill=c.accent + (255,))
        x_text = 820
    tsize, tlines = fit_text(title, c.bold, W - MARGIN_X - x_text - 20, 340, 92, min_size=46, max_lines=3)
    ssize, slines = (0, [])
    if text:
        ssize, slines = fit_text(text, c.reg, W - MARGIN_X - x_text - 20, 220, 44, min_size=30, max_lines=3)
    total = 80 + _block_height(tlines, c.bold, tsize) + (30 + _block_height(slines, c.reg, ssize) if slines else 0)
    y = max(MARGIN_Y + 20, (H - 120 - total) // 2 + 20)
    y = c.eyebrow(label, x_text, y)
    y = c.lines(tlines, x_text, y, tsize, c.bold, spacing=1.1)
    if slines:
        c.lines(slines, x_text, y + 24, ssize, c.reg, fill=MUTED, shadow=False)
    if not num:
        icon_tile(c, "concept", 1500, 470)
    return c.save(out)


def risk_card(cfg, title: str, text: str, language: str, out: Path, claim_kind: str = "fact") -> Path:
    c = _Canvas(cfg, language, "risks", claim_kind)
    label = LABELS["risk"][language]
    x_text = 700
    tsize, tlines = fit_text(title, c.bold, W - MARGIN_X - x_text - 20, 340, 88, min_size=46, max_lines=3)
    ssize, slines = (0, [])
    if text:
        ssize, slines = fit_text(text, c.reg, W - MARGIN_X - x_text - 20, 230, 44, min_size=30, max_lines=3)
    total = 80 + _block_height(tlines, c.bold, tsize) + (30 + _block_height(slines, c.reg, ssize) if slines else 0)
    y = max(MARGIN_Y + 20, (H - 120 - total) // 2 + 20)
    icon_tile(c, "warning", 400, 500, 400, CORAL)
    y = c.eyebrow(label, x_text, y)
    y = c.lines(tlines, x_text, y, tsize, c.bold, spacing=1.1)
    if slines:
        c.lines(slines, x_text, y + 24, ssize, c.reg, fill=MUTED, shadow=False)
    return c.save(out)


def comparison_card(cfg, title: str, left: Dict[str, Any], right: Dict[str, Any], language: str, out: Path,
                    section: str = "body", claim_kind: str = "fact") -> Path:
    c = _Canvas(cfg, language, section, claim_kind)
    top = MARGIN_Y + 30
    if title:
        tsize, tlines = fit_text(title, c.bold, 1560, 130, 64, min_size=38, max_lines=2)
        top = c.lines(tlines, MARGIN_X + 40, top, tsize, c.bold) + 10
    pw, ph = 720, 520
    y0 = max(top + 20, (H - 120 - ph) // 2 + 30)
    xs = [MARGIN_X + 40, W - MARGIN_X - 40 - pw]
    colours = [MUTED, c.accent]
    for x, side, colour in zip(xs, (left, right), colours):
        def shapes(d, x=x, colour=colour):
            d.rounded_rectangle([x, y0, x + pw, y0 + ph], radius=36, fill=(255, 255, 255, 12),
                                outline=colour + (150,), width=3)
        _shape(c.img, shapes)
        label = str(side.get("label", ""))
        value = str(side.get("value", ""))
        note = str(side.get("note", ""))
        draw_text(c.img, (x + 48, y0 + 36), label.upper() if language == "en" else label, c.bold, 34,
                  fill=colour)
        vface = c.latin_bold if cards._ascii_mostly(value) else c.bold
        vsize, vlines = fit_text(value, vface, pw - 96, 230, 120, min_size=48, max_lines=2, spacing=1.0)
        yy = y0 + 120 + max(0, (230 - _block_height(vlines, vface, vsize, 1.0)) // 2)
        yy = c.lines(vlines, x + 48, yy, vsize, vface, fill=colour if colour != MUTED else TEXT, spacing=1.0)
        if note:
            nsize, nlines = fit_text(note, c.reg, pw - 96, 130, 36, min_size=26, max_lines=3)
            c.lines(nlines, x + 48, y0 + ph - 40 - _block_height(nlines, c.reg, nsize), nsize, c.reg, fill=MUTED,
                    shadow=False)
    cx, cy = W // 2, y0 + ph // 2
    _shape(c.img, lambda d: d.ellipse([cx - 52, cy - 52, cx + 52, cy + 52], fill=c.accent + (255,)))
    vs = LABELS["vs"][language]
    fs = 36 if language == "en" else 32
    tw = c.bold.width(vs, fs)
    draw_text(c.img, (cx - tw / 2, cy - c.bold.line_height(fs) / 2 + 2), vs, c.bold, fs, fill=(12, 16, 28))
    return c.save(out)


def _num(v: Any) -> Optional[float]:
    try:
        f = float(str(v).replace(",", "").strip())
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _fmt(v: float, unit: str) -> str:
    s = f"{v:,.0f}" if abs(v) >= 100 or v == int(v) else f"{v:,.1f}"
    return f"{s}{unit}" if unit.startswith("%") else (f"{s} {unit}".strip() if unit else s)


def chart_card(cfg, title: str, items: List[Dict[str, Any]], unit: str, kind: str, language: str, out: Path,
               section: str = "body", claim_kind: str = "fact") -> Path:
    pts = []
    for it in items[:8]:
        v = _num(it.get("value")) if isinstance(it, dict) else None
        if v is not None:
            pts.append((str(it.get("label", "")), v))
    if len(pts) < 2:
        raise ValueError("chart needs at least two numeric items")
    c = _Canvas(cfg, language, section, claim_kind)
    top = MARGIN_Y + 30
    if title:
        tsize, tlines = fit_text(title + (f"  ({unit})" if unit else ""), c.bold, 1560, 130, 64, min_size=38, max_lines=2)
        top = c.lines(tlines, MARGIN_X + 40, top, tsize, c.bold) + 10
    x0, x1 = MARGIN_X + 60, W - MARGIN_X - 40
    base_y = H - MARGIN_Y - 170
    plot_top = max(top + 70, 260)
    vmax = max(v for _, v in pts)
    vmin = min(0.0, min(v for _, v in pts))
    span = (vmax - vmin) or 1.0
    n = len(pts)
    slot = (x1 - x0) / n
    d_layer = []

    def ypos(v):
        return base_y - (v - vmin) / span * (base_y - plot_top)

    def grid(d):
        for g in range(5):
            gy = base_y - g * (base_y - plot_top) / 4.0
            d.line([x0, gy, x1, gy], fill=(148, 163, 184, 38 if g else 110), width=2)
    _shape(c.img, grid)
    centres = [x0 + slot * (i + 0.5) for i in range(n)]
    if kind == "line":
        poly = [(cx, ypos(v)) for cx, (_, v) in zip(centres, pts)]

        def line_shapes(d):
            d.polygon(poly + [(centres[-1], base_y), (centres[0], base_y)], fill=c.accent + (40,))
            d.line(poly, fill=c.accent + (255,), width=8, joint="curve")
            for (px, py) in poly:
                d.ellipse([px - 14, py - 14, px + 14, py + 14], fill=c.accent + (255,))
                d.ellipse([px - 6, py - 6, px + 6, py + 6], fill=(10, 14, 26, 255))
        _shape(c.img, line_shapes)
    else:
        bw = min(150, slot * 0.58)

        def bar_shapes(d):
            for i, (cx, (_, v)) in enumerate(zip(centres, pts)):
                last = i == n - 1
                col = c.accent if last else (c.accent[0] // 2 + 60, c.accent[1] // 2 + 60, c.accent[2] // 2 + 60)
                d.rounded_rectangle([cx - bw / 2, ypos(v), cx + bw / 2, base_y], radius=14, fill=col + (255,))
        _shape(c.img, bar_shapes)
    vsize = 40 if n <= 5 else 32
    lsize = 34 if n <= 5 else 28
    for cx, (label, v) in zip(centres, pts):
        text = _fmt(v, "")
        tw = c.latin_bold.width(text, vsize)
        draw_text(c.img, (cx - tw / 2, ypos(v) - c.latin_bold.line_height(vsize) - 14), text, c.latin_bold, vsize,
                  fill=TEXT)
        lines = wrap(label, c.bold, lsize, int(slot - 20))[:2]
        yy = base_y + 24
        for ln in lines:
            draw_text(c.img, (cx, yy), ln, c.bold, lsize, fill=MUTED, anchor="m")
            yy += c.bold.line_height(lsize, 1.0)
    return c.save(out)


# --- facts pulled from the narration ------------------------------------------------------------

_DEV = str.maketrans("०१२३४५६७८९", "0123456789")
YEAR = re.compile(r"(?<![\d,.])((?:1[89]|20)\d\d)(?![\d,])")
MONEY = re.compile(
    r"((?:[$€£₹]|Rs\.?\s?)\s?\d[\d,]*(?:\.\d+)?\s?(?:trillion|billion|million|thousand|lakh crore|crore|lakh|bn|m|k|अरब|लाख|हज़ार|करो(?:ड\u093c|\u095c|ड))?"
    r"|\d[\d,]*(?:\.\d+)?\s?(?:trillion|billion|million|lakh crore|crore|lakh|%|percent|per cent|प्रतिशत|अरब|लाख|हज़ार|करो(?:ड\u093c|\u095c|ड)))", re.I)


def extract_fact(narration: str) -> Optional[Tuple[str, str]]:
    """('year'|'number', text) for the most notable figure in the narration, or None."""
    text = narration.translate(_DEV)
    m = MONEY.search(text)
    if m and (any(ch in m.group(1) for ch in "$€£₹%") or re.search(r"[a-zA-Z]", m.group(1)) or "प्रतिशत" in m.group(1)):
        val = narration[m.start(1):m.end(1)].strip()  # same length as the translated text
        if len(val) <= 22 and re.search(r"\d", val) and not (len(val) == 4 and val.isdigit()):
            return "number", val.replace("percent", "%").replace(" %", "%")
    y = YEAR.search(text)
    if y:
        return "year", y.group(1)
    return None


def auto_card(cfg, seg, language: str, out: Path, ordinal: int = 0) -> Optional[Path]:
    """A designed card that adds something, chosen from the segment itself. None if nothing fits."""
    title = seg.on_screen.strip()
    if seg.section == "lessons" and title:
        t = re.sub(r"^\s*(lesson|सीख)\s*\d*\s*[:\-–—]\s*", "", title, flags=re.I)
        return lesson_card(cfg, ordinal, t or title, "", language, out)
    if seg.section == "risks" and title:
        return risk_card(cfg, title, "", language, out, seg.claim_kind)
    fact = extract_fact(seg.narration)
    if fact and title:
        kind, value = fact
        return cards.stat_card(cfg, value, title, "", language, out, seg.section, seg.claim_kind) if kind == "number" \
            else cards.stat_card(cfg, value, title, "", language, out, seg.section, seg.claim_kind)
    return None
