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
(`voice.gemini_batch_words`, default 600 words, paragraphs separated by blank lines) and the audio is cut back into
sentences and segments by joint alignment of the quiet gaps against the character proportions (dynamic programming,
`wav.align_boundaries`), so one wrong cut cannot shift the later ones.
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
- The newest docs show the Interactions API in their examples; Google Cloud's page still shows `generateContent`.
  The code uses `generateContent`, which was verified live (below).

### Live test results (2026-12-31, real key, 9 TTS requests in total)

- `generateContent` on `gemini-3.8-flash-tts` works as implemented (200 on the first try; shape, voice `Charon`,
  response `inlineData` PCM 24 kHz all as expected). The Interactions API was not needed.
- **The model reads any instruction text aloud.** My first prompt ("Read the following ... in a steady voice ...") was
  spoken at the start of the audio (about 12 s of it), which also shifted every split. The request now contains only
  the narration (paragraphs separated by blank lines). A style can be set with `voice.gemini_style.<lang>`; it is
  sent as "Say <style>:" and was not live-tested, so leave it empty unless you listen first.
- English batch of 301 words (10 segments): 30 s request time, 112 s of audio. Hindi batch of 325 words: 17 s,
  104 s of audio. Long English batch of 659 words (22 segments): 40 s, 226 s of audio. Hindi is accepted with the
  same request shape.
- Split check (no ears, so by proportion): per-segment words/min after cutting, worst deviation from the median:
  English 15 % (median 167 wpm), Hindi 22 % (median 203 wpm), long English 23 % (median 187 wpm). Cuts always fall in
  silent gaps of at least 0.15 s, so they never slice a word; the deviation is the model's own pace variation
  between sentences, not misplaced boundaries. A single 30-word segment requested alone ran at 163 wpm.
- Rate limits: the responses carry no rate-limit headers and no request hit a 429, so the real quota was not
  observed (I did not try to exhaust it). The 9 requests succeeded within about 25 minutes while another job used
  the same key for text. The daily number remains unknown; community reports range from 10 to 100 per day.
- Speaking rates measured on the fixture scripts, clip length including pauses (words per minute):
  Gemini EN 154, HI 179; Piper EN 176, HI 162. Raw speech only: Gemini EN 167, HI 203; Piper EN 184, HI 168.
  Both engines are faster than the 150/135 first estimates; `voice.words_per_minute_by_engine` holds the measured
  values and `voice.words_per_minute` keeps its meaning. The pipeline measures real audio anyway.
- Samples to compare by ear: `work/samples/voice/gemini_en.wav`, `gemini_hi.wav`, `piper_en.wav`, `piper_hi.wav`
  (same 10 fixture segments; `gemini_*_raw.wav` is the uncut model output).

Verdict: a daily video needs 3 requests of up to 600 words, plus re-synthesis of changed groups when the script is
re-fitted (up to 3 rounds): typically 3-6, worst case about 12 requests a day. That fits a 100/day quota but not a
10/day quota, and Google does not publish the number. A mid-video failure is handled: the whole video is redone with
Piper (covered by `test_engine_failure_part_way_redoes_everything_with_next_engine`) and a quota error is remembered
for the day. Even so, `engine_order` stays `["piper"]`: with an unproven quota Gemini would voice some days and
Piper others, which gives the channel an inconsistent narrator, and I cannot judge by ear that Gemini is better.
Switch to `["gemini", "piper"]` after listening to the samples and watching a week of quota behaviour.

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

## Reliability and polish pass (2026-12-31)

**Preflight:** `wealthdocs.video.self_test(cfg)` and `wealthdocs.audio.self_test(cfg, ("en", "hi"))` each return a
list of `Check` and never raise. Video: ffmpeg/ffprobe found, version, every filter and encoder the render uses,
fonts, free disk, and a real 1-frame `ass` render of Latin and Devanagari text. Audio: numpy/onnxruntime/piper
import, voice download and verification, one real synthesis per language.

**Bad inputs never fail the render.** Pictures go through `load_still`: CMYK, greyscale, 16-bit, palette, alpha
(flattened on navy), animated GIF/WebP (first frame), EXIF rotation, 8000x6000 photos (shrunk to 4096 px), tiny
photos, extreme panoramas/portraits (fitted over a blurred copy). Corrupt, zero-byte, blank or near-black files and
undecodable videos are dropped; the segment's other visuals take the time, or a branded fallback frame is used. If
ffmpeg itself fails on a segment it is retried with one still, then with the fallback frame. Everything dropped is
written to `render_notes.json` next to the MP4 and verify() reports it as the non-blocking check
`visual_fallbacks_used`. A segment never gets visuals shorter than 1.5 s (extra assets are ignored for short
segments). Emoji and control characters are stripped from captions and speech; quotes, backslashes, braces, colons,
percent signs and newlines are safe in ASS. Paths with spaces and non-ASCII characters work (tested).
Piper sentences that fail are retried as plain letters and finally replaced by a pause, so one odd sentence cannot
stop the video. Drills: `tests/test_video_drills.py`.

