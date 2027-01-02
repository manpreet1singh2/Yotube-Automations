"""The daily run: research -> script -> voice -> visuals -> video -> checks -> publish -> history.

Nothing is published unless every blocking check passes. At most one video per channel day.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
from pathlib import Path
from typing import List, Optional
from zoneinfo import ZoneInfo

from . import audio, video, visuals, writing
from .config import Config
from .history import History
from .llm import LLMError, get_llm
from .models import Check, QAReport
from .publish import metadata, youtube
from .research import NoTopic, SourcesDown, build_pack, fetch_news, select_topic

log = logging.getLogger("wealthdocs")


class NotPublished(RuntimeError):
    """The run stopped without publishing. The message says why."""

    def __init__(self, message: str = "", attempts: Optional[List[dict]] = None, workdir: Optional[Path] = None):
        super().__init__(message)
        self.attempts = list(attempts or [])
        self.workdir = workdir


class AlreadyPublished(NotPublished):
    """Today already has its video. A normal outcome for a repeated trigger, not a failure."""


class Stopped(NotPublished):
    """The whole API is out of quota or overloaded. Not a subject problem: a later scheduled run may succeed."""


class TopicRejected(Exception):
    """This subject cannot become a good video (too few sources, failed review, ...). Try the next one."""


_API_WIDE = ("out of quota", "gemini request failed", "cannot use any model", "request rejected",
             "is not set", "no gemini models configured")


def api_wide_failure(exc: BaseException) -> bool:
    """True when an LLMError means the whole Gemini API is unusable right now (quota, outage, bad key)."""
    seen = 0
    while exc is not None and seen < 5:
        if isinstance(exc, LLMError):
            flag = getattr(exc, "api_wide", None)  # preferred: set by the LLM client when it knows
            if flag is True:
                return True
            if flag is None and any(m in str(exc).lower() for m in _API_WIDE):
                return True
        exc = exc.__cause__ or exc.__context__
        seen += 1
    return False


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


# ---- history helpers ------------------------------------------------------------------------------
def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def _prior_attempts(history: History, date: dt.date) -> List[dict]:
    """Subjects already rejected by earlier runs of the same channel day (never other days)."""
    entry = history.entries.get(date.isoformat())
    if entry and entry.get("published") is not True:
        return list(entry.get("attempts") or [])
    return []


def record_failure(cfg: Config, date: dt.date, reason: str, attempts: List[dict],
                   kind: Optional[str] = None, language: Optional[str] = None) -> None:
    """Write a `published: false` entry for the day. Never overwrites a published day; never raises.

    The entry has no `slug`/`subject`, so a failed subject is not treated as used for repeat-avoidance.
    """
    try:
        history = History.load(cfg)
        if history.already_published(date):
            return
        previous = _prior_attempts(history, date)
        seen = {(a.get("slug"), a.get("reason")) for a in previous}
        merged = previous + [a for a in attempts if (a.get("slug"), a.get("reason")) not in seen]
        history.record(date, {"date": date.isoformat(), "published": False, "failed": True,
                              "reason": reason[:500], "attempts": merged, "kind": kind or "",
                              "language": language or "", "updated": _now_iso()})
        history.save()
    except Exception as exc:  # noqa: BLE001
        log.error("Could not record the failure in history: %s", exc)


def _reconcile(cfg: Config, history: History, date: dt.date) -> Optional[dict]:
    """If YouTube already has today's video but history does not, record it. Silent without credentials."""
    if cfg.mock or not youtube.has_credentials(cfg):
        return None
    try:
        found = youtube.find_todays_upload(cfg)
    except Exception as exc:  # noqa: BLE001
        log.warning("Could not check YouTube for today's video (%s); continuing.", type(exc).__name__)
        return None
    return _record_found(history, date, found) if found else None


def _record_found(history: History, date: dt.date, found: dict) -> dict:
    outcome = {"date": date.isoformat(), "kind": history.plan_kind(date), "language": history.plan_language(date),
               "slug": "", "subject": "", "title": found.get("title", ""), "published": True,
               "video_id": found["video_id"], "url": found.get("url") or "https://www.youtube.com/watch?v=" + found["video_id"],
               "reconciled": True}
    log.warning("YouTube already has today's video (%s) but history did not; recording it.", found["video_id"])
    history.record(date, outcome)
    history.save()
    return outcome


