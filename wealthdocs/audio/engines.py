"""Speech engines. Each returns, per input text, 48 kHz mono float samples plus sentence timings."""
from __future__ import annotations

import base64
import io
import logging
import os
import re
import time
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np

from . import text as T
from . import wav as W

log = logging.getLogger("wealthdocs.audio")
UA = "wealthdocs/1.0 (YouTube documentary bot)"
HF_BASE = "https://huggingface.co/rhasspy/piper-voices/resolve/main"

LEAD = 0.12  # seconds of silence before the first sentence
TAIL = 0.35  # seconds after the last sentence (segment break)


class EngineError(RuntimeError):
    """The engine cannot produce this video (missing voice, quota, API error). Next engine is tried."""


@dataclass
class ClipData:
    samples: np.ndarray
    sentences: List[Dict[str, Any]] = field(default_factory=list)

    @property
    def duration(self) -> float:
        return len(self.samples) / float(W.SR)


def pause_after(sentence: str) -> float:
    s = sentence.rstrip("\"'\u201d\u2019)]")
    if s.endswith("?"):
        return 0.45
    if s.endswith(("!", ".", "\u0964")):
        return 0.40
    if s.endswith((":", ";", "\u2014")):
        return 0.30
    return 0.25


def assemble(sentences: List[str], pieces: List[np.ndarray]) -> ClipData:
    """Join per-sentence audio (48 kHz) with natural pauses and record the timings."""
    out: List[np.ndarray] = [W.silence(LEAD)]
    t = LEAD
    timings: List[Dict[str, Any]] = []
    for i, (s, p) in enumerate(zip(sentences, pieces)):
        start = t
        out.append(p)
        t += len(p) / W.SR
        timings.append({"text": s, "start": round(start, 3), "end": round(t, 3)})
        gap = TAIL if i == len(sentences) - 1 else pause_after(s)
        out.append(W.silence(gap))
        t += gap
    return ClipData(np.concatenate(out).astype(np.float32), timings)


# --------------------------------------------------------------------------- mock

class MockEngine:
    """No network, no model: quiet tone bursts whose length is words / words_per_minute."""
    name = "mock"

    def __init__(self, cfg, language: str):
        self.wpm = float(cfg.get("voice.words_per_minute.%s" % language, 150))

    def groups(self, texts: List[str]) -> List[List[int]]:
        return [[i] for i in range(len(texts))]

    def synthesize(self, texts: List[str], language: str) -> List[ClipData]:
        res = []
        for text in texts:
            sents = T.split_sentences(text)
            pieces = []
            for s in sents:
                dur = max(0.6, len(s.split()) * 60.0 / self.wpm)
                tt = np.arange(int(dur * W.SR)) / W.SR
                env = 0.5 * (1 - np.cos(2 * np.pi * np.minimum(tt * 3.0, 1.0) / 2))
                pieces.append((0.05 * np.sin(2 * np.pi * 180 * tt) * env).astype(np.float32))
            res.append(assemble(sents, pieces))
        return res


# --------------------------------------------------------------------------- piper

def piper_paths(cache_dir: Path, voice: str):
    return cache_dir / (voice + ".onnx"), cache_dir / (voice + ".onnx.json")


def piper_url(voice: str) -> str:
    locale, name, quality = voice.split("-", 2)
    return "%s/%s/%s/%s/%s/%s" % (HF_BASE, locale.split("_")[0], locale, name, quality, voice)


def piper_cached(cache_dir: Path, voice: str) -> bool:
    m, c = piper_paths(cache_dir, voice)
    return m.exists() and c.exists() and m.stat().st_size > 1_000_000


def download_piper_voice(cache_dir: Path, voice: str) -> None:
    import requests
    cache_dir.mkdir(parents=True, exist_ok=True)
    base = piper_url(voice)
    for suffix in (".onnx.json", ".onnx"):
        target = cache_dir / (voice + suffix)
        if target.exists() and target.stat().st_size > 1000:
            continue
        last: Optional[Exception] = None
        for attempt in range(4):
            try:
                with requests.get(base + suffix, headers={"User-Agent": UA}, stream=True, timeout=60) as r:
                    r.raise_for_status()
                    tmp = target.with_suffix(target.suffix + ".part")
                    with open(tmp, "wb") as fh:
                        for chunk in r.iter_content(1 << 20):
                            fh.write(chunk)
                tmp.replace(target)
                last = None
                break
            except Exception as exc:  # noqa: BLE001
                last = exc
                time.sleep(2 ** attempt)
        if last is not None:
            raise EngineError("Could not download Piper voice %s: %s" % (voice, last))