**Sync:** audio is laid on the same frame grid as the video (every clip padded to whole frames, sample positions
rounded once from the absolute frame number), so nothing accumulates. Measured with 50 segments of awkward lengths
(61 s file, tone onsets decoded from the final MP4): error 2.0 ms at the first segment, 2.7 ms at the last (AAC
priming only), frame count equals the plan. `work/mock-en/video` (8.6 min): MP4 length equals narration length
(515.6 s). verify() also compares the video and audio stream durations when ffprobe is present (`audio_video_in_sync`).

**Ubuntu 24.04 (ffmpeg 6.1) compatibility:** the render uses only filters and options present since ffmpeg 4.x
(`ass` with `fontsdir` and `shaping`, `zoompan`, `xfade` (4.3), `overlay`, `loudnorm`, `alimiter`, `boxblur`,
`-stream_loop`, `concat` demuxer); it does not use `-/filter_complex`, `-fps_mode` or other newer options (tests use
`-fps_mode` and `-display_rotation` only to make inputs and tolerate their absence). The self-test checks
the filter and encoder list of whatever ffmpeg is installed. Fonts are loaded from `assets/fonts` via `fontsdir`
(libass), so no system fonts are needed. Piper on Python 3.12 Linux x86_64: `piper-tts` 1.9.3 ships a
`cp39-abi3-manylinux_2_17_x86_64` wheel (bundles espeak-ng data), `onnxruntime` 1.32 has a `cp312 manylinux_2_28_x86_64`
wheel, `numpy` 2.x has `cp312` wheels. Voice files are downloaded from Hugging Face with a 15 s connect / 90 s read
timeout, 4 attempts, and verified by size and md5 (known values for the two default voices, Content-Length for others).

**Resources:** pieces are deleted after the concat, canvases/narration/intermediate files after the final mux
(`video.keep_intermediates: true` keeps them); x264 threads capped at 4 (`video.threads`); every ffmpeg call has a hard
timeout (pieces 300 s + 12 s per second of video, concat/mux/audio 900 s) and a hung process is killed and reported.

**Look:** stills alternate six moves in a running count across the whole film (zoom in, pan right, zoom out, pan
left, zoom in drifting up, zoom in drifting right); soft gradient under the captions and behind the top labels;
Devanagari captions and labels are scaled 1.2x so they look the same size as Latin ones; a thin gold progress bar
along the bottom edge; an attribution chip ("Photo: author / licence") on third-party pictures whose licence is not
public domain/CC0 while they are on screen; intro with the title, the subject and the channel name over a darkened,
blurred first picture; outro with image credits, a one-line takeaway (first sentence of the last conclusion/lessons
segment) and the pointer to the description. No background music: a procedurally generated bed was not added because
I cannot judge by ear that it sounds acceptable, so the default (and only) setting is none.

**Pace:** Piper `piper_length_scale` is 1.25 (en) and 1.24 (hi); measured on the fixture scripts, clip length including
pauses, 153.2 wpm English and 143.0 wpm Hindi (was 176 / 162 at 1.0). `voice.words_per_minute` is 153 / 143.

## Numbers in speech (2026-12-31)

The script writer now writes years, amounts and percentages as digits; `audio/text.py` is the only place that turns
them into spoken words, and `tests/test_numbers.py` (about 290 cases) pins the behaviour. Captions and the SRT keep
the written text; only the string sent to the voice is normalised.

- Years: four-digit 1100-2199 read as years ("twenty twenty-three", "two thousand eight", "nineteen oh-five";
  Hindi "दो हज़ार तेईस", "उन्नीस सौ तिरानवे", "इक्कीस सौ"), unless a count noun follows ("2000 people" is a quantity).
- Ranges "2023-24", "1990-95", "1998-2004", "3-5", "$5-10 million" become "to" / "से"; decades "1990s" / "1990 के दशक";
  dates ("April 5, 1993", "5 अप्रैल 1993"); times (9:30 am); ordinals (English 1st, Hindi 21वीं -> इक्कीसवीं, 6वीं -> छठी).
- Money: `$`, `US$`, `A$`, `₹`, `Rs`, `Rs.`, `INR`, `€`, `£`, `¥`, scales (million, billion, lakh, crore, k, M, bn, अरब, करोड़,
  लाख ...); "44 अरब डॉलर", "₹1.5 लाख करोड़"; Western and Indian comma grouping (1,000,000 and 1,00,000); decimals;
  percentages; negatives ("minus", "माइनस"); multipliers (2x, 1.5x).
- Traps: 5G, COVID-19, S&P 500, 24x7, Q3, FY24, Web 3.0, iPhone 15, 401(k), 3D, 10-K. Hindi spells acronyms and
  common brand names in Devanagari because the Hindi voice was trained without Latin text.
- Hindi 0-99 are my own table (num2words has no Hindi); verified word by word against an independently typed list in the
  tests. Two corrections were made: 44 is चौवालीस (was चौंतालीस) and 79 is उन्यासी (was उनासी). English uses num2words.

**Cache:** `NORMALIZER_VERSION` in `audio/text.py` is part of every TTS cache key. Bump it whenever the spoken form of
any text can change; old `.cache/tts` entries (also on GitHub) are then ignored instead of replayed.
