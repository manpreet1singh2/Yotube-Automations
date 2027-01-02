from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).parent))

from media_fixtures import make_cfg, make_script  # noqa: E402
from wealthdocs import audio  # noqa: E402
from wealthdocs.audio import engines, text as T, wav as W  # noqa: E402
from wealthdocs.config import ROOT  # noqa: E402
from wealthdocs.models import Script, Segment, Topic  # noqa: E402


def _script(*texts, language="en"):
    topic = Topic(kind="documentary", language=language, slug="t", title="t", subject="t")
    return Script(topic=topic, language=language, title="t", description="d",
                  segments=[Segment(index=i, section="body", narration=t) for i, t in enumerate(texts)])


# ------------------------------------------------------------------ text normalisation

def test_split_sentences_keeps_abbreviations_and_decimals():
    s = T.split_sentences("Dr. Smith paid $1.2 billion. See Fig. 2 and e.g. J. P. Morgan said no. Then he left!")
    assert s == ["Dr. Smith paid $1.2 billion.", "See Fig. 2 and e.g. J. P. Morgan said no.", "Then he left!"]


def test_split_sentences_devanagari_danda():
    assert T.split_sentences("यह पहला है। यह दूसरा है? और तीसरा।") == ["यह पहला है।", "यह दूसरा है?", "और तीसरा।"]


@pytest.mark.parametrize("src,expected", [
    ("He paid $1.2 billion.", "one point two billion dollars"),
    ("It rose 15% in 1999.", "fifteen percent in nineteen ninety-nine"),
    ("Worth $2.5M.", "two point five million dollars"),
    ("Dr. Smith of Acme Inc.", "Doctor Smith of Acme Incorporated"),
    ("The 1990s boom", "nineteen nineties"),
    ("It cost $1,250.50", "one thousand two hundred fifty dollars and fifty cents"),
    ("grew 10x since 2010-2015", "ten times"),
    ("the 3rd deal", "third deal"),
])
def test_normalize_english(src, expected):
    assert expected in T.normalize_en(src)


def test_normalize_english_has_no_digits_or_symbols():
    out = T.normalize_en("In 2024, $3bn & 7.5% of 1,000 firms (€5k) bought at 12x.")
    assert not any(ch.isdigit() for ch in out) and "$" not in out and "%" not in out and "&" not in out


@pytest.mark.parametrize("n,words", [(0, "शून्य"), (7, "सात"), (21, "इक्कीस"), (99, "निन्यानवे"), (100, "एक सौ"),
                                     (500, "पाँच सौ"), (1999, "एक हज़ार नौ सौ निन्यानवे"),
                                     (250000, "दो लाख पचास हज़ार"), (1_250_000_000, "एक अरब पचीस करोड़".replace("पचीस", "पच्चीस"))])
def test_hindi_int(n, words):
    assert T.hindi_int(n) == words


@pytest.mark.parametrize("src,expected", [
    ("₹500 करोड़ का सौदा", "पाँच सौ करोड़ रुपये"),
    ("$1.2 बिलियन", "एक दशमलव दो बिलियन डॉलर"),
    ("15% की वृद्धि", "पंद्रह प्रतिशत"),
    ("साल 1999 में", "उन्नीस सौ निन्यानवे"),
    ("साल 2024 में", "दो हज़ार चौबीस"),
    ("१२५० लोग", "एक हज़ार दो सौ पचास लोग"),
    ("₹2.5 लाख करोड़", "दो दशमलव पाँच लाख करोड़ रुपये"),
])
def test_normalize_hindi(src, expected):
    assert expected in T.normalize_hi(src)


def test_normalize_hindi_leaves_no_ascii_digits():
    out = T.normalize_hi("2035 तक ₹10,000 करोड़, 7.5% और $3bn")
    assert not any(ch.isdigit() for ch in out)


# ------------------------------------------------------------------ audio helpers

