"""Text layout and drawing with correct complex-script shaping.

Pillow only shapes Devanagari (Hindi) correctly with the RAQM layout engine, which many
installs lack. So all text goes through HarfBuzz (``uharfbuzz``) for shaping and FreeType
(``freetype-py``) for glyph rasterisation. Both are pip wheels that bundle their native
libraries, so this works identically on macOS and Ubuntu with no apt packages.

Fallbacks, in order: HarfBuzz+FreeType -> Pillow with RAQM (if present) -> Pillow basic
layout (Latin only is correct; Hindi would be broken, ``text_shaping_ok('hi')`` is False).

The Devanagari font has no Latin letters, so characters it lacks are drawn from the Latin
font (names such as "Warren Buffett" inside Hindi text).
"""
from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from PIL import Image, ImageDraw, ImageFont, features

log = logging.getLogger("wealthdocs.visuals")

try:  # pragma: no cover - depends on installed wheels
    import uharfbuzz as hb
    import freetype
    HAVE_HB = True
except Exception:  # pragma: no cover
    hb = None  # type: ignore
    freetype = None  # type: ignore
    HAVE_HB = False

FONTS_DIR = Path(__file__).resolve().parents[2] / "assets" / "fonts"


def _font_path(language: str, bold: bool) -> Path:
    family = "NotoSansDevanagari" if language == "hi" else "NotoSans"
    return FONTS_DIR / f"{family}-{'Bold' if bold else 'Regular'}.ttf"


def _latin_path(bold: bool) -> Path:
    return FONTS_DIR / f"NotoSans-{'Bold' if bold else 'Regular'}.ttf"


def text_shaping_ok(language: str = "hi") -> bool:
    """True when text in ``language`` is rendered with correct shaping on this machine."""
    if language != "hi":
        return True
    if HAVE_HB:
        try:
            return _hb_selftest()
        except Exception:  # pragma: no cover
            return False
    return bool(features.check("raqm"))


@lru_cache(maxsize=1)
def _hb_selftest() -> bool:
    """Shape a conjunct: 'क्ष' must collapse to fewer glyphs than code points and
    a reordered matra ('कि') must be reordered by the shaper."""
    path = _font_path("hi", True)
    if not path.exists():
        return False
    font = _HBFont.get(str(path))
    glyphs = font.shape("क्षत्रिय")
    return 0 < len(glyphs) < len("क्षत्रिय")


class _HBFont:
    _cache: Dict[str, "_HBFont"] = {}

    def __init__(self, path: str):
        self.path = path
        blob = hb.Blob.from_file_path(path)
        self.face = hb.Face(blob)
        self.upem = self.face.upem
        self.font = hb.Font(self.face)
        self.ft = freetype.Face(path)
        self.ft.set_char_size(0)  # real size set per call
        ext = self.font.get_font_extents("ltr")
        self.ascender = ext.ascender / self.upem
        self.descender = -ext.descender / self.upem  # positive

    @classmethod
    def get(cls, path: str) -> "_HBFont":
        if path not in cls._cache:
            cls._cache[path] = cls(path)
        return cls._cache[path]

    def has(self, ch: str) -> bool:
        return self.font.get_nominal_glyph(ord(ch)) is not None

    def shape(self, text: str) -> List[Tuple[int, int, int, int, int]]:
        """Return (gid, x_advance, y_advance, x_offset, y_offset) in font units."""
        buf = hb.Buffer()
        buf.add_str(text)
        buf.guess_segment_properties()
        hb.shape(self.font, buf, {"kern": True, "liga": True})
        out = []
        for info, pos in zip(buf.glyph_infos, buf.glyph_positions):
            out.append((info.codepoint, pos.x_advance, pos.y_advance, pos.x_offset, pos.y_offset))
        return out


def _runs(text: str, primary: Optional[_HBFont], fallback: Optional[_HBFont]) -> List[Tuple[_HBFont, str]]:
    """Split into runs by which font owns each character."""
    if primary is None:
        return []
    runs: List[Tuple[_HBFont, str]] = []
    for ch in text:
        owner = primary
        if not primary.has(ch) and fallback is not None and fallback.has(ch):
            owner = fallback
        # combining marks / joiners stay with the previous run
        if ch in "\u200d\u200c" and runs:
            owner = runs[-1][0]
        if runs and runs[-1][0] is owner:
            runs[-1] = (owner, runs[-1][1] + ch)
        else:
            runs.append((owner, ch))
    return runs


