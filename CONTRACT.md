# Module contract

Read `wealthdocs/models.py`, `wealthdocs/config.py`, `wealthdocs/pipeline.py` and `config/channel.yaml` first.
They are fixed. Each module below must export exactly these names from its package `__init__.py`.

## wealthdocs/history.py
- `History.load(cfg) -> History` reads `data/history.json` (missing file = empty history).
- `history.already_published(date) -> bool`, `history.record(date, outcome: dict)`, `history.save()`.
- `history.plan_kind(date) -> "documentary" | "opportunity"`, `history.plan_language(date) -> "en" | "hi"`
  from `channel.kind_mode` / `channel.language_mode`. Deterministic from the date, so a missed day is never made up later.
- `history.recent_subjects(days) -> list[str]` (slugs and subjects) to avoid repeats.

## wealthdocs/research/
- `fetch_news(cfg) -> list[NewsItem]` free RSS feeds from `config/feeds.yaml`, newest first, de-duplicated, age-limited.
- `select_topic(cfg, llm, history, date, kind, language, news) -> Topic`
- `build_pack(cfg, llm, topic) -> ResearchPack` Wikipedia + Wikidata + news article text; sources numbered S1..Sn.

## wealthdocs/llm/
- `get_llm(cfg) -> LLM`; `MockLLM` when `cfg.mock`.
- `llm.json(prompt, *, system=None, schema=None, role="text", grounded=False, temperature=0.4) -> dict | list`
- `llm.text(prompt, *, system=None, role="text", grounded=False, temperature=0.4) -> str`
- `role` is "text" or "review" and picks the model list from config. `grounded=True` asks for Google Search
  grounding and silently falls back to ungrounded if the key does not allow it.
- `llm.can_ground -> bool`. Raises `LLMError` after retries are exhausted.

## wealthdocs/writing/
- `write_script(cfg, llm, pack) -> Script`
- `review(cfg, llm, script, pack) -> QAReport`
- `revise(cfg, llm, script, pack, report) -> Script`
- `fit_duration(cfg, llm, script, pack, measured_seconds) -> Script` adds or removes real content; unchanged
  segments keep identical narration text (audio is cached by text).

## wealthdocs/visuals/
- `gather(cfg, script, workdir) -> list[VisualAsset]` at least one asset for every segment.
- `thumbnail(cfg, script, assets, out_path) -> Path` 1280x720 JPEG under 2 MB.

## wealthdocs/audio/
- `synthesize(cfg, script, workdir) -> list[AudioClip]` one clip per segment, in order, one engine for the whole video,
  cached on disk by hash of (engine, voice, language, text).

## wealthdocs/video/
- `render(cfg, script, clips, assets, workdir) -> RenderResult`
- `verify(cfg, result, script, clips, assets) -> list[Check]`

## wealthdocs/publish/
- `metadata.build(cfg, script, pack, assets, result) -> dict` keys: title, description, tags, category_id, privacy,
  language, made_for_kids, thumbnail_path, srt_path.
- `youtube.upload(cfg, meta, result) -> {"video_id": str, "url": str}`

## Rules for every module
- Python 3.9 compatible (`from __future__ import annotations`), runs on Ubuntu in GitHub Actions with Python 3.12.
- `cfg.mock` true means: no network and no API calls at all; use built-in offline fixtures so the full pipeline runs.
- Secrets only through `cfg.secret("NAME")`. Never print, log or write a secret. Nothing paid, no free trials.
- Network calls: timeouts, polite User-Agent `wealthdocs/1.0 (YouTube documentary bot)`, retries with backoff.
- Tests in `tests/test_<module>.py`, offline, fast, run with `python -m pytest -q`.