def _burst(seconds, freq=200.0, amp=0.3):
    t = np.arange(int(seconds * W.SR)) / W.SR
    return (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def test_resample_length_and_tone():
    x = _burst(1.0, 440.0)
    y = W.resample(x[::1][: 22050], 22050, 48000)
    assert abs(len(y) - 48000) <= 2
    assert abs(float(np.sqrt(np.mean(y ** 2))) - float(np.sqrt(np.mean(x ** 2)))) < 0.02


def test_normalise_level_never_clips():
    x = _burst(1.0, amp=0.9)
    y = W.normalise_level(np.concatenate([x, 0.05 * x]), target_db=-6.0)
    assert float(np.max(np.abs(y))) <= 0.951


def test_split_points_snap_to_silence():
    a, b, c = _burst(2.0), _burst(3.0, 300), _burst(1.5, 250)
    gap = W.silence(0.4)
    x = np.concatenate([a, gap, b, gap, c])
    cuts = W.split_points(x, [len(a), len(b), len(c)])  # proportional guess is off by the pauses
    assert len(cuts) == 2
    assert abs(cuts[0] - (len(a) + len(gap) // 2)) < 0.15 * W.SR
    assert abs(cuts[1] - (len(a) + len(gap) + len(b) + len(gap) // 2)) < 0.15 * W.SR


def test_assemble_timings_are_contiguous_and_exact():
    pieces = [_burst(1.0), _burst(2.0)]
    clip = engines.assemble(["One.", "Two?"], pieces)
    s0, s1 = clip.sentences
    assert s0["start"] == pytest.approx(engines.LEAD, abs=1e-3)
    assert s0["end"] == pytest.approx(engines.LEAD + 1.0, abs=1e-3)
    assert s1["start"] == pytest.approx(s0["end"] + engines.pause_after("One."), abs=1e-3)
    assert clip.duration == pytest.approx(s1["end"] + engines.TAIL, abs=1e-3)


def test_gemini_split_group_cuts_segments_at_pauses():
    texts = ["First part is here. And more.", "Second part, a bit longer than the first one is."]
    seg1 = np.concatenate([_burst(1.5), W.silence(0.35), _burst(1.0, 210)])
    seg2 = _burst(3.2, 330)
    audio_all = np.concatenate([W.silence(0.2), seg1, W.silence(0.8), seg2, W.silence(0.3)])
    clips = engines.GeminiEngine.split_group(audio_all, texts)
    assert len(clips) == 2
    assert clips[0].duration == pytest.approx(2.85 + engines.LEAD + engines.TAIL + 0.08, abs=0.6)
    for c in clips:
        starts = [s["start"] for s in c.sentences]
        assert starts == sorted(starts) and all(s["end"] > s["start"] for s in c.sentences)
    assert [len(c.sentences) for c in clips] == [2, 1]


def test_align_boundaries_survives_long_pauses_inside_sentences():
    """Live Gemini audio pauses 1 s+ inside sentences; the joint alignment must still cut at the right places."""
    rng = np.random.RandomState(1)
    # four sentences of 3,5,3,5 s of speech; each has a 0.9 s pause inside, true boundaries have 0.6 s gaps
    def sent(sec):
        return np.concatenate([_burst(sec / 2, 200 + rng.randint(100)), W.silence(0.9), _burst(sec / 2, 250)])
    parts = [sent(3), sent(5), sent(3), sent(5)]
    gap = W.silence(0.6)
    x = np.concatenate([parts[0], gap, parts[1], gap, parts[2], gap, parts[3]])
    truth, acc = [], 0
    for p in parts[:-1]:
        acc += len(p)
        truth.append(acc + len(gap) // 2)
        acc += len(gap)
    cuts = W.align_boundaries(x, [30, 50, 30, 50])
    assert len(cuts) == 3
    # an internal pause may win only if the speech proportions say so; the proportions here are exact
    assert all(abs(c - t) < 0.5 * W.SR for c, t in zip(cuts, truth))


# ------------------------------------------------------------------ cache key and engine order

def test_cache_key_depends_on_engine_voice_language_text():
    cfg = make_cfg()
    k = audio.cache_key(cfg, "piper", "en", "hello")
    assert k == audio.cache_key(cfg, "piper", "en", "hello")
    assert k != audio.cache_key(cfg, "gemini", "en", "hello")
    assert k != audio.cache_key(cfg, "piper", "hi", "hello")
    assert k != audio.cache_key(cfg, "piper", "en", "hello!")
    cfg.data["voice"]["piper_voice"]["en"] = "en_US-other-medium"
    assert k != audio.cache_key(cfg, "piper", "en", "hello")


class FakePiper:
    calls = []
    name = "piper"

    def __init__(self, cfg, language, allow_download=True):
        pass

    @staticmethod
    def available_offline(cfg, language):
        return True

    def groups(self, texts):
        return [[i] for i in range(len(texts))]

    def synthesize(self, texts, language):
        FakePiper.calls.extend(texts)
        return [engines.assemble(T.split_sentences(t), [_burst(0.2 * len(s.split())) for s in T.split_sentences(t)])
                for t in texts]


def test_cache_only_resynthesises_changed_segments(tmp_path, monkeypatch):
    monkeypatch.setattr(audio, "PiperEngine", FakePiper)
    cfg = make_cfg(root=tmp_path)
    cfg.data["voice"]["engine_order"] = ["piper"]
    FakePiper.calls = []
    clips = audio.synthesize(cfg, _script("One two three. Four five.", "Six seven eight nine."), tmp_path / "a")
    assert len(FakePiper.calls) == 2 and [c.segment for c in clips] == [0, 1]
    FakePiper.calls = []
    again = audio.synthesize(cfg, _script("One two three. Four five.", "Six seven eight nine. Ten."), tmp_path / "b")
    assert FakePiper.calls == ["Six seven eight nine. Ten."]
    assert again[0].duration == clips[0].duration and again[0].sentences == clips[0].sentences
    assert Path(again[1].path).exists()


def test_clips_are_mono_48k_wav_with_measured_duration(tmp_path, monkeypatch):
    import wave
    monkeypatch.setattr(audio, "PiperEngine", FakePiper)
    cfg = make_cfg(root=tmp_path)
    cfg.data["voice"]["engine_order"] = ["piper"]
    clip = audio.synthesize(cfg, _script("Hello there my friend."), tmp_path / "a")[0]
    with wave.open(clip.path) as w:
        assert (w.getnchannels(), w.getframerate(), w.getsampwidth()) == (1, 48000, 2)
        assert w.getnframes() / 48000.0 == pytest.approx(clip.duration, abs=0.002)
    assert clip.engine == "piper"


class FlakyGemini:
    """First group works, the second hits the quota."""
    name = "gemini"

    def __init__(self, cfg, language):
        self.n = 0

    def groups(self, texts):
        return [[i] for i in range(len(texts))]

    def synthesize(self, texts, language):
        self.n += 1
        if self.n > 1:
            raise engines.EngineError("Gemini TTS daily quota exhausted")
        return [engines.assemble(["Hi."], [_burst(1.0)]) for _ in texts]


def test_engine_failure_part_way_redoes_everything_with_next_engine(tmp_path, monkeypatch):
    monkeypatch.setattr(audio, "PiperEngine", FakePiper)
    monkeypatch.setattr(audio, "GeminiEngine", FlakyGemini)
    cfg = make_cfg(root=tmp_path)
    cfg.data["voice"]["engine_order"] = ["gemini", "piper"]
    FakePiper.calls = []
    clips = audio.synthesize(cfg, _script("One two.", "Three four.", "Five six."), tmp_path / "a")
    assert {c.engine for c in clips} == {"piper"}          # never mixed
    assert len(FakePiper.calls) == 3
    # the quota failure is remembered for the day, so the next run goes straight to piper
    assert list((tmp_path / ".cache" / "tts").glob("gemini_blocked_*"))


def test_mock_mode_makes_timed_silent_clips_without_models(tmp_path):
    cfg = make_cfg(root=tmp_path, mock=True)  # empty cache dir: no Piper voice available
    script = make_script("en")
    clips = audio.synthesize(cfg, script, tmp_path / "a")
    assert [c.engine for c in clips] == ["mock"] * len(script.segments)
    for seg, c in zip(script.segments, clips):
        expect = len(seg.narration.split()) * 60.0 / 150
        assert expect * 0.8 < c.duration < expect * 1.5 + 1.0
        assert c.sentences and c.sentences[-1]["end"] <= c.duration


# ------------------------------------------------------------------ Gemini REST (mocked, no network)

class _Resp:
    def __init__(self, status, payload):
        self.status_code, self._p, self.text = status, payload, str(payload)

    def json(self):
        return self._p


def test_gemini_request_uses_header_key_and_decodes_pcm(monkeypatch):
    import base64
    import requests
    seen = {}

    def fake_post(url, json=None, headers=None, timeout=None):
        seen.update(url=url, headers=headers, body=json)
        pcm = (np.sin(np.arange(24000 * 2) / 20.0) * 8000).astype("<i2").tobytes()
        part = {"inlineData": {"mimeType": "audio/L16;codec=pcm;rate=24000", "data": base64.b64encode(pcm).decode()}}
        return _Resp(200, {"candidates": [{"content": {"parts": [part]}}]})

    monkeypatch.setattr(requests, "post", fake_post)
    monkeypatch.setenv("GEMINI_API_KEY", "SECRET-KEY-123")
    cfg = make_cfg()
    cfg.data["voice"]["gemini_min_seconds_between_requests"] = 0
    eng = engines.GeminiEngine(cfg, "en")
    x = eng._request(["Hello world."], "en")
    assert seen["headers"]["x-goog-api-key"] == "SECRET-KEY-123"
    assert "SECRET" not in seen["url"] and "key=" not in seen["url"]
    assert seen["body"]["generationConfig"]["responseModalities"] == ["AUDIO"]
    # nothing but the narration may be sent: instruction text was read aloud by the model in live tests
    assert seen["body"]["contents"][0]["parts"][0]["text"] == "Hello world."
    assert abs(len(x) - 96000) < 100  # 2 s at 24 kHz resampled to 48 kHz


def test_gemini_needs_key_and_never_runs_in_mock(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(engines.EngineError):
        engines.GeminiEngine(make_cfg(), "en")
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    with pytest.raises(engines.EngineError):
        engines.GeminiEngine(make_cfg(mock=True), "en")


def test_gemini_batches_respect_word_budget(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    cfg = make_cfg()
    cfg.data["voice"]["gemini_batch_words"] = 20
    eng = engines.GeminiEngine(cfg, "en")
    texts = ["word " * 8] * 7
    groups = eng.groups(texts)
    assert sum(len(g) for g in groups) == 7 and all(len(g) <= 2 for g in groups)


# ------------------------------------------------------------------ real Piper (skipped if voices are not cached)

def _piper_ready(lang):
    cfg = make_cfg(root=ROOT)
    return engines.PiperEngine.available_offline(cfg, lang)


@pytest.mark.skipif(not _piper_ready("en") or not _piper_ready("hi"), reason="Piper voices not cached in .cache/piper")
@pytest.mark.parametrize("lang", ["en", "hi"])
def test_real_piper_speaks_with_good_timings(lang, tmp_path):
    cfg = make_cfg(root=ROOT)
    cfg.data["voice"]["engine_order"] = ["piper"]
    script = make_script(lang, n=2)
    clips = audio.synthesize(cfg, script, tmp_path)
    for seg, c in zip(script.segments, clips):
        words = len(seg.narration.split())
        assert c.engine == "piper"
        assert 0.25 * words < c.duration < 0.9 * words + 2          # roughly 70-240 words per minute
        assert c.sentences[0]["start"] >= 0 and c.sentences[-1]["end"] <= c.duration
        x, sr = W.read_wav(Path(c.path))
        assert sr == 48000 and float(np.max(np.abs(x))) < 0.96 and float(np.max(np.abs(x))) > 0.1


# ------------------------------------------------------------------ robustness

def test_clean_text_strips_emoji_and_control_characters():
    assert T.clean_text("Hello \U0001F600 world\x07!\n\nNext") == "Hello world !  Next".replace("!  ", "! ")


def test_truncated_known_voice_is_not_treated_as_cached(tmp_path):
    (tmp_path / "en_US-joe-medium.onnx").write_bytes(b"x" * 2_000_000)
    (tmp_path / "en_US-joe-medium.onnx.json").write_bytes(b"{}" * 10)
    assert not engines.piper_cached(tmp_path, "en_US-joe-medium")


def test_voice_download_verifies_checksum_and_reports_clearly(tmp_path, monkeypatch):
    import requests

    class R:
        headers = {"Content-Length": "6284"}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def raise_for_status(self):
            pass

        def iter_content(self, n):
            yield b"x" * 6284  # right size, wrong content

    monkeypatch.setattr(requests, "get", lambda *a, **k: R())
    monkeypatch.setattr(engines.time, "sleep", lambda s: None)
    with pytest.raises(engines.EngineError) as e:
        engines.download_piper_voice(tmp_path, "en_US-joe-medium")
    assert "checksum" in str(e.value) and "huggingface.co" in str(e.value)
    assert not list(tmp_path.glob("*.part"))


def test_default_pace_matches_configured_words_per_minute():
    cfg = make_cfg()
    assert cfg.get("voice.piper_length_scale.en") > 1.1 and cfg.get("voice.piper_length_scale.hi") > 1.1
    assert 148 <= cfg.get("voice.words_per_minute.en") <= 158 and 138 <= cfg.get("voice.words_per_minute.hi") <= 148