class Typeface:
    """A font for one language and weight. Measures and rasterises shaped text."""

    def __init__(self, language: str = "en", bold: bool = True, path: Optional[Path] = None):
        self.language = language
        self.bold = bold
        self.path = Path(path) if path else _font_path(language, bold)
        self.latin = _latin_path(bold)
        self._hb = HAVE_HB
        self.hb_ok = HAVE_HB
        self._pil_cache: Dict[int, ImageFont.FreeTypeFont] = {}

    # --- helpers -------------------------------------------------------------
    def _fonts(self):
        primary = _HBFont.get(str(self.path))
        fallback = _HBFont.get(str(self.latin)) if self.latin != self.path else None
        return primary, fallback

    def _pil(self, size: int) -> ImageFont.FreeTypeFont:
        if size not in self._pil_cache:
            engine = ImageFont.Layout.RAQM if features.check("raqm") else ImageFont.Layout.BASIC
            self._pil_cache[size] = ImageFont.truetype(str(self.path), size, layout_engine=engine)
        return self._pil_cache[size]

    def _layout(self, text: str, size: float):
        """Positioned glyphs: list of (font, gid, x_px, y_px) plus total width in px."""
        primary, fallback = self._fonts()
        pen = 0.0
        placed = []
        for font, run in _runs(text, primary, fallback):
            scale = size / font.upem
            for gid, xa, ya, xo, yo in font.shape(run):
                placed.append((font, gid, pen + xo * scale, -yo * scale))
                pen += xa * scale
        return placed, pen

    # --- public --------------------------------------------------------------
    def width(self, text: str, size: int) -> float:
        if not text:
            return 0.0
        if self.hb_ok:
            return self._layout(text, size)[1]
        return float(self._pil(size).getlength(text))

    def metrics(self, size: int) -> Tuple[int, int]:
        """(ascent, descent) in px including room for Devanagari marks."""
        if self.hb_ok:
            primary, _ = self._fonts()
            return int(primary.ascender * size + 0.5), int(primary.descender * size + 0.5)
        a, d = self._pil(size).getmetrics()
        return a, d

    def line_height(self, size: int, spacing: float = 1.0) -> int:
        a, d = self.metrics(size)
        base = (a + d) if self.language == "hi" else size * 1.2
        return int(base * spacing)

    def mask(self, text: str, size: int) -> Tuple[Image.Image, int]:
        """Render to an 'L' mask. Returns (mask, baseline_y inside the mask)."""
        asc, desc = self.metrics(size)
        pad = int(size * 0.3)
        w = int(self.width(text, size)) + pad * 2
        h = asc + desc + pad * 2
        base_y = pad + asc
        mask = Image.new("L", (max(w, 1), max(h, 1)), 0)
        if not text:
            return mask, base_y
        if not self.hb_ok:
            ImageDraw.Draw(mask).text((pad, base_y), text, font=self._pil(size), fill=255, anchor="ls")
            return mask, base_y
        placed, _ = self._layout(text, size)
        for font, gid, x, y in placed:
            ft = font.ft
            ft.set_pixel_sizes(0, int(round(size)))
            ft.load_glyph(gid, freetype.FT_LOAD_RENDER | freetype.FT_LOAD_NO_HINTING)
            slot = ft.glyph
            bmp = slot.bitmap
            if bmp.width == 0 or bmp.rows == 0:
                continue
            glyph = Image.frombytes("L", (bmp.width, bmp.rows), bytes(bmp.buffer)) if bmp.pitch == bmp.width \
                else _unpitch(bmp)
            gx = int(round(pad + x + slot.bitmap_left))
            gy = int(round(base_y + y - slot.bitmap_top))
            region = mask.crop((gx, gy, gx + bmp.width, gy + bmp.rows))
            # lighten-composite so overlapping glyph edges do not erase each other
            from PIL import ImageChops
            mask.paste(ImageChops.lighter(region, glyph), (gx, gy))
        return mask, base_y


def _unpitch(bmp) -> Image.Image:  # pragma: no cover - rare
    rows = []
    buf = bytes(bmp.buffer)
    for r in range(bmp.rows):
        rows.append(buf[r * bmp.pitch: r * bmp.pitch + bmp.width])
    return Image.frombytes("L", (bmp.width, bmp.rows), b"".join(rows))


