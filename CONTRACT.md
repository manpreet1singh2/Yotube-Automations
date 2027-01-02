# Module contract

Read `wealthdocs/models.py`, `wealthdocs/config.py`, `wealthdocs/pipeline.py` and `config/channel.yaml` first.
They are fixed. Each module below must export exactly these names from its package `__init__.py`.

## wealthdocs/history.py
- `History.load(cfg) -> History` reads `data/history.json` (missing file = empty history; an unreadable file is moved aside to `history.corrupt-<time>.json` and history starts empty).
- `history.already_published(date) -> bool`, `history.record(date, outcome: dict)` (sets `date`, defaults `published` to false), `history.save()` (atomic write; failed, unpublished day records older than 60 days are dropped).
- `history.plan_kind(date) -> "documentary" | "opportunity"`, `history.plan_language(date) -> "en" | "hi"`
  from `channel.kind_mode` / `channel.language_mode`. Deterministic from the date, so a missed day is never made up later.
- `history.recent_subjects(days, today=None) -> list[str]` (slugs and subjects of entries from the last `days` days, newest first) to avoid repeats.
- Module level: `merge_entries(base, other)` and `parse_history_text(text)`, used by `scripts/merge_history.py`.

## wealthdocs/research/
Exports: `fetch_news`, `select_topic`, `build_pack`, and the errors `ResearchError`, `SubjectFailed`, `SourcesDown`, `NoTopic`.
- `fetch_news(cfg, client=None, now=None) -> list[NewsItem]` free RSS feeds from `config/feeds.yaml`, newest first, de-duplicated, age-limited. Never raises: an unreachable feed is skipped; the result may be `[]`.
- `select_topic(cfg, llm, history, date, kind, language, news, exclude=None) -> Topic`. `exclude` is a list of slugs or subjects that must not be chosen. Raises `NoTopic` when no news-supported opportunity theme exists.
- `build_pack(cfg, llm, topic, client=None) -> ResearchPack` Wikipedia + Wikidata + news article text; sources numbered S1..Sn. Raises `SubjectFailed` (this subject cannot be researched, for example too few independent sources) or `SourcesDown` (network or Wikipedia down, other subjects will fail the same way).

## wealthdocs/llm/
Exports: `get_llm`, `LLM`, `GeminiLLM`, `MockLLM`, `LLMError`, `extract_json`, `CloudflareLLM`, `ChainLLM`.
- `get_llm(cfg) -> LLM`. Returns `MockLLM` when `cfg.mock`. Otherwise a `ChainLLM` that follows the ordered `provider:model` lists `llm.text_chain`, `llm.review_chain`, `llm.fast_chain` across Gemini and, when `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID` are both set, Cloudflare Workers AI. Raises `LLMError` if no provider is usable.
- `llm.json(prompt, *, system=None, schema=None, role="text", grounded=False, temperature=0.4) -> dict | list`
- `llm.text(prompt, *, system=None, role="text", grounded=False, temperature=0.4) -> str`
- `role` is `"text"`, `"review"`, `"fast"` or `"light_review"` and picks the chain (`llm.text_chain`, `llm.review_chain`, `llm.fast_chain`, `llm.light_review_chain`). Any other value means `"text"`. `grounded=True` asks for Google Search
  grounding and falls back to ungrounded if the key or provider does not allow it (Cloudflare never grounds).
- `llm.can_ground -> bool`. `LLMError` is raised after retries and all chain entries are exhausted; `LLMError.api_wide` is true when the whole API is unusable (quota, outage, bad key), false when only this answer was unusable.
- One run may make at most `llm.max_requests_per_run` generation requests across all providers and may spend at most `llm.max_minutes_per_run` minutes on them (one shared `RequestBudget`, `llm.req_budget`); reaching either raises an api-wide `LLMError`. In a chain, only the last usable entry is patient with overload and timeouts; every other entry hands over after one retry. `llm.log_summary(prefix)` logs the run's totals. `llm.review_chain` is a fixed allow-list of models trusted to fact-check. `llm.light_review_chain` is a separate, never-defaulted list of backup reviewers (role `light_review`, empty = off); the writing engine asks it only when no entry of the review chain is usable because the whole API failed, and only with the sentence-by-sentence evidence check and the overall review. `llm.light_review_gap_seconds` is the pause between two calls to it. See `docs/GEMINI.md`, "Light reviewers".
- `extract_json(text)` parses JSON out of a model reply (handles code fences and truncated output).

## wealthdocs/writing/
Exports: `write_script`, `review`, `revise`, `fit_duration`.
- `write_script(cfg, llm, pack, evergreen=False) -> Script`. `evergreen=True` is for reserve scripts that may be published weeks later: no "latest developments" beat and absolute dates only.
- `review(cfg, llm, script, pack, evergreen=None) -> QAReport` deterministic checks plus an AI review (AI review skipped in mock mode). When no strong reviewer is usable the light reviewers (`llm.light_review_chain`) take over with the sentence-by-sentence evidence check; raises an api-wide `LLMError` when no reviewer of either chain is available.
- `revise(cfg, llm, script, pack, report, evergreen=None) -> Script` removes unsupported content in code, restores the disclaimer and rebuilds length with new sourced segments. The pipeline repairs and re-reviews a failing script up to `writing.max_revisions` times (default 3): the first repair cuts single unsupported sentences, later ones are strict (whole segments removed, a twice-failed title or description replaced by a claim-free one). Every round ends with a full review. The final review after the voice step gets one strict repair too (spoken again, must still measure 8 to 10 minutes); a stored spare script is never rewritten. Text written by the program itself, word for word (disclaimer line, neutral replacement for a dropped hook or conclusion, fallback title and description), is not sent to the AI fact check; fixed checks still apply.
- `fit_duration(cfg, llm, script, pack, measured_seconds) -> Script` adds or removes real content; unchanged
  segments keep identical narration text (audio is cached by text).

