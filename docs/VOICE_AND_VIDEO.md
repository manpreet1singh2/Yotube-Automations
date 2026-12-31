# Voice and video

Code: `wealthdocs/audio/` (narration) and `wealthdocs/video/` (ffmpeg render and checks).
Tests: `tests/test_audio.py`, `tests/test_video.py` (fixtures in `tests/media_fixtures.py`).

## Voice engines

`voice.engine_order` in `config/channel.yaml` lists the engines. One engine voices the whole video. If the
first fails part-way (quota, network, missing voice) everything is redone with the next one; voices are never
mixed. Results are cached on disk in `.cache/tts/<engine>/` by hash of (engine, voice, language, text), so after
`fit_duration` only the changed segments are synthesised again.

Each segment becomes a mono 48 kHz WAV with a 0.12 s lead-in and a 0.35 s tail. Sentences are separated by
natural pauses (0.40 s after `.` and `!`, 0.45 s after `?`, 0.30 s after `:`/`;`). `AudioClip.sentences` holds the
sentence timings used for captions. Speech level is normalised per clip (about -20 dBFS speech RMS, peak below
0.95); the video step does the final -16 LUFS pass.

Numbers are spelled out before synthesis (English and Hindi): `$1.2 billion`, `$2.5M`, `15%`, `₹500 करोड़`,
`₹2.5 लाख करोड़`, years (`1999` as "nineteen ninety-nine" / "उन्नीस सौ निन्यानवे"), decades, ordinals,
`Dr.`/`Inc.`/`U.S.`, Devanagari digits. Captions keep the original text; only the speech uses the spoken form.

### 1. Gemini TTS (opt-in, not the default)

Implemented over REST with `requests`: `POST https://generativelanguage.googleapis.com/v1beta/models/<model>:generateContent`,
key in the `x-goog-api-key` header only, `responseModalities: ["AUDIO"]`, `speechConfig.voiceConfig.prebuiltVoiceConfig`.
Output is 24 kHz mono 16-bit PCM (WAV or raw L16), resampled to 48 kHz. Several segments go into one request
(`voice.gemini_batch_words`, default 330 words, paragraphs separated by blank lines) and the audio is cut back into
segments at the quietest point near each expected boundary (sentence timings are found the same way).
Requests are spaced 21 s apart and 429 responses are retried; a "per day" quota error ends the engine and is
remembered for the day in `.cache/tts/gemini_blocked_<date>`.

What the docs say (checked 2026-12-31):

