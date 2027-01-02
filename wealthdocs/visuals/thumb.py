"""1280x720 JPEG thumbnail: bold text, best subject photo when one is licensed and available."""
from __future__ import annotations

import logging
from pathlib import Path
from typing import List, Optional

from PIL import Image, ImageEnhance, ImageOps

from ..models import Script, VisualAsset
from . import cards, commons, media
from .text import Typeface, draw_text, fit_text

log = logging.getLogger("wealthdocs.visuals")
TW, TH = 1280, 720
GOLD = cards.ACCENTS["default"]


def pick_image(script: Script, assets: List[VisualAsset]) -> Optional[VisualAsset]:
    """Best credited photo of the subject (person first, then company)."""
    kinds = {s.index: s.visual_kind for s in script.segments}
    best, best_rank = None, None
    for a in assets:
        if a.media != "image" or a.provider != "commons" or not Path(a.path).exists():
            continue
        if Path(a.path).stem.endswith(("_upper", "_center")):
            continue
        kind = kinds.get(a.segment, "")
        if kind not in ("person", "company"):
            continue
        from urllib.parse import unquote
        group = commons.is_group_title(unquote(a.source_url.rsplit("/", 1)[-1]).replace("_", " ")) if a.source_url else False
        rank = (1 if group else 0, 0 if kind == "person" else 1, a.segment)  # solo portraits first
        if best_rank is None or rank < best_rank:
            best, best_rank = a, rank
    return best


def _photo_layer(asset: VisualAsset) -> Optional[Image.Image]:
    path = Path(asset.path)
    src = path.with_name(path.stem + "_src.jpg")
    try:
        im = media.open_rgb(src if src.exists() else path)
    except Exception as exc:
        log.warning("thumbnail photo unreadable: %s", exc)
        return None
    box = (700, TH)
    # keep faces: crop towards the top
    im = ImageOps.fit(im, box, Image.LANCZOS, centering=(0.5, 0.25))
    im = ImageEnhance.Contrast(im).enhance(1.12)
    im = ImageEnhance.Color(im).enhance(1.08)
    return im


def thumbnail(cfg, script: Script, assets: List[VisualAsset], out_path) -> Path:
    """Never fails: if the photo version cannot be drawn, a designed no-photo thumbnail is made."""
    try:
        return _thumbnail(cfg, script, assets, out_path)
    except Exception as exc:
        log.warning("thumbnail with photo failed (%s); using the graphic version", exc)
        return _thumbnail(cfg, script, [], out_path)


def _thumbnail(cfg, script: Script, assets: List[VisualAsset], out_path) -> Path:
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    lang = script.language
    text = (script.thumbnail_text or script.title or "").strip()
    canvas = cards._background(GOLD).resize((TW, TH), Image.LANCZOS).convert("RGBA")
    bold = Typeface(lang, True)
    photo_asset = pick_image(script, assets)
    layer = _photo_layer(photo_asset) if photo_asset else None
    if layer is not None:
        x0 = TW - layer.width
        fade = Image.linear_gradient("L").rotate(90).resize((260, TH), Image.BILINEAR)  # 0 -> 255 left to right
        mask = Image.new("L", layer.size, 255)
        mask.paste(fade, (0, 0))
        canvas.paste(layer.convert("RGBA"), (x0, 0), mask)
        text_box = (64, 90, 700 - 64 + 40, TH - 150)
    else:
        _watermark(canvas, lang)
        text_box = (72, 100, 800, TH - 150)
    bw, bh = text_box[2] - text_box[0], text_box[3] - text_box[1]
    sp = 0.84 if lang == "hi" else 1.04
    size, lines = fit_text(text, bold, bw, bh, 190, min_size=64, max_lines=4, spacing=sp)
    lh = bold.line_height(size, sp)
    total = lh * len(lines)
    y = text_box[1] + max(0, (bh - total) // 2)
    for i, line in enumerate(lines):
        colour = GOLD if (i == len(lines) - 1 and len(lines) > 1) else (248, 250, 252)
        draw_text(canvas, (text_box[0], y), line, bold, size, fill=colour,
                  shadow=(14, (0, 0, 0, 200), 6), stroke=3, stroke_fill=(5, 8, 16))
        y += lh
    d = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    from PIL import ImageDraw
    dd = ImageDraw.Draw(d)
    dd.rounded_rectangle([text_box[0], TH - 100, text_box[0] + 150, TH - 92], radius=4, fill=GOLD + (255,))
    canvas.alpha_composite(d)
    name = str(cfg.get("channel.name", "") or "")
    if name:
        draw_text(canvas, (text_box[0], TH - 76), name.upper() if lang == "en" else name,
                  Typeface("en", True) if lang == "en" else bold, 28, fill=cards.MUTED)
    rgb = canvas.convert("RGB")
    for q in (92, 86, 80, 72, 60):
        rgb.save(out_path, "JPEG", quality=q, optimize=True)
        if out_path.stat().st_size < 1_900_000:
            break
    return out_path


def _watermark(canvas: Image.Image, language: str) -> None:
    """Finance motif for photo-less thumbnails: rising bars, a trend arrow and a faint currency sign."""
    from PIL import ImageDraw
    glyph = "\u20b9" if language == "hi" else "$"
    face = Typeface("en", True)
    mask, base = face.mask(glyph, 620)
    layer = Image.new("RGBA", mask.size, GOLD + (0,))
    layer.putalpha(mask.point(lambda v: v * 14 // 255))
    canvas.alpha_composite(layer, (TW - mask.width + 20, max(0, (TH - mask.height) // 2 - 40)))
    over = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(over)
    heights = [150, 220, 190, 300, 380, 470]
    x = TW - 60 - 6 * 78
    for i, h in enumerate(heights):
        alpha = 70 + i * 28
        d.rounded_rectangle([x + i * 78, TH - 90 - h, x + i * 78 + 56, TH - 90], radius=12, fill=GOLD + (alpha,))
    pts = [(x + i * 78 + 28, TH - 90 - h - 40) for i, h in enumerate(heights)]
    d.line(pts, fill=(248, 250, 252, 200), width=7, joint="curve")
    ax, ay = pts[-1]
    d.polygon([(ax + 22, ay - 22), (ax - 24, ay - 6), (ax + 6, ay + 26)], fill=(248, 250, 252, 230))
    canvas.alpha_composite(over)
