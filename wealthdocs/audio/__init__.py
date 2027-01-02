"""Voice: one WAV (mono, 48 kHz) per Segment, one engine for the whole video, cached on disk.

Public API: `synthesize(cfg, script, workdir) -> list[AudioClip]`.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from ..models import AudioClip, Script
from . import wav as W
from .engines import (ClipData, EngineError, GeminiEngine, MockEngine, PiperEngine)
from .text import normalize, split_sentences  # noqa: F401  (re-exported for tests and callers)

log = logging.getLogger("wealthdocs.audio")
CACHE_VERSION = "v2"

__all__ = ["synthesize", "cache_key", "EngineError", "self_test"]


def _voice_id(cfg, engine: str, language: str) -> str:
    if engine == "piper":
        return "%s@%s" % (cfg.get("voice.piper_voice.%s" % language, ""),
                          cfg.get("voice.piper_length_scale.%s" % language, 1.0))
    if engine == "gemini":
        return str(cfg.get("voice.gemini_voice.%s" % language, "Charon"))
    return engine


def normalizer_version() -> str:
    from .text import NORMALIZER_VERSION
    return NORMALIZER_VERSION


def cache_key(cfg, engine: str, language: str, text: str) -> str:
    # NORMALIZER_VERSION: the spoken form of numbers etc. is derived from `text`, so a normaliser change must
    # invalidate cached audio (on disk and in the GitHub Actions cache).
    raw = "|".join([CACHE_VERSION, normalizer_version(), engine, _voice_id(cfg, engine, language), language, text])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _cache_dir(cfg, engine: str) -> Path:
    return Path(cfg.root) / ".cache" / "tts" / engine


def _load_cached(cfg, engine: str, key: str) -> Optional[ClipData]:
    d = _cache_dir(cfg, engine)
    wav_p, js_p = d / (key + ".wav"), d / (key + ".json")
    if not (wav_p.exists() and js_p.exists()):
        return None
    try:
        x, sr = W.read_wav(wav_p)
        sentences = json.loads(js_p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001  (corrupt entry: regenerate)
        return None
    return ClipData(x, sentences) if sr == W.SR else None


def _store(cfg, engine: str, key: str, clip: ClipData) -> None:
    d = _cache_dir(cfg, engine)
    d.mkdir(parents=True, exist_ok=True)
    W.write_wav(d / (key + ".wav"), clip.samples)
    (d / (key + ".json")).write_text(json.dumps(clip.sentences, ensure_ascii=False), encoding="utf-8")


def _blocked_marker(cfg, engine: str) -> Path:
    return Path(cfg.root) / ".cache" / "tts" / ("%s_blocked_%s" % (engine, dt.date.today().isoformat()))


def _finish(clip: ClipData) -> ClipData:
    """Level-normalise (speech RMS -20 dBFS, peak < 0.95). Video render applies final -16 LUFS."""
    return ClipData(W.normalise_level(clip.samples), clip.sentences)


def _run_engine(cfg, name: str, script: Script) -> List[Tuple[ClipData, str]]:
    lang = script.language
    texts = [s.narration for s in script.segments]
    keys = [cache_key(cfg, name, lang, t) for t in texts]
    use_cache = name != "mock"
    clips: Dict[int, ClipData] = {}
    if use_cache:
        for i, k in enumerate(keys):
            c = _load_cached(cfg, name, k)
            if c is not None:
                clips[i] = c
    missing = [i for i in range(len(texts)) if i not in clips]
    if missing:
        if name == "gemini" and _blocked_marker(cfg, "gemini").exists():
            raise EngineError("Gemini TTS quota already exhausted today")
        if name == "gemini":
            engine: Any = GeminiEngine(cfg, lang)
        elif name == "piper":
            engine = PiperEngine(cfg, lang, allow_download=not cfg.mock)
        else:
            engine = MockEngine(cfg, lang)
        miss_texts = [texts[i] for i in missing]
        try:
            for group in engine.groups(miss_texts):
                made = engine.synthesize([miss_texts[g] for g in group], lang)
                for g, clip in zip(group, made):
                    i = missing[g]
                    clip = _finish(clip)
                    clips[i] = clip
                    if use_cache:
                        _store(cfg, name, keys[i], clip)
        except EngineError as exc:
            if name == "gemini" and "quota" in str(exc).lower():
                try:
                    _blocked_marker(cfg, name).parent.mkdir(parents=True, exist_ok=True)
                    _blocked_marker(cfg, name).write_text("quota", encoding="utf-8")
                except OSError:
                    pass
            raise
        log.info("%s: synthesised %d of %d segments (rest from cache)", name, len(missing), len(texts))
    return [(clips[i], name) for i in range(len(texts))]


def synthesize(cfg, script: Script, workdir) -> List[AudioClip]:
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    if cfg.mock:
        order = ["piper"] if PiperEngine.available_offline(cfg, script.language) else ["mock"]
    else:
        order = list(cfg.get("voice.engine_order", ["piper"])) or ["piper"]
    errors: List[str] = []
    result: Optional[List[Tuple[ClipData, str]]] = None
    for name in order:
        try:
            result = _run_engine(cfg, name, script)
            break
        except EngineError as exc:
            log.warning("Voice engine %s failed: %s", name, exc)
            errors.append("%s: %s" % (name, exc))
    if result is None:
        raise EngineError("No voice engine worked. " + " | ".join(errors))
    clips: List[AudioClip] = []
    for seg, (clip, name) in zip(script.segments, result):
        path = workdir / ("seg_%03d.wav" % seg.index)
        W.write_wav(path, clip.samples)
        clips.append(AudioClip(segment=seg.index, path=str(path), duration=round(clip.duration, 3),
                               engine=name, sentences=list(clip.sentences)))
    return clips


def self_test(cfg, languages=("en",), allow_download: bool = True):
    """Preflight for the voice stack: imports, the Piper voice (downloaded and verified if needed) and one real
    synthesis. Returns a list of Check; never raises."""
    from ..models import Check
    checks = []
    try:
        import numpy  # noqa: F401
        import onnxruntime  # noqa: F401
        try:
            import piper_tts  # noqa: F401
        except ImportError:
            import piper  # noqa: F401
        import num2words  # noqa: F401
        checks.append(Check("voice_libraries_import", True, "numpy, onnxruntime, piper, num2words"))
    except Exception as exc:  # noqa: BLE001
        return [Check("voice_libraries_import", False, "%s: %s" % (type(exc).__name__, exc))]
    for lang in languages:
        try:
            eng = PiperEngine(cfg, lang, allow_download=allow_download)
            clip = eng.synthesize(["This is a short voice test, with $1.5 billion and 20%."], lang)[0] if lang == "en" \
                else eng.synthesize(["यह एक छोटा परीक्षण है, ₹500 करोड़ और 20%."], lang)[0]
            ok = 1.0 < clip.duration < 15.0 and float(np.max(np.abs(clip.samples))) > 0.05
            checks.append(Check("piper_voice_%s" % lang, ok, "%s speaks, %.1fs" % (eng.voice_name, clip.duration)))
        except Exception as exc:  # noqa: BLE001
            checks.append(Check("piper_voice_%s" % lang, False, "%s: %s" % (type(exc).__name__, str(exc)[:200])))
    return checks