## wealthdocs/visuals/
Exports: `gather`, `thumbnail`, `text_shaping_ok`, `relevance_checks`.
- `gather(cfg, script, workdir) -> list[VisualAsset]` at least one asset for every segment; a photo or clip is used only if it matches its segment, otherwise a designed card.
- `thumbnail(cfg, script, assets, out_path) -> Path` 1280x720 JPEG under 2 MB. Never fails: falls back to a designed thumbnail.
- `relevance_checks(script, assets) -> list[Check]` blocking only when a picture could show the wrong person; always at least one passing check.
- `text_shaping_ok(language="hi") -> bool` true when text in that language is shaped correctly on this machine.

## wealthdocs/audio/
Exports: `synthesize`, `cache_key`, `EngineError`, `self_test`.
- `synthesize(cfg, script, workdir) -> list[AudioClip]` one clip per segment, in order, one engine for the whole video (tries `voice.engine_order` in turn; `EngineError` if none works),
  cached on disk by hash of (engine, voice, language, text).
- `cache_key(cfg, engine, language, text) -> str`
- `self_test(cfg, languages=("en",), allow_download=True) -> list[Check]` setup check for the voice stack; never raises.

## wealthdocs/video/
Exports: `render`, `verify`, `self_test`, `RenderError`.
- `render(cfg, script, clips, assets, workdir) -> RenderResult`
- `verify(cfg, result, script, clips, assets) -> list[Check]`
- `self_test(cfg, workdir=None) -> list[Check]` ffmpeg, libass, fonts and Hindi shaping check; never raises.

## wealthdocs/publish/
Exports the two modules `metadata` and `youtube`.
- `metadata.build(cfg, script, pack, assets, result) -> dict` keys: title, description, tags, category_id, privacy,
  language, made_for_kids, thumbnail_path, srt_path (plus fields the uploader needs; read `publish/metadata.py`).
- `youtube.upload(cfg, meta, result) -> {"video_id": str, "url": str}`. Raises `AlreadyUploaded` (today's video already exists on YouTube; carries `video_id` and `title`) or `UploadError`. Thumbnail and captions are best effort after the video is live.
- `youtube.has_credentials(cfg) -> bool`, `youtube.find_todays_upload(cfg) -> {"video_id", "title", "url"} | None`, `youtube.channel_info(cfg) -> {"title", "id"}`, `youtube.refresh_access_token(cfg) -> str`.

## wealthdocs/reserve.py
Spare documentary scripts in `data/reserve/` (at most `reserve.max`, valid `reserve.max_age_days`). Written by `python -m wealthdocs reserve` after the day's video is published; used only when no new script could be produced and the run was started with `--use-reserve` (the workflow passes it from 20:30 India time, on the day's third attempt, or when the owner ticks it). A spare is voiced and measured when it is written, so using it needs no AI call unless its length must be rewritten. The state machine is in the module docstring.

## wealthdocs/pipeline.py, preflight.py, report.py
- `pipeline.run(cfg, date=None, publish=True, kind=None, language=None, workdir=None) -> dict` one channel day. Raises `NotPublished` (subclasses: `AlreadyPublished`, `Stopped`) with `.attempts` and `.workdir`. On a failed publishing run it records a `published: false` entry via `pipeline.record_failure(cfg, date, reason, attempts, kind=None, language=None)`, which also adds 1 to the day's `failed_runs` and sets `updated`; `scripts/ci_mode.py` reads both to allow at most `MAX_ATTEMPTS` attempts a day, `MIN_GAP_MINUTES` apart. `FinalChecksFailed(NotPublished)` means the finished video failed a blocking check. `python -m wealthdocs note-failure --date D --reason R` records a run that was killed before it wrote `work/run-result.json`.
- `wealthdocs/redact.py`: `mask_values(text, cfg=None)` replaces the exact value of every configured secret and is applied to everything written to `work/` and to `data/history.json`; `scrub(text, cfg=None)` also removes `name=value` credentials, Bearer tokens and URL query strings and is applied to failure reasons only.
- `preflight.run_checks(cfg, offline=False) -> list[Check]`, `preflight.ok(checks) -> bool`.
- `report.build(status, outcome=None, reason="", attempts=None, workdir=None, date="") -> dict` and `report.write(cfg, result)` write `work/run-result.json` and the GitHub job summary.

## Rules for every module
- Python 3.9 compatible (`from __future__ import annotations`), runs on Ubuntu in GitHub Actions with Python 3.12.
- `cfg.mock` true means: no network and no API calls at all; use built-in offline fixtures so the full pipeline runs.
- Secrets only through `cfg.secret("NAME")`. Never print, log or write a secret. Nothing paid, no free trials.
- Network calls: timeouts, polite User-Agent `wealthdocs/1.0 (YouTube documentary bot)`, retries with backoff.
- Tests in `tests/test_<module>.py`, offline, fast, run with `python -m pytest -q`.
- Reviews fail closed: a claim-check or overall-review answer that is empty, partial, cut off or cannot be matched to the segments is asked for once more and then counts as "not reviewed" (blocking check `llm_review_completed`), never as a pass.
