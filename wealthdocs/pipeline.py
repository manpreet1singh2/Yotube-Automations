"""The daily run: research -> script -> voice -> visuals -> video -> checks -> publish -> history.

Nothing is published unless every blocking check passes. At most one video per channel day.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

from . import audio, video, visuals, writing
from .config import Config
from .history import History
from .llm import get_llm
from .models import Check, QAReport
from .publish import metadata, youtube
from .research import build_pack, fetch_news, select_topic

log = logging.getLogger("wealthdocs")


class NotPublished(RuntimeError):
    """The run stopped without publishing. The message says why."""


def today(cfg: Config) -> dt.date:
    return dt.datetime.now(ZoneInfo(cfg.get("channel.timezone", "Asia/Kolkata"))).date()


def _save(workdir: Path, name: str, obj) -> None:
    data = obj.to_dict() if hasattr(obj, "to_dict") else obj
    (workdir / name).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _review(cfg: Config, llm, script, pack) -> QAReport:
    """Review the script. Word count is only an estimate of length; the measured audio is the real gate."""
    report = writing.review(cfg, llm, script, pack)
    for check in report.checks:
        if check.name == "word_count_for_8_to_10_minutes":
            check.blocking = False
    return report


def run(cfg: Config, date: Optional[dt.date] = None, publish: bool = True,
        kind: Optional[str] = None, language: Optional[str] = None,
        workdir: Optional[Path] = None) -> dict:
    date = date or today(cfg)
    history = History.load(cfg)
    if publish and history.already_published(date):
        raise NotPublished(f"A video was already published on {date}; one per day.")

    kind = kind or history.plan_kind(date)
    language = language or history.plan_language(date)
    workdir = Path(workdir or cfg.root / "work" / date.isoformat())
    workdir.mkdir(parents=True, exist_ok=True)
    llm = get_llm(cfg)
    report = QAReport()

    # 1-5. News, subject, research.
    news = fetch_news(cfg)
    topic = select_topic(cfg, llm, history, date, kind, language, news)
    log.info("Topic: %s (%s, %s)", topic.title, topic.kind, topic.language)
    pack = build_pack(cfg, llm, topic)
    _save(workdir, "research.json", pack)
    min_sources = cfg.get("research.min_sources", 3)
    if len(pack.sources) < min_sources:
        raise NotPublished(f"Only {len(pack.sources)} sources for '{topic.subject}'; need {min_sources}.")

    # 6-7. Story and script, then an independent review. One revision is allowed.
    script = writing.write_script(cfg, llm, pack)
    review = _review(cfg, llm, script, pack)
    if not review.passed:
        log.warning("Script review failed, revising: %s", [c.name for c in review.failures()])
        script = writing.revise(cfg, llm, script, pack, review)
        review = _review(cfg, llm, script, pack)
    _save(workdir, "script.json", script)
    if not review.passed:
        _save(workdir, "qa.json", review)
        raise NotPublished("Script failed review: " + "; ".join(f"{c.name}: {c.detail}" for c in review.failures()))

    # Voice. The real audio length decides whether the script must grow or shrink.
    lo, hi = cfg.get("duration.min", 480), cfg.get("duration.max", 600)
    pad = cfg.get("duration.intro_seconds", 3.0) + cfg.get("duration.outro_seconds", 4.0)
    margin = 8.0
    clips = audio.synthesize(cfg, script, workdir / "audio")
    for _ in range(cfg.get("duration.max_fit_rounds", 3)):
        total = sum(c.duration for c in clips) + pad
        if lo + margin <= total <= hi - margin:
            break
        log.info("Video would be %.0fs; rewriting to fit %s-%ss", total, lo, hi)
        script = writing.fit_duration(cfg, llm, script, pack, total)
        clips = audio.synthesize(cfg, script, workdir / "audio")
    total = sum(c.duration for c in clips) + pad
    if not (lo + 2 <= total <= hi - 2):
        raise NotPublished(f"Could not fit the script to 8-10 minutes (got {total:.0f}s).")
    # The fitted script is what gets published, so it is the one that must pass review.
    review = _review(cfg, llm, script, pack)
    _save(workdir, "script.json", script)
    report.extend(review.checks)
    if not review.passed:
        _save(workdir, "qa.json", report)
        raise NotPublished("Final script failed review: " + "; ".join(c.name for c in review.failures()))

    # 8-9. Visuals and the finished video.
    assets = visuals.gather(cfg, script, workdir / "visuals")
    missing = sorted({s.index for s in script.segments} - {a.segment for a in assets})
    report.checks.append(Check("visuals_cover_every_segment", not missing, f"missing: {missing}" if missing else ""))
    result = video.render(cfg, script, clips, assets, workdir / "video")
    result.thumbnail_path = str(visuals.thumbnail(cfg, script, assets, workdir / "thumbnail.jpg"))

    # 10. Final checks on the real file.
    report.extend(video.verify(cfg, result, script, clips, assets))
    report.checks.append(Check("duration_8_to_10_minutes", lo <= result.duration <= hi, f"{result.duration:.1f}s"))
    meta = metadata.build(cfg, script, pack, assets, result)
    _save(workdir, "metadata.json", meta)
    _save(workdir, "qa.json", report)
    if not report.passed:
        raise NotPublished("Final checks failed: " + "; ".join(f"{c.name}: {c.detail}" for c in report.failures()))

    outcome = {"date": date.isoformat(), "kind": topic.kind, "language": script.language,
               "slug": topic.slug, "subject": topic.subject, "title": script.title,
               "duration": round(result.duration, 1), "video": result.path, "published": False}
    if not publish:
        log.info("Dry run complete: %s", result.path)
        return outcome

    # 12-13. Publish once, then record it. Re-check history in case another run finished meanwhile.
    history = History.load(cfg)
    if history.already_published(date):
        raise NotPublished(f"A video was already published on {date}; one per day.")
    uploaded = youtube.upload(cfg, meta, result)
    outcome.update(published=True, video_id=uploaded["video_id"], url=uploaded["url"])
    history.record(date, outcome)
    history.save()
    return outcome
