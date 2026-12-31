"""Image/video file handling: validate, normalise to 1920x1080 JPEG the video step can read."""
from __future__ import annotations

from pathlib import Path
from typing import Optional, Tuple

from PIL import Image, ImageFilter, ImageOps

W, H = 1920, 1080
VARIANTS = ("full", "upper", "center")  # crops of the source, for long segments with few pictures


def open_rgb(path: Path) -> Image.Image:
    """Open and fully decode (raises if the file is broken), apply EXIF rotation, return RGB."""
    with Image.open(path) as im:
        im.load()
        im = ImageOps.exif_transpose(im)
        if im.mode in ("RGBA", "LA", "P"):
            rgba = im.convert("RGBA")
            bg = Image.new("RGB", rgba.size, (255, 255, 255))
            bg.paste(rgba, mask=rgba.split()[3])
            return bg
        return im.convert("RGB")


def _variant_crop(im: Image.Image, variant: str) -> Image.Image:
    if variant == "full":
        return im
    w, h = im.size
    cw, ch = int(w * 0.72), int(h * 0.72)
    left = (w - cw) // 2
    top = 0 if variant == "upper" else (h - ch) // 2
    return im.crop((left, top, left + cw, top + ch))


def compose(src: Path, out: Path, variant: str = "full") -> Tuple[int, int]:
    """Write a 1920x1080 JPEG. Wide pictures fill the frame; others sit on a blurred, dimmed copy
    of themselves so there are never black bars and zoom/pan has room."""
    im = _variant_crop(open_rgb(src), variant)
    w, h = im.size
    aspect = w / h
    if aspect >= 1.5:
        canvas = ImageOps.fit(im, (W, H), Image.LANCZOS, centering=(0.5, 0.3 if variant == "upper" else 0.4))
    else:
        bg = ImageOps.fit(im, (W // 4, H // 4), Image.BILINEAR).filter(ImageFilter.GaussianBlur(14))
        bg = bg.resize((W, H), Image.BICUBIC).point(lambda v: int(v * 0.42))
        fh = 1000
        fw = int(w * fh / h)
        if fw > 1700:
            fw, fh = 1700, int(h * 1700 / w)
        fg = im.resize((fw, fh), Image.LANCZOS)
        shadow = Image.new("RGB", (fw + 80, fh + 80), (0, 0, 0))
        mask = Image.new("L", shadow.size, 0)
        mask.paste(150, (40, 50, fw + 40, fh + 50))
        mask = mask.filter(ImageFilter.GaussianBlur(24))
        canvas = bg
        canvas.paste(shadow, ((W - fw) // 2 - 40, (H - fh) // 2 - 40), mask)
        canvas.paste(fg, ((W - fw) // 2, (H - fh) // 2))
    out.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out, "JPEG", quality=90, optimize=True)
    return W, H


def save_source(src: Path, out: Path, max_w: int = 1920) -> Tuple[int, int]:
    """Plain RGB JPEG copy (<= max_w wide) used by the thumbnail."""
    im = open_rgb(src)
    if im.width > max_w:
        im = im.resize((max_w, int(im.height * max_w / im.width)), Image.LANCZOS)
    im.save(out, "JPEG", quality=92)
    return im.size


def is_mp4(path: Path) -> bool:
    try:
        with open(path, "rb") as fh:
            head = fh.read(32)
        return b"ftyp" in head and path.stat().st_size > 20_000
    except OSError:
        return False
