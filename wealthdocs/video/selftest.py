"""Preflight for the video stack: does this machine's ffmpeg have everything render() needs?"""
from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import List

import numpy as np

from ..models import Check
from . import tools

REQUIRED_FILTERS = ["ass", "zoompan", "xfade", "overlay", "scale", "crop", "boxblur", "eq", "split", "fps", "trim",
                    "setpts", "loudnorm", "alimiter", "aresample", "silencedetect", "blackdetect", "format", "setsar"]
REQUIRED_ENCODERS = ["libx264", "aac"]


def self_test(cfg, workdir=None) -> List[Check]:
    """List of Check (never raises). Includes a real 1-frame render of Latin + Devanagari text through the same
    `ass` filter / fontsdir mechanism the render uses, so missing HarfBuzz/libass/fonts show up before the run."""
    checks: List[Check] = []
    try:
        ff = tools.ffmpeg_bin()
    except Exception as exc:  # noqa: BLE001
        return [Check("ffmpeg_present", False, str(exc))]
    ver = tools.version()
    m = re.match(r"n?(\d+)\.(\d+)", ver)
    major = int(m.group(1)) if m else 0
    checks.append(Check("ffmpeg_present", True, "%s (%s)" % (ver, ff)))
    checks.append(Check("ffmpeg_version_supported", major >= 5 or not m, "need 5.0+ (Ubuntu 24.04 ships 6.1); got %s" % ver))
    checks.append(Check("ffprobe_present", tools.ffprobe_bin() is not None,
                        "ffprobe missing: probing falls back to parsing `ffmpeg -i`", blocking=False))
    flt = subprocess.run([ff, "-hide_banner", "-filters"], capture_output=True, text=True).stdout
    missing = [f for f in REQUIRED_FILTERS if not re.search(r"\s%s\s" % re.escape(f), flt)]
    checks.append(Check("ffmpeg_filters", not missing, "missing filters: %s" % missing if missing else "all present"))
    enc = subprocess.run([ff, "-hide_banner", "-encoders"], capture_output=True, text=True).stdout
    miss_e = [e for e in REQUIRED_ENCODERS if not re.search(r"\s%s\s" % re.escape(e), enc)]
    checks.append(Check("ffmpeg_encoders", not miss_e, "missing encoders: %s" % miss_e if miss_e else "libx264, aac"))
    fonts = [Path(cfg.fonts_dir) / n for n in ("NotoSans-Bold.ttf", "NotoSansDevanagari-Bold.ttf")]
    checks.append(Check("fonts_present", all(f.exists() for f in fonts), "missing: %s" % [f.name for f in fonts if not f.exists()] if not all(f.exists() for f in fonts) else "ok"))
    base = Path(workdir) if workdir else Path(tempfile.gettempdir())
    try:
        free = shutil.disk_usage(str(base if base.exists() else base.parent)).free / 1e9
        checks.append(Check("disk_space", free >= 3.0, "%.1f GB free" % free, blocking=free < 1.0))
    except OSError:
        pass
    if missing or miss_e or not all(f.exists() for f in fonts) or major < 5 and m:
        return checks
    tmp = Path(tempfile.mkdtemp(prefix="wd_selftest_"))
    try:
        from .captions import AssBuilder
        (tmp / "fonts").symlink_to(Path(cfg.fonts_dir).resolve(), target_is_directory=True)
        results = {}
        for lang, text in (("en", "Wealth Stories: $1.2B"), ("hi", "विश्लेषकों का अनुमान Amazon")):
            b = AssBuilder(640, 360, lang)
            b.add("Title", 0, 1, text)
            (tmp / ("t_%s.ass" % lang)).write_text(b.render(), encoding="utf-8")
            png = tmp / ("o_%s.raw" % lang)
            tools.run(["-f", "lavfi", "-i", "color=c=black:s=640x360:d=1", "-vf",
                       "ass=filename=t_%s.ass:fontsdir=fonts:shaping=complex,format=gray" % lang,
                       "-frames:v", "1", "-f", "rawvideo", "-y", str(png)], cwd=tmp, timeout=60)
            results[lang] = int((np.fromfile(str(png), dtype=np.uint8) > 200).sum())
        ok = all(v > 80 for v in results.values())
        checks.append(Check("ass_text_renders_en_hi", ok, "bright text pixels: %s" % results))
    except Exception as exc:  # noqa: BLE001
        checks.append(Check("ass_text_renders_en_hi", False, "%s: %s" % (type(exc).__name__, str(exc)[:300])))
    finally:
        shutil.rmtree(str(tmp), ignore_errors=True)
    return checks