- Models: `gemini-3.8-flash-tts` (higher quality), `gemini-3.8-flash-lite-tts` (faster, cheaper), older
  `gemini-3.1-flash-tts-preview` and `gemini-2.5-pro-preview-tts`. Source: https://aistudio.google.com/docs/speech-generation
  (the old URL https://ai.google.dev/gemini-api/docs/speech-generation redirects there).
- 30 prebuilt voices (Charon, Kore, Puck, ...), Hindi supported, language auto-detected. Requires API version `v1beta`.
- Model page: input limit 8,192 tokens, output limit 16,384 tokens (about 10 minutes of audio at 25 tokens/s).
  https://aistudio.google.com/docs/models/gemini-3.8-flash-tts
- Pricing page lists "Free of charge" in the free tier for input and output of `gemini-3.8-flash-tts`,
  `gemini-3.8-flash-lite-tts` and `gemini-3.1-flash-tts-preview`. https://aistudio.google.com/docs/pricing
- The rate-limit page publishes NO free-tier number for TTS (https://aistudio.google.com/docs/rate-limits); the
  real per-project limits are only visible in the AI Studio rate-limit dashboard.
- Community reports disagree and say the free quota was cut sharply: about 3 requests/min and 10 requests/day
  ( https://discuss.ai.google.dev/t/ai-studio-generate-speech-gemini-tts-11-3/198051 ) versus 10 RPM / 100 RPD
  (reports of 100/day even on Tier 1). Treat these as unofficial.
- The newest docs show the Interactions API (`/v1beta/interactions`) in their examples; Google Cloud's page still
  shows `generateContent` with `response_modalities: ["AUDIO"]`. The code uses `generateContent`. It could not be
  tested here (no key on this machine), so the first real run is the test; if the endpoint answers 404/400 the next
  model in `gemini.tts_models` is tried and then the whole engine fails over to Piper.

Verdict: a daily video needs about 1,400 words, i.e. 4-5 requests of up to 330 words, plus re-synthesis of changed
groups when the script is re-fitted (up to 3 rounds), so 5-15 requests a day. That fits a 100/day quota but not
reliably a 10/day quota, and the number is not guaranteed by Google. Gemini TTS therefore stays opt-in:
set `voice.engine_order: ["gemini", "piper"]` to try it. A failure costs nothing but a few requests; Piper takes over.
Gemini audio is also not guaranteed to follow the text exactly; the code rejects audio shorter than half a second
but cannot detect skipped words, so listen to the first Gemini video before enabling it permanently.

### 2. Piper (default, guaranteed)

Free, offline neural TTS: `pip install piper-tts` (import name `piper_tts`; software licence GPL-3.0, used only
as a tool, the generated audio is not affected). Voices come from https://huggingface.co/rhasspy/piper-voices and are
downloaded on first use into `.cache/piper/` (git-ignored, about 63 MB per voice; cache this folder in CI).
Piper synthesises sentence by sentence, so timings are exact. It runs about 10-20x faster than real time on a CPU.

Voices (licence read from each voice's MODEL_CARD on 2026-12-31):

| Language | Voice | Training data | Licence | Commercial use |
|---|---|---|---|---|
| English | `en_US-joe-medium` (male) | OHF-Voice voice-datasets | CC0 | yes |
| Hindi | `hi_IN-rasa_male-medium` (male) | AI4Bharat Rasa (Varadhan et al., Interspeech 2024) | CC BY 4.0 | yes, with attribution |

Attribution for Hindi videos: add a line such as "Voice: AI4Bharat Rasa dataset (CC BY 4.0)" to the video
description (the publish module should do this when `language == "hi"`).

Rejected because their data is non-commercial (CC BY-NC-SA 4.0): `en_US-ryan-*` (RyanSpeech),
`en_US-hfc_*` (Hi-Fi Captain), `hi_IN-pratham-medium` and `hi_IN-priyamvada-medium` (AI4Bharat IndicNLP corpus).
`hi_IN-rohan-medium` (IIT Madras IndicTTS) has a separate licence PDF that was not verified, so it is not used.
Other safe English options: `en_US-john-medium` (public domain), `en_US-ljspeech-high` (public domain),
`en_US-libritts_r-medium` (CC BY 4.0, 904 speakers). Change `voice.piper_voice` to switch; the cache key includes the voice.
The Rasa training set excluded lines with digits or Latin letters, which is why numbers are always spelled out in
Hindi before synthesis.

### Mock mode

`cfg.mock`: no network. Piper is used if its voice is already in `.cache/piper/`; otherwise quiet tone bursts
whose length is words / `voice.words_per_minute`, with the same sentence timing structure.

## Video render

`video.render(cfg, script, clips, assets, workdir)`; all video work is done by ffmpeg subprocesses (no moviepy).

- Timeline: intro card (`duration.intro_seconds`), each segment for exactly its clip length rounded up to whole
  frames (so audio and video cannot drift), outro card (`duration.outro_seconds`).
- Each segment is rendered as its own H.264 piece (visuals in list order, time split evenly, 0.4 s crossfades),
  then all pieces are joined with stream copy (`concat` demuxer). Memory stays small and a crash loses one piece.
- Stills: Pillow builds a 2x canvas (picture cover-cropped when 1.45-2.2 aspect and at least half the frame width;
  otherwise fitted over a blurred, darkened enlargement of itself, never stretched). `zoompan` then runs a slow
  zoom in/out or pan (7%) on the 2x canvas, which keeps sub-pixel steps invisible. Cards zoom only 2.5%.
  Videos are looped or trimmed to fit, muted, scaled and cropped to fill (same blurred-background rule).
- Captions: sentence level, at most two lines (42 characters per line English, 34 Hindi), timed from
  `AudioClip.sentences`, burned in with ffmpeg's `ass` filter with `shaping=complex` (libass + HarfBuzz) and
  `fontsdir=assets/fonts`. Note: the `subtitles` filter does NOT shape Devanagari correctly in the tested build
  (vowel signs land in the wrong place); `ass` with `shaping=complex` does. Latin words and dashes inside Hindi text
  are switched to Noto Sans because Noto Sans Devanagari has no Latin letters or em dash.
  The same cues are written to `captions.srt` (`RenderResult.srt_path`).
- Labels: segments with `claim_kind` prediction / possibility / opinion carry a persistent amber label top right
  ("PREDICTION — not a guarantee", "POSSIBILITY — may not happen", "OPINION — not a proven fact"; Hindi versions in
  `captions.py`). The `on_screen` heading shows top left for 4.5 s when a new section starts.
- Intro card: gradient background, script title, channel name. Outro card: "Sources and image credits" with up to six
  distinct author/licence lines taken from the visual assets (generated cards excluded) and a pointer to the
  description for the full source list.
- Audio: all clips are laid on one timeline, loudness measured and normalised in two passes (`loudnorm`, linear,
  I=-16 LUFS, TP=-1.5 dBTP) with a limiter, AAC 192k stereo 48 kHz. No music.
- Output: H.264 High, yuv420p, 30 fps, `-preset veryfast -crf 20 -maxrate 10M -bufsize 20M`, keyframe every 2 s,
  `+faststart`. Settings can be overridden with `video.preset`, `video.crf`, `video.maxrate`.
- Chapters: one per section change, first at 0:00, each at least 10 s (short ones merge into a neighbour). If that
  leaves fewer than three, roughly one chapter per minute is used instead.

`video.verify` checks (blocking unless noted): file decodes cleanly, duration within `duration.min..max`, duration
equals the planned timeline within 1 s, H.264 / yuv420p / WxH / fps, AAC 48 kHz, no silence over 3 s inside the
narration, no black run over 2 s, integrated loudness -19..-13 LUFS and true peak under -0.5 dBTP, SRT covers the
narration, every segment has a visual, chapters valid (non-blocking), at least three chapters (non-blocking).

## Binaries

Resolution order: `FFMPEG_BIN` / `FFPROBE_BIN`, then `PATH`, then `imageio-ffmpeg` (a static ffmpeg without
ffprobe; probing then parses `ffmpeg -i`). The ffmpeg must include libass with HarfBuzz and libx264.
CI (Ubuntu): `sudo apt-get install -y ffmpeg` (Ubuntu's build includes libass, harfbuzz, fontconfig, x264 and ffprobe).

## Measured speed

On this MacBook (10 cores), a 39 s test video at full 1920x1080 with 6 segments (portrait, crossfaded pair, video,
wide stills) rendered in 9.7 s in total, of which 7.9 s was the per-segment ffmpeg pieces: about 4x real time overall.
At 640x360 the same job takes 3.2 s. Linear extrapolation to 9 minutes gives about 2.3 minutes here.
The GitHub runner has 4 shared vCPUs; `zoompan` is single-threaded and x264 scales with cores, so allow 3-4x slower,
and real photographs encode slower than these gradients (allow another 1.5x): estimated 10-14 minutes for a
9-minute video, comfortably under 40. Piper narration for 1,400 words takes under 2 minutes including model load.