# ---- the part that may be retried with another subject ------------------------------------------
def _prepare(cfg: Config, llm, topic, workdir: Path):
    """Research pack -> reviewed script -> voice that fits 8-10 minutes -> final review.

    Raises TopicRejected for anything that is this subject's problem; Stopped when the API is unusable.
    """
    try:
        pack = build_pack(cfg, llm, topic)
        _save(workdir, "research.json", pack)
        min_sources = cfg.get("research.min_sources", 3)
        if len(pack.sources) < min_sources:
            raise TopicRejected(f"Only {len(pack.sources)} sources for '{topic.subject}'; need {min_sources}.")

        # Story and script, then an independent review. One revision is allowed.
        script = writing.write_script(cfg, llm, pack)
        review = _review(cfg, llm, script, pack)
        if not review.passed:
            log.warning("Script review failed, revising: %s", [c.name for c in review.failures()])
            script = writing.revise(cfg, llm, script, pack, review)
            review = _review(cfg, llm, script, pack)
        _save(workdir, "script.json", script)
        if not review.passed:
            _save(workdir, "qa.json", review)
            raise TopicRejected("Script failed review: " + "; ".join(f"{c.name}: {c.detail}" for c in review.failures()))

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
            raise TopicRejected(f"Could not fit the script to 8-10 minutes (got {total:.0f}s).")
        # The fitted script is what gets published, so it is the one that must pass review.
        review = _review(cfg, llm, script, pack)
        _save(workdir, "script.json", script)
        report = QAReport().extend(review.checks)
        if not review.passed:
            _save(workdir, "qa.json", report)
            raise TopicRejected("Final script failed review: " + "; ".join(c.name for c in review.failures()))
        return pack, script, clips, report
    except (TopicRejected, Stopped):
        raise
    except LLMError as exc:
        if api_wide_failure(exc):
            raise Stopped(f"Gemini is unavailable (quota or outage): {exc}") from exc
        raise TopicRejected(f"The AI gave nothing usable for '{topic.subject}': {exc}") from exc
    except SourcesDown as exc:  # Wikipedia or the network is down for every subject
        raise Stopped(f"Research sources are unreachable: {exc}") from exc
    except Exception as exc:  # noqa: BLE001  (network, parsing, voice...) a different subject may still work
        raise TopicRejected(f"{type(exc).__name__} while preparing '{topic.subject}': {exc}") from exc


def _choose_and_prepare(cfg: Config, llm, history: History, date: dt.date, kind: str, language: str,
                        news, workdir: Path, attempts: List[dict]):
    """Try subjects in order of preference. Appends every rejected subject to `attempts`."""
    limit = max(1, int(cfg.get("research.max_topic_attempts", 3)))
    excluded: List[str] = []
    for a in attempts:  # rejected earlier the same channel day
        excluded += [x for x in (a.get("slug"), a.get("subject")) if x]
    this_run = 0
    while this_run < limit:
        try:
            if excluded:
                topic = select_topic(cfg, llm, history, date, kind, language, news, exclude=excluded)
            else:
                topic = select_topic(cfg, llm, history, date, kind, language, news)
        except LLMError as exc:
            if api_wide_failure(exc):
                raise Stopped(f"Gemini is unavailable (quota or outage): {exc}", attempts, workdir) from exc
            attempts.append({"slug": "", "subject": "", "reason": f"Subject selection failed: {exc}", "at": _now_iso()})
            break
        except SourcesDown as exc:
            raise Stopped(f"Research sources are unreachable: {exc}", attempts, workdir) from exc
        except NoTopic as exc:
            if kind == "opportunity":  # the news supports no theme today; a documentary still can be made
                log.warning("No supported opportunity theme today (%s); making a documentary instead", exc)
                attempts.append({"slug": "", "subject": "", "reason": f"No opportunity theme: {exc}", "at": _now_iso()})
                kind = "documentary"
                continue
            attempts.append({"slug": "", "subject": "", "reason": f"Subject selection failed: {exc}", "at": _now_iso()})
            break
        except Exception as exc:  # noqa: BLE001  nothing left to choose from
            attempts.append({"slug": "", "subject": "", "reason": f"Subject selection failed: {exc}", "at": _now_iso()})
            break
        this_run += 1
        for stale in ("research.json", "script.json", "qa.json", "metadata.json"):  # never mix subjects
            try:
                (workdir / stale).unlink()
            except OSError:
                pass
        log.info("Topic (attempt %d/%d): %s (%s, %s)", this_run, limit, topic.title, topic.kind, topic.language)
        try:
            pack, script, clips, report = _prepare(cfg, llm, topic, workdir)
            return topic, pack, script, clips, report
        except Stopped as stop:
            attempts.append({"slug": topic.slug, "subject": topic.subject, "reason": str(stop), "at": _now_iso()})
            _save(workdir, "rejected_topics.json", attempts)
            stop.attempts, stop.workdir = list(attempts), workdir
            raise
        except TopicRejected as rej:
            log.warning("Subject '%s' rejected: %s", topic.subject, rej)
            attempts.append({"slug": topic.slug, "subject": topic.subject, "reason": str(rej), "at": _now_iso()})
            excluded += [topic.slug, topic.subject]
            _save(workdir, "rejected_topics.json", attempts)
    _save(workdir, "rejected_topics.json", attempts)
    raise NotPublished("No subject could be turned into a video: "
                       + "; ".join(f"{a.get('subject') or 'selection'}: {a.get('reason')}" for a in attempts[-limit:]),
                       attempts, workdir)


