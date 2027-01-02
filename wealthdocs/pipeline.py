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

from . import audio, reserve, video, visuals, writing
from .config import Config
from .history import History
from .llm import LLMError, get_llm
from .models import Check, QAReport
from .publish import metadata, proof, youtube
from .redact import mask_values, scrub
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


class FinalChecksFailed(NotPublished):
    """The finished video failed a blocking check. For a reserve script that is the script's own fault."""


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
    text = mask_values(json.dumps(data, ensure_ascii=False, indent=2))  # work files become public artifacts
    (workdir / name).write_text(text, encoding="utf-8")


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


def _att(slug: str, subject: str, reason: str) -> dict:
    """One attempt record; the reason is scrubbed because it ends up in public files."""
    return {"slug": slug, "subject": subject, "reason": scrub(str(reason)), "at": _now_iso()}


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
        clean = [dict(a, reason=scrub(str(a.get("reason", "")))) for a in attempts]
        merged = previous + [a for a in clean if (a.get("slug"), a.get("reason")) not in seen]
        try:
            runs = int((history.entries.get(date.isoformat()) or {}).get("failed_runs") or 0)
        except (TypeError, ValueError):
            runs = 0
        history.record(date, {"date": date.isoformat(), "published": False, "failed": True, "failed_runs": runs + 1,
                              "reason": scrub(reason)[:500], "attempts": merged, "kind": kind or "",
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
    return _record_found(history, date, found, cfg) if found else None


def _record_found(history: History, date: dt.date, found: dict, cfg: Optional[Config] = None,
                  topic=None, script=None, reserve_res=None) -> dict:
    """Record a video that YouTube already has. Matches it to a stored spare (or to the topic and script in hand) by
    title, so its subject counts as used and a consumed spare is not published again later."""
    title = found.get("title", "")
    outcome = {"date": date.isoformat(), "kind": history.plan_kind(date), "language": history.plan_language(date),
               "slug": "", "subject": "", "title": title, "published": True,
               "video_id": found["video_id"], "url": found.get("url") or "https://www.youtube.com/watch?v=" + found["video_id"],
               "reconciled": True}
    spare = None
    try:
        if topic is not None and script is not None and title and title.strip() == (script.title or "").strip():
            outcome.update(slug=topic.slug, subject=topic.subject, kind=topic.kind, language=script.language)
            spare = reserve_res
            if spare is not None:
                outcome["from_reserve"] = True
        elif cfg is not None:
            spare = reserve.find_by_title(cfg, title)
            if spare is not None:
                outcome.update(slug=spare.slug, subject=spare.subject, kind=spare.script.topic.kind,
                               language=spare.language, from_reserve=True)
        if spare is not None:
            reserve.consume(spare, "already on YouTube")
    except Exception as exc:  # noqa: BLE001
        log.warning("Could not match the video on YouTube to a spare script (%s)", type(exc).__name__)
    log.warning("YouTube already has today's video (%s) but history did not; recording it.", found["video_id"])
    history.record(date, outcome)
    try:
        history.save()
    except Exception as exc:  # noqa: BLE001  the video is live; a later run repairs history
        log.error("Video %s is live but history could not be saved (%s).", found["video_id"], type(exc).__name__)
    return outcome


# ---- the part that may be retried with another subject ------------------------------------------
def measured_seconds(cfg: Config, clips) -> float:
    """Length of the finished video as the audio decides it: the voice clips plus the intro and outro."""
    pad = cfg.get("duration.intro_seconds", 3.0) + cfg.get("duration.outro_seconds", 4.0)
    return float(sum(c.duration for c in clips) + pad)


def _fingerprint(script) -> tuple:
    """What a repair can change: the narration and the text of the title and description."""
    return (script.title, script.description, tuple(s.narration for s in script.segments))


def _settle(cfg: Config, llm, script, pack, reviewer, before_repair=None):
    """Review the script and, while the review fails, repair it in code and review it again. Returns (script, review).

    At most `writing.max_revisions` repairs. The first one cuts single sentences; a later one removes every segment the
    reviewer still objects to, so each round leaves less that can be rejected. Every round ends with a full review, so
    nothing passes unjudged; verdicts on unchanged text are remembered, so a round costs a few requests, far less than
    starting a new subject. A repair that changes nothing ends the loop.
    """
    review = reviewer(script)
    rounds = max(1, int(cfg.get("writing.max_revisions", 3)))
    for n in range(rounds):
        if review.passed:
            break
        log.warning("Script review failed, repairing (%d of %d): %s", n + 1, rounds, [c.name for c in review.failures()])
        if before_repair is not None:
            before_repair()
        before = _fingerprint(script)
        script = writing.revise(cfg, llm, script, pack, review, **({"strict": True} if n else {}))
        if n and _fingerprint(script) == before:
            break  # nothing is left that code can repair: the failed review stands
        review = reviewer(script)
    return script, review


def _voice_fit(cfg: Config, llm, script, pack, workdir: Path, margin: float = 8.0, prereviewed: bool = False):
    """Voice that fits 8-10 minutes, then the final review of the script that will be published.

    The real audio length decides whether the script must grow or shrink. Raises TopicRejected when it cannot fit
    or the fitted script fails review. Returns (script, clips, review).

    `margin`: seconds kept inside the window while fitting (spares use a wider one; the last check then asks half of it).
    `prereviewed`: the script is a stored spare that already passed the full review. If the fit loop did not rewrite it,
    only the deterministic checks run again (no AI call at all); a rewritten script gets the full review.

    A new script whose final review fails is repaired once in code (whole segments go), then fitted and reviewed again:
    fitting changes the story, and losing a finished subject over one late objection would waste the day's free quota.
    """
    lo, hi = cfg.get("duration.min", 480), cfg.get("duration.max", 600)
    tolerance = 2.0 if margin <= 8.0 else margin / 2.0
    rewritten = repaired = False
    while True:
        clips = audio.synthesize(cfg, script, workdir / "audio")
        for _ in range(cfg.get("duration.max_fit_rounds", 3)):
            total = measured_seconds(cfg, clips)
            if lo + margin <= total <= hi - margin:
                break
            log.info("Video would be %.0fs; rewriting to fit %s-%ss", total, lo, hi)
            script = writing.fit_duration(cfg, llm, script, pack, total)
            rewritten = True
            clips = audio.synthesize(cfg, script, workdir / "audio")
        total = measured_seconds(cfg, clips)
        if not (lo + tolerance <= total <= hi - tolerance):
            raise TopicRejected(f"Could not fit the script to 8-10 minutes (got {total:.0f}s).")
        # The fitted script is what gets published, so it is the one that must pass review.
        if prereviewed and not rewritten:
            review = QAReport(checks=writing.checks.all_deterministic(
                cfg, script, pack, evergreen=writing.checks.is_evergreen(script)))
            for check in review.checks:
                if check.name == "word_count_for_8_to_10_minutes":
                    check.blocking = False
        else:
            review = _review(cfg, llm, script, pack)
        if review.passed or repaired or prereviewed:
            break
        log.warning("Final review failed, repairing once: %s", [c.name for c in review.failures()])
        before = _fingerprint(script)
        script = writing.revise(cfg, llm, script, pack, review, strict=True)
        repaired = True
        if _fingerprint(script) == before:
            break  # nothing code can repair: the failed review stands
        rewritten = True
    _save(workdir, "script.json", script)
    if not review.passed:
        _save(workdir, "qa.json", QAReport().extend(review.checks))
        raise TopicRejected("Final script failed review: " + "; ".join(c.name for c in review.failures()))
    return script, clips, review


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

        # Story and script, then an independent review; a failed review is repaired in code and reviewed again (see _settle).
        script = writing.write_script(cfg, llm, pack)
        script, review = _settle(cfg, llm, script, pack, lambda s: _review(cfg, llm, s, pack))
        _save(workdir, "script.json", script)
        if not review.passed:
            _save(workdir, "qa.json", review)
            raise TopicRejected("Script failed review: " + "; ".join(f"{c.name}: {c.detail}" for c in review.failures()))

        script, clips, review = _voice_fit(cfg, llm, script, pack, workdir)
        report = QAReport().extend(review.checks)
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
    excluded += reserve.reserved_keys(cfg)  # subjects held in reserve are never picked for a normal video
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
            attempts.append(_att("", "", f"Subject selection failed: {exc}"))
            break
        except SourcesDown as exc:
            raise Stopped(f"Research sources are unreachable: {exc}", attempts, workdir) from exc
        except NoTopic as exc:
            if kind == "opportunity":  # the news supports no theme today; a documentary still can be made
                log.warning("No supported opportunity theme today (%s); making a documentary instead", exc)
                attempts.append(_att("", "", f"No opportunity theme: {exc}"))
                kind = "documentary"
                continue
            attempts.append(_att("", "", f"Subject selection failed: {exc}"))
            break
        except Exception as exc:  # noqa: BLE001  nothing left to choose from
            attempts.append(_att("", "", f"Subject selection failed: {exc}"))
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
            attempts.append(_att(topic.slug, topic.subject, str(stop)))
            _save(workdir, "rejected_topics.json", attempts)
            stop.attempts, stop.workdir = list(attempts), workdir
            raise
        except TopicRejected as rej:
            log.warning("Subject '%s' rejected: %s", topic.subject, rej)
            attempts.append(_att(topic.slug, topic.subject, str(rej)))
            excluded += [topic.slug, topic.subject]
            _save(workdir, "rejected_topics.json", attempts)
    _save(workdir, "rejected_topics.json", attempts)
    raise NotPublished("No subject could be turned into a video: "
                       + "; ".join(f"{a.get('subject') or 'selection'}: {a.get('reason')}" for a in attempts[-limit:]),
                       attempts, workdir)


def run(cfg: Config, date: Optional[dt.date] = None, publish: bool = True,
        kind: Optional[str] = None, language: Optional[str] = None,
        workdir: Optional[Path] = None, use_reserve: bool = False) -> dict:
    """`use_reserve`: allowed only in the last slot of the channel day (the workflow decides); see wealthdocs.reserve."""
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
        return _run(cfg, history, date, auto_date, kind, language, workdir, publish, attempts,
                    use_reserve=use_reserve and publish)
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


class _NoLLM:
    """Stands in for the LLM when it could not be created. A stored spare then still works: its fit loop needs no AI
    unless the script must be rewritten, and the pre-reviewed deterministic re-check makes no AI call. A spare that
    needs a rewrite fails with an api-wide LLMError and is kept for another day."""
    requests_made = 0

    def _fail(self, *args, **kwargs):
        raise LLMError("The AI is not available right now.", api_wide=True)

    json = text = _fail


def _run(cfg: Config, history: History, date: dt.date, auto_date: bool, kind: str, language: str,
         workdir: Path, publish: bool, attempts: List[dict], use_reserve: bool = False) -> dict:
    llm = None
    try:
        try:
            llm = get_llm(cfg)
        except LLMError as exc:
            raise Stopped(f"Gemini is not usable: {exc}", attempts, workdir) from exc
        news = fetch_news(cfg)
        try:
            topic, pack, script, clips, report = _choose_and_prepare(
                cfg, llm, history, date, kind, language, news, workdir, attempts)
        finally:  # one line in the log saying how much of the free AI budget this run used
            getattr(llm, "log_summary", lambda *a: None)("LLM requests this run")
    except NotPublished as stop:
        # Only "no script could be produced" gets here (selection, research, writing, review, voice fit, or the
        # AI being unusable). Render, upload and login failures happen later, in _finish, and never use a reserve.
        if not use_reserve or isinstance(stop, AlreadyPublished):
            raise
        return _use_reserve(cfg, date, auto_date, kind, language, workdir, attempts, stop,
                            llm if llm is not None else _NoLLM())

    return _finish_guarded(cfg, date, auto_date, topic, pack, script, clips, report, workdir, publish, attempts)


def _finish_guarded(cfg, date, auto_date, topic, pack, script, clips, report, workdir, publish, attempts,
                    reserve_res=None, kind: str = "", language: str = "") -> dict:
    try:
        return _finish(cfg, date, auto_date, topic, pack, script, clips, report, workdir, publish, attempts,
                       reserve_res=reserve_res, planned=(kind, language))
    except NotPublished:
        raise
    except youtube.AlreadyUploaded:
        raise
    except Exception as exc:  # noqa: BLE001
        # Remember the subject so the next slot of the same day picks a different one instead of crashing the same way.
        if publish:
            attempts.append(_att(topic.slug, topic.subject,
                                 f"{type(exc).__name__} after the script was accepted: {str(exc)[:300]}"))
        raise


MAX_RESERVE_RENDERS = 2


def _use_reserve(cfg: Config, date: dt.date, auto_date: bool, kind: str, language: str, workdir: Path,
                 attempts: List[dict], stop: NotPublished, llm) -> dict:
    """Last slot, no new script: publish a stored spare instead, re-raising `stop` when none can be used.

    Spares are tried in order (the day's planned language first, then oldest), at most MAX_RESERVE_RENDERS renders.
    A spare that fails because of the script itself (cannot be fitted, final checks failed) is deleted; one that fails
    for any other reason (AI unavailable, render crash) is kept. Upload and login errors, "already published",
    "already uploaded" and "channel day changed" stop everything.
    """
    history = History.load(cfg)
    if history.already_published(date):
        raise AlreadyPublished(f"A video was already published on {date}; one per day.")
    spares = reserve.candidates(cfg, history, date, language)
    if not spares:
        log.warning("No new script could be made and there is no usable reserve script.")
        raise stop
    renders = 0
    notes: List[str] = []
    for res in spares:
        if renders >= MAX_RESERVE_RENDERS:
            break
        log.warning("No new script could be made (%s); trying reserve script '%s' (%s).", str(stop)[:200], res.subject, res.language)
        for stale in ("research.json", "script.json", "qa.json", "metadata.json"):
            try:
                (workdir / stale).unlink()
            except OSError:
                pass
        topic = res.script.topic
        try:
            _save(workdir, "research.json", res.pack)
            script, clips, review = _voice_fit(cfg, llm, res.script, res.pack, workdir, prereviewed=True)
        except TopicRejected as rej:  # the script itself cannot become a good video
            attempts.append(_att(res.slug, res.subject, f"Reserve script rejected: {rej}"))
            notes.append(f"'{res.subject}': {rej}")
            reserve.discard(res, "rejected: " + str(rej)[:200])
            continue
        except Exception as exc:  # noqa: BLE001  AI unavailable, voice engine down...: the file stays for another day
            attempts.append(_att(res.slug, res.subject,
                                 f"Reserve script could not be voiced: {type(exc).__name__}: {str(exc)[:300]}"))
            notes.append(f"'{res.subject}': {type(exc).__name__}: {str(exc)[:120]}")
            continue
        report = QAReport().extend(review.checks)
        renders += 1
        try:
            return _finish_guarded(cfg, date, auto_date, topic, res.pack, script, clips, report, workdir, True, attempts,
                                   reserve_res=res, kind=kind, language=language)
        except FinalChecksFailed as bad:  # the finished video failed a blocking check: the script's own fault
            notes.append(f"'{res.subject}': {str(bad)[:160]}")
            reserve.discard(res, "final checks failed")
            continue
        except NotPublished:  # already published, channel day changed, ...
            raise
        except Exception as exc:  # noqa: BLE001
            if isinstance(exc, youtube.UploadError) or getattr(exc, "after_upload_started", False):
                raise
            if History.load(cfg).already_published(date):
                raise AlreadyPublished(f"A video was already published on {date}; one per day.") from exc
            notes.append(f"'{res.subject}': {type(exc).__name__}: {str(exc)[:120]}")  # render crash: file stays
            continue
    raise NotPublished(f"{stop} | No reserve script could be used: " + "; ".join(notes), attempts, workdir)


def _finish(cfg, date, auto_date, topic, pack, script, clips, report, workdir, publish, attempts,
            reserve_res=None, planned=("", "")) -> dict:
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
            attempts.append(_att(topic.slug, topic.subject, why[:400]))
        raise FinalChecksFailed(why, attempts, workdir)

    outcome = {"date": date.isoformat(), "kind": topic.kind, "language": script.language,
               "slug": topic.slug, "subject": topic.subject, "title": script.title,
               "duration": round(result.duration, 1), "video": result.path, "published": False,
               "workdir": str(workdir)}
    if reserve_res is not None:
        outcome["from_reserve"] = True
        for name, planned_value, actual in (("planned_kind", planned[0], topic.kind),
                                            ("planned_language", planned[1], script.language)):
            if planned_value and planned_value != actual:
                outcome[name] = planned_value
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
        done = _record_found(history, date, found, cfg, topic=topic, script=script, reserve_res=reserve_res)
        done["workdir"] = str(workdir)
        return done
    except Exception as exc:  # noqa: BLE001
        try:
            exc.after_upload_started = True  # type: ignore[attr-defined]  (tells _use_reserve never to try another spare)
        except Exception:  # noqa: BLE001
            pass
        raise
    try:
        proof_note = proof.summarize(uploaded.get("facts"), str(meta.get("privacy") or "public"))
    except Exception as exc:  # noqa: BLE001  the video is live; never fail the run over its proof
        proof_note = {"checked": False, "note": "proof could not be built (%s)" % type(exc).__name__}
    outcome.update(published=True, video_id=uploaded["video_id"], url=uploaded["url"], proof=proof_note)
    if reserve_res is not None:
        reserve.consume(reserve_res, "published")  # used: never again
    try:
        history.record(date, {k: v for k, v in outcome.items() if k != "workdir"})
        history.save()
    except Exception as exc:  # noqa: BLE001
        # The video is live. Do not turn that into a failed run; the next slot's YouTube lookup repairs history.
        log.error("Video %s is live but history could not be saved (%s).", uploaded["video_id"], exc)
    return outcome
