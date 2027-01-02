"""`python -m wealthdocs check`: verify the setup without publishing or spending meaningful quota.

Costs: Gemini models.list (free, not counted as generation) and YouTube channels.list (1 quota unit).
"""
from __future__ import annotations

import logging
from typing import Callable, List

from .config import Config
from .models import Check

log = logging.getLogger("wealthdocs.check")

REQUIRED_SECRETS = ["GEMINI_API_KEY", "YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN"]
OPTIONAL_SECRETS = ["PEXELS_API_KEY", "PIXABAY_API_KEY", "OPENVERSE_CLIENT_ID", "OPENVERSE_CLIENT_SECRET"]


def _safe(name: str, fn: Callable[[], Check]) -> Check:
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001
        return Check(name, False, f"{type(exc).__name__}: {str(exc)[:200]}")


def check_secrets(cfg: Config) -> List[Check]:
    out = []
    for n in REQUIRED_SECRETS:
        ok = bool(cfg.secret(n))
        out.append(Check(f"secret {n}", ok, "set" if ok else "MISSING: add it in GitHub > Settings > Secrets and variables > Actions"))
    for n in OPTIONAL_SECRETS:
        ok = bool(cfg.secret(n))
        out.append(Check(f"secret {n} (optional)", True, "set" if ok else "not set (fewer stock photos, still works)", blocking=False))
    return out


def check_gemini(cfg: Config) -> Check:
    if not cfg.secret("GEMINI_API_KEY"):
        return Check("gemini key", False, "no key")
    from .llm import GeminiLLM
    llm = GeminiLLM(cfg)
    available = llm.discover()
    if not available:
        return Check("gemini key", False, "models.list failed or returned no usable model: key invalid, expired or blocked")
    return Check("gemini key", True, f"valid; text model: {llm.models_for('text')[0]}, review model: {llm.models_for('review')[0]}")


def check_youtube(cfg: Config) -> Check:
    from .publish import youtube
    if not youtube.has_credentials(cfg):
        return Check("youtube login", False, "secrets missing")
    info = youtube.channel_info(cfg)
    scope = youtube.LAST_SCOPE
    if scope and not youtube.can_upload(scope):
        return Check("youtube login", False,
                     f"token works (channel: {info['title']}) but it lacks the youtube.upload permission; "
                     "run scripts/youtube_auth.py again and accept every box")
    return Check("youtube login", True, f"token works; channel: {info['title']} ({info['id']})")


def check_ffmpeg(cfg: Config) -> List[Check]:
    from .video import tools
    out = []
    try:
        out.append(Check("ffmpeg", True, tools.ffmpeg_bin()))
    except Exception as exc:  # noqa: BLE001
        return [Check("ffmpeg", False, str(exc)[:200])]
    out.append(Check("ffprobe", bool(tools.ffprobe_bin()), tools.ffprobe_bin() or "not found (apt install ffmpeg)"))
    out.append(_safe("ffmpeg libass (burned captions)",
                     lambda: Check("ffmpeg libass (burned captions)", bool(tools.has_libass()),
                                   "available" if tools.has_libass() else "missing: install an ffmpeg build with libass")))
    return out


def check_voices(cfg: Config, network: bool = True) -> List[Check]:
    from pathlib import Path
    from .audio import engines
    out = []
    cache = Path(cfg.root) / ".cache" / "piper"
    order = list(cfg.get("voice.engine_order", ["piper"]))
    if "piper" in order:
        try:
            import piper_tts  # noqa: F401
            have = True
        except ImportError:
            try:
                import piper  # noqa: F401
                have = True
            except ImportError:
                have = False
        out.append(Check("piper package", have, "installed" if have else "missing: pip install piper-tts"))
        for lang in ("en", "hi"):
            voice = cfg.get(f"voice.piper_voice.{lang}")
            name = f"voice model {voice or lang}"
            if not voice:
                out.append(Check(name, False, "not configured"))
            elif engines.piper_cached(cache, voice):
                out.append(Check(name, True, "cached"))
            elif not network:
                out.append(Check(name, True, "not cached (checked online in the daily run)", blocking=False))
            else:
                out.append(_safe(name, lambda voice=voice, name=name: _downloadable(name, voice, engines)))
    if "gemini" in order:
        out.append(Check("voice engine gemini", bool(cfg.secret("GEMINI_API_KEY")),
                         "opt-in engine; its free daily quota is small (docs/VOICE_AND_VIDEO.md)", blocking=False))
    return out


def _downloadable(name: str, voice: str, engines) -> Check:
    import time
    import requests
    url = engines.piper_url(voice) + ".onnx.json"
    last = ""
    for attempt in range(3):
        try:
            r = requests.head(url, headers={"User-Agent": engines.UA}, timeout=30, allow_redirects=True)
            if r.status_code < 400:
                return Check(name, True, "not cached yet but downloadable")
            last = f"HTTP {r.status_code}"
        except requests.RequestException as exc:
            last = type(exc).__name__
        time.sleep(2 ** attempt)
    return Check(name, False, f"not cached and not downloadable ({last}): {url}")


def check_fonts(cfg: Config) -> List[Check]:
    missing = [str(cfg.font(lang, bold).name) for lang in ("en", "hi") for bold in (True, False)
               if not cfg.font(lang, bold).exists()]
    return [Check("fonts", not missing, "all present" if not missing else "missing: " + ", ".join(missing))]


def check_shaping(cfg: Config) -> Check:
    from .visuals import text_shaping_ok
    ok = bool(text_shaping_ok("hi"))
    return Check("hindi text shaping", ok, "ok" if ok else "Hindi would render broken: apt install libraqm0 libfribidi0 libharfbuzz0b")


def run_checks(cfg: Config, offline: bool = False) -> List[Check]:
    checks: List[Check] = []
    if not offline:
        checks += check_secrets(cfg)
        checks.append(_safe("gemini key", lambda: check_gemini(cfg)))
        checks.append(_safe("youtube login", lambda: check_youtube(cfg)))
    checks += _safe_list("ffmpeg", lambda: check_ffmpeg(cfg))
    checks += check_voices(cfg, network=not offline)
    checks += check_fonts(cfg)
    checks.append(_safe("hindi text shaping", lambda: check_shaping(cfg)))
    return checks


def _safe_list(name: str, fn):
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001
        return [Check(name, False, f"{type(exc).__name__}: {str(exc)[:200]}")]


def render_table(checks: List[Check]) -> str:
    width = max(len(c.name) for c in checks) if checks else 10
    lines = []
    for c in checks:
        mark = "PASS" if c.passed else ("FAIL" if c.blocking else "WARN")
        lines.append(f"{mark}  {c.name.ljust(width)}  {c.detail}")
    return "\n".join(lines)


def markdown_table(checks: List[Check]) -> str:
    rows = ["| Result | Check | Detail |", "|---|---|---|"]
    for c in checks:
        mark = "pass" if c.passed else ("FAIL" if c.blocking else "warning")
        rows.append(f"| {mark} | {c.name} | {c.detail.replace('|', '/')} |")
    return "\n".join(rows)


def ok(checks: List[Check]) -> bool:
    return all(c.passed for c in checks if c.blocking)