def run(cfg: Config, date: Optional[dt.date] = None, publish: bool = True,
        kind: Optional[str] = None, language: Optional[str] = None,
        workdir: Optional[Path] = None) -> dict:
    auto_date = date is None
    date = date or today(cfg)  # fixed once at the start: a late run never turns into "tomorrow's" retry
    history = History.load(cfg)
    if publish and history.already_published(date):
        raise AlreadyPublished(f"A video was already published on {date}; one per day.")
    if publish:
        done = _reconcile(cfg, history, date)
        if done:
            return done

    kind = kind or history.plan_kind(date)
    language = language or history.plan_language(date)
    workdir = Path(workdir or cfg.root / "work" / date.isoformat())
    workdir.mkdir(parents=True, exist_ok=True)
    attempts: List[dict] = _prior_attempts(history, date) if publish else []
    try:
        return _run(cfg, history, date, auto_date, kind, language, workdir, publish, attempts)
    except NotPublished as stop:
        stop.workdir = stop.workdir or workdir
        stop.attempts = stop.attempts or attempts
        if publish and not isinstance(stop, AlreadyPublished):
            record_failure(cfg, date, str(stop), stop.attempts, kind, language)
        raise
    except Exception as exc:  # noqa: BLE001
        if publish:
            record_failure(cfg, date, f"{type(exc).__name__}: {exc}", attempts, kind, language)
        raise


def _run(cfg: Config, history: History, date: dt.date, auto_date: bool, kind: str, language: str,
         workdir: Path, publish: bool, attempts: List[dict]) -> dict:
    try:
        llm = get_llm(cfg)
    except LLMError as exc:
        raise Stopped(f"Gemini is not usable: {exc}", attempts, workdir) from exc

    news = fetch_news(cfg)
    topic, pack, script, clips, report = _choose_and_prepare(
        cfg, llm, history, date, kind, language, news, workdir, attempts)

    try:
        return _finish(cfg, date, auto_date, topic, pack, script, clips, report, workdir, publish, attempts)
    except NotPublished:
        raise
    except youtube.AlreadyUploaded:
        raise
    except Exception as exc:  # noqa: BLE001
        # Remember the subject so the next slot of the same day picks a different one instead of crashing the same way.
        if publish:
            attempts.append({"slug": topic.slug, "subject": topic.subject, "at": _now_iso(),
                             "reason": f"{type(exc).__name__} after the script was accepted: {str(exc)[:300]}"})
        raise


def _finish(cfg, date, auto_date, topic, pack, script, clips, report, workdir, publish, attempts) -> dict:
    lo, hi = cfg.get("duration.min", 480), cfg.get("duration.max", 600)
    # 8-9. Visuals and the finished video.
    assets = visuals.gather(cfg, script, workdir / "visuals")
    missing = sorted({s.index for s in script.segments} - {a.segment for a in assets})
    report.checks.append(Check("visuals_cover_every_segment", not missing, f"missing: {missing}" if missing else ""))
    report.extend(visuals.relevance_checks(script, assets))  # blocks publishing only on a wrong-person risk
    result = video.render(cfg, script, clips, assets, workdir / "video")
    result.thumbnail_path = str(visuals.thumbnail(cfg, script, assets, workdir / "thumbnail.jpg"))

    # 10. Final checks on the real file.
    report.extend(video.verify(cfg, result, script, clips, assets))
    report.checks.append(Check("duration_8_to_10_minutes", lo <= result.duration <= hi, f"{result.duration:.1f}s"))
    meta = metadata.build(cfg, script, pack, assets, result)
    _save(workdir, "metadata.json", meta)
    _save(workdir, "qa.json", report)
    if not report.passed:
        why = "Final checks failed: " + "; ".join(f"{c.name}: {c.detail}" for c in report.failures())
        if publish:
            attempts.append({"slug": topic.slug, "subject": topic.subject, "reason": why[:400], "at": _now_iso()})
        raise NotPublished(why, attempts, workdir)

    outcome = {"date": date.isoformat(), "kind": topic.kind, "language": script.language,
               "slug": topic.slug, "subject": topic.subject, "title": script.title,
               "duration": round(result.duration, 1), "video": result.path, "published": False,
               "workdir": str(workdir)}
    if not publish:
        log.info("Dry run complete: %s", result.path)
        return outcome

    # 12-13. Publish once, then record it. Re-check history in case another run finished meanwhile.
    history = History.load(cfg)
    if history.already_published(date):
        raise AlreadyPublished(f"A video was already published on {date}; one per day.")
    now_day = today(cfg) if auto_date else date
    if now_day != date:
        raise NotPublished(f"The channel day changed from {date} to {now_day} while rendering; "
                           "not publishing a late video.", attempts, workdir)
    try:
        uploaded = youtube.upload(cfg, meta, result)
    except youtube.AlreadyUploaded as dup:
        found = {"video_id": dup.video_id, "title": dup.title}
        done = _record_found(history, date, found)
        done["workdir"] = str(workdir)
        return done
    outcome.update(published=True, video_id=uploaded["video_id"], url=uploaded["url"])
    try:
        history.record(date, {k: v for k, v in outcome.items() if k != "workdir"})
        history.save()
    except Exception as exc:  # noqa: BLE001
        # The video is live. Do not turn that into a failed run; the next slot's YouTube lookup repairs history.
        log.error("Video %s is live but history could not be saved (%s).", uploaded["video_id"], exc)
    return outcome