class PiperEngine:
    name = "piper"
    _voices: Dict[str, Any] = {}

    def __init__(self, cfg, language: str, allow_download: bool = True):
        self.cfg = cfg
        self.language = language
        self.voice_name = cfg.get("voice.piper_voice.%s" % language)
        if not self.voice_name:
            raise EngineError("No piper voice configured for %s" % language)
        self.cache_dir = Path(cfg.root) / ".cache" / "piper"
        self.length_scale = float(cfg.get("voice.piper_length_scale.%s" % language, 1.0))
        if not piper_cached(self.cache_dir, self.voice_name):
            if not allow_download:
                raise EngineError("Piper voice %s is not cached" % self.voice_name)
            download_piper_voice(self.cache_dir, self.voice_name)
        self.voice = self._load()

    @staticmethod
    def available_offline(cfg, language: str) -> bool:
        name = cfg.get("voice.piper_voice.%s" % language)
        try:
            import piper_tts  # noqa: F401
        except ImportError:
            try:
                import piper  # noqa: F401
            except ImportError:
                return False
        return bool(name) and piper_cached(Path(cfg.root) / ".cache" / "piper", name)

    def _load(self):
        key = "%s|%s" % (self.cache_dir, self.voice_name)
        if key not in PiperEngine._voices:
            try:
                try:
                    from piper_tts import PiperVoice
                except ImportError:
                    from piper import PiperVoice
            except ImportError as exc:
                raise EngineError("piper-tts is not installed") from exc
            model, conf = piper_paths(self.cache_dir, self.voice_name)
            PiperEngine._voices[key] = PiperVoice.load(str(model), config_path=str(conf))
        return PiperEngine._voices[key]

    def _speak(self, spoken: str) -> np.ndarray:
        try:
            from piper_tts import SynthesisConfig
        except ImportError:
            from piper import SynthesisConfig
        syn = SynthesisConfig(length_scale=self.length_scale, normalize_audio=True)
        parts, sr = [], 22050
        for chunk in self.voice.synthesize(spoken, syn):
            sr = chunk.sample_rate
            parts.append(np.asarray(chunk.audio_float_array, dtype=np.float32).reshape(-1))
        if not parts:
            raise EngineError("Piper produced no audio for: %r" % spoken[:60])
        x = W.resample(np.concatenate(parts), sr, W.SR)
        return W.fade_edges(W.trim_silence(x, keep=0.04))

    def groups(self, texts: List[str]) -> List[List[int]]:
        return [[i] for i in range(len(texts))]

    def synthesize(self, texts: List[str], language: str) -> List[ClipData]:
        res = []
        for text in texts:
            sents = T.split_sentences(text)
            pieces = [self._speak(T.normalize(s, language)) for s in sents if re.search(r"\w", s)]
            sents = [s for s in sents if re.search(r"\w", s)]
            if not sents:
                raise EngineError("Empty narration")
            res.append(assemble(sents, pieces))
        return res


# --------------------------------------------------------------------------- gemini