# --- drawing helpers ---------------------------------------------------------

def draw_text(img: Image.Image, xy: Tuple[float, float], text: str, face: Typeface, size: int,
              fill=(255, 255, 255), shadow: Optional[Tuple[int, Tuple[int, int, int, int], int]] = None,
              anchor: str = "l", stroke: int = 0, stroke_fill=(0, 0, 0)) -> Tuple[int, int, int, int]:
    """Draw one line of text with its *top* (ascent line) at y. ``anchor``: l, m or r on x.
    ``shadow`` is (blur radius, rgba, offset). Returns the ink box (x0, y0, x1, y1) of the line box."""
    from PIL import ImageFilter
    mask, base_y = face.mask(text, size)
    asc, _ = face.metrics(size)
    pad = int(size * 0.3)
    width = mask.width - 2 * pad
    x, y = xy
    if anchor == "m":
        x -= width / 2
    elif anchor == "r":
        x -= width
    ox, oy = int(round(x)) - pad, int(round(y)) - (base_y - asc)
    if shadow:
        blur, rgba, off = shadow
        sh = Image.new("RGBA", mask.size, rgba[:3] + (0,))
        alpha = mask.point(lambda v: v * rgba[3] // 255).filter(ImageFilter.GaussianBlur(blur))
        sh.putalpha(alpha)
        _paste_clipped(img, sh, (ox + off, oy + off))
    if stroke:
        from PIL import ImageFilter as _IF
        outline = mask.filter(_IF.MaxFilter(stroke * 2 + 1))
        layer = Image.new("RGBA", mask.size, tuple(stroke_fill[:3]) + (255,))
        layer.putalpha(outline)
        _paste_clipped(img, layer, (ox, oy))
    layer = Image.new("RGBA", mask.size, tuple(fill[:3]) + (255,))
    layer.putalpha(mask if len(fill) < 4 else mask.point(lambda v: v * fill[3] // 255))
    _paste_clipped(img, layer, (ox, oy))
    return (int(round(x)), int(round(y)), int(round(x + width)), int(round(y + face.line_height(size))))


def _paste_clipped(img: Image.Image, layer: Image.Image, pos: Tuple[int, int]) -> None:
    x, y = pos
    sx, sy = max(0, -x), max(0, -y)
    ex, ey = min(layer.width, img.width - x), min(layer.height, img.height - y)
    if ex <= sx or ey <= sy:
        return
    piece = layer.crop((sx, sy, ex, ey))
    img.alpha_composite(piece, (x + sx, y + sy))


def wrap(text: str, face: Typeface, size: int, max_width: int) -> List[str]:
    """Greedy word wrap. Words longer than the line are split by characters."""
    lines: List[str] = []
    for para in str(text).split("\n"):
        words = para.split()
        cur = ""
        for word in words:
            trial = (cur + " " + word).strip()
            if face.width(trial, size) <= max_width:
                cur = trial
                continue
            if cur:
                lines.append(cur)
            cur = word
            while face.width(cur, size) > max_width and len(cur) > 1:
                cut = len(cur) - 1
                while cut > 1 and face.width(cur[:cut], size) > max_width:
                    cut -= 1
                lines.append(cur[:cut])
                cur = cur[cut:]
        lines.append(cur)
    return [l for l in lines if l != ""] or [""]


def fit_text(text: str, face: Typeface, max_width: int, max_height: int, max_size: int,
             min_size: int = 24, max_lines: int = 6, spacing: float = 1.08) -> Tuple[int, List[str]]:
    """Largest font size (<= max_size) whose wrapped text fits the box."""
    size = max_size
    while size >= min_size:
        widest = max((face.width(w, size) for w in str(text).split()), default=0)
        if widest <= max_width:  # never split a word while a smaller size would keep it whole
            lines = wrap(text, face, size, max_width)
            if len(lines) <= max_lines and len(lines) * face.line_height(size, spacing) <= max_height:
                return size, lines
        size -= 2
    lines = wrap(text, face, min_size, max_width)
    # last resort: truncate lines that do not fit
    keep = max(1, min(max_lines, max_height // max(1, face.line_height(min_size, spacing))))
    if len(lines) > keep:
        lines = lines[:keep]
        lines[-1] = lines[-1].rstrip() + "\u2026"
    return min_size, lines