class GeminiEngine:
    """Gemini native TTS over REST (generateContent, responseModalities AUDIO).

    Several segments go into one request (paragraphs separated by blank lines) to stay inside the small
    free-tier request budget; the audio is cut back into segments at the quietest point near each
    expected boundary. See docs/VOICE_AND_VIDEO.md.
    """
    name = "gemini"
    URL = "https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent"
    SAMPLE_RATE = 24000

    def __init__(self, cfg, language: str):
        self.cfg = cfg
        self.language = language
        self.key = cfg.secret("GEMINI_API_KEY")
        if not self.key:
            raise EngineError("GEMINI_API_KEY is not set")
        if cfg.mock:
            raise EngineError("mock mode: no network")
        self.models = list(cfg.get("gemini.tts_models", ["gemini-3.8-flash-tts"]))
        self.voice = cfg.get("voice.gemini_voice.%s" % language, "Charon")
        self.max_words = int(cfg.get("voice.gemini_batch_words", 330))
        self.min_gap = float(cfg.get("voice.gemini_min_seconds_between_requests", 21))
        self.max_retries = int(cfg.get("gemini.max_retries", 5))
        self._last = 0.0
        self.model: Optional[str] = None
        self.requests_made = 0

    # -- public

    def groups(self, texts: List[str]) -> List[List[int]]:
        groups: List[List[int]] = []
        cur: List[int] = []
        words = 0
        for i, t in enumerate(texts):
            n = len(t.split())
            if cur and words + n > self.max_words:
                groups.append(cur)
                cur, words = [], 0
            cur.append(i)
            words += n
        if cur:
            groups.append(cur)
        return groups

    def synthesize(self, texts: List[str], language: str) -> List[ClipData]:
        out: List[Optional[ClipData]] = [None] * len(texts)
        for group in self.groups(texts):
            samples = self._request([texts[i] for i in group], language)
            for i, clip in zip(group, self.split_group(samples, [texts[i] for i in group])):
                out[i] = clip
        return [c for c in out if c is not None]

    # -- splitting (pure, unit-tested with synthetic audio)

    @staticmethod
    def split_group(samples: np.ndarray, texts: List[str]) -> List[ClipData]:
        samples = W.trim_silence(samples, keep=0.05)
        weights = [max(1, len(T.clean_text(t))) for t in texts]
        cuts = [0] + W.split_points(samples, weights) + [len(samples)] if len(texts) > 1 else [0, len(samples)]
        clips = []
        for i, text in enumerate(texts):
            part = samples[cuts[i]: cuts[i + 1]]
            part = W.fade_edges(W.trim_silence(part, keep=0.04))
            sents = [s for s in T.split_sentences(text) if re.search(r"\w", s)]
            clips.append(GeminiEngine._clip_from_audio(part, sents))
        return clips

    @staticmethod
    def _clip_from_audio(part: np.ndarray, sents: List[str]) -> ClipData:
        body = np.concatenate([W.silence(LEAD), part, W.silence(TAIL)]).astype(np.float32)
        weights = [max(1, len(s)) for s in sents]
        cuts = [0] + (W.split_points(part, weights) if len(sents) > 1 else []) + [len(part)]
        timings = []
        for i, s in enumerate(sents):
            a = LEAD + cuts[i] / W.SR
            b = LEAD + cuts[i + 1] / W.SR
            timings.append({"text": s, "start": round(a, 3), "end": round(max(a + 0.05, b), 3)})
        return ClipData(body, timings)

    # -- network

    def _throttle(self) -> None:
        wait = self._last + self.min_gap - time.time()
        if wait > 0:
            time.sleep(wait)
        self._last = time.time()

    def _request(self, texts: List[str], language: str) -> np.ndarray:
        import requests
        lang_name = {"en": "English", "hi": "Hindi"}.get(language, language)
        prompt = ("Read the following %s documentary narration aloud in one steady, warm, authoritative "
                  "voice at a measured pace. Leave a clear pause between paragraphs. Read only the text, "
                  "nothing else.\n\n" % lang_name) + "\n\n".join(T.clean_text(t) for t in texts)
        body = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": self.voice}}},
            },
        }
        headers = {"x-goog-api-key": self.key, "Content-Type": "application/json", "User-Agent": UA}
        models = [self.model] if self.model else self.models
        last = "no model tried"
        for model in models:
            for attempt in range(self.max_retries):
                self._throttle()
                try:
                    r = requests.post(self.URL % model, json=body, headers=headers, timeout=240)
                except requests.RequestException as exc:
                    last = "%s: %s" % (model, type(exc).__name__)
                    time.sleep(min(60, 5 * 2 ** attempt))
                    continue
                self.requests_made += 1
                if r.status_code == 200:
                    audio = self._extract(r.json())
                    if audio is not None and len(audio) > W.SR * 0.5:
                        self.model = model
                        return audio
                    last = "%s: response had no audio" % model
                    continue
                last = "%s: HTTP %s %s" % (model, r.status_code, _short_error(r))
                if r.status_code in (404, 400):
                    break  # model id not available for this key; try the next one
                if r.status_code == 429:
                    if "PerDay" in r.text or "per day" in r.text.lower():
                        raise EngineError("Gemini TTS daily quota exhausted (%s)" % last)
                    time.sleep(min(70, _retry_delay(r) or 30))
                    continue
                if r.status_code in (401, 403):
                    raise EngineError("Gemini TTS rejected the key (%s)" % last)
                time.sleep(min(60, 5 * 2 ** attempt))
        raise EngineError("Gemini TTS failed: %s" % last)

    def _extract(self, data: Dict[str, Any]) -> Optional[np.ndarray]:
        for cand in data.get("candidates", []):
            for part in (cand.get("content") or {}).get("parts", []):
                inline = part.get("inlineData") or part.get("inline_data")
                if not inline or not inline.get("data"):
                    continue
                raw = base64.b64decode(inline["data"])
                mime = inline.get("mimeType") or inline.get("mime_type") or ""
                return decode_audio(raw, mime, self.SAMPLE_RATE)
        return None


def decode_audio(raw: bytes, mime: str, default_rate: int = 24000) -> np.ndarray:
    """WAV (RIFF) or headerless L16 PCM -> 48 kHz float32 mono."""
    if raw[:4] == b"RIFF":
        with wave.open(io.BytesIO(raw), "rb") as w:
            sr, ch = w.getframerate(), w.getnchannels()
            pcm = w.readframes(w.getnframes())
        x = W.pcm16_to_float(pcm)
        if ch > 1:
            x = x.reshape(-1, ch).mean(axis=1)
    else:
        m = re.search(r"rate=(\d+)", mime or "")
        sr = int(m.group(1)) if m else default_rate
        x = W.pcm16_to_float(raw)
    return W.resample(x, sr, W.SR)


def _retry_delay(r) -> Optional[float]:
    m = re.search(r"retry in ([\d.]+)s", r.text) or re.search(r'"retryDelay":\s*"([\d.]+)s"', r.text)
    return float(m.group(1)) + 1 if m else None


def _short_error(r) -> str:
    try:
        return str(r.json().get("error", {}).get("status", ""))[:60]
    except Exception:  # noqa: BLE001
        return ""
