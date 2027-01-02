"""Reserve scripts: the safety net for a day when no new script can be made (LLM outage, quota gone, every subject
rejected at review).

A reserve is one evergreen documentary script, fully reviewed, stored with its research pack as JSON in
`data/reserve/<created>-<slug>.json` and committed to main together with history.json. It contains no "latest
developments", only absolute dates, so it stays valid for weeks.

State machine (one file):

    (nothing) --write--> WRITTEN --use--> USED (file deleted right after the upload succeeded)
                            |
                            +--expires / subject published meanwhile / checks fail--> DISCARDED (file deleted)

WRITE (`python -m wealthdocs reserve`, a separate best-effort workflow step after the normal run):
    only when today's video is already published in history.json, fewer than `reserve.max` valid reserves exist,
    none was written today (`reserve.per_day`), and the job has time left. One subject attempt, one review and one
    revision, a request ceiling (`reserve.max_requests`) and a time ceiling (`reserve.max_minutes`). Every failure is
    logged and ends with exit code 0: it never fails the run, opens an issue or touches today's history entry.

Every stored spare has also been through the voice fit (with a wider margin than a normal video) and its final review;
the measured seconds are stored in the file. Its sources keep the independent reporting of the original pack (news
relabelled "DATED REPORT"), and the same independence rule as build_pack is enforced at write time.

USE (pipeline._use_reserve):
    only when the workflow says this is the last slot of the channel day (or the owner asked for it by hand), only
    for a publishing run, and only when the live attempt ended because no script could be produced (everything that
    happens before voice and render: selection, research, writing, review, voice fit; or the LLM was unusable).
    Render, upload and YouTube login failures never use a reserve. Spares are tried in order (the day's planned
    language first, then oldest), at most two renders. Voice, visuals, render, checks and upload run exactly as for a
    normal video (the stored, already reviewed script is only re-checked deterministically unless the voice fit had to
    rewrite it); history gets `from_reserve: true` and the file is deleted after the upload. A spare whose own script
    fails (cannot be fitted, final checks fail) is deleted; one that fails for another reason (AI down, render crash)
    stays for another day.
    A second video is impossible: the reserve path starts only after a failure that happened before any upload in
    the same process, and it then goes through the same two guards as every video (history.json says "published" ->
    stop; YouTube's own list of today's uploads contains a video -> stop). Any upload error ends the run.

Reserved subjects are excluded from normal subject selection (pipeline._choose_and_prepare).
"""
from __future__ import annotations

import copy
import datetime as dt
import inspect
import json
import logging
import os
import re
import shutil
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from . import writing
from .config import Config
from .history import History
from .llm import get_llm
from .models import QAReport, ResearchPack, Script
from .research import fetch_news, select_topic, build_pack
from .research.pack import independence_problem

log = logging.getLogger("wealthdocs.reserve")

RESERVE_VERSION = 1
SPARE_MARGIN = 20.0  # seconds inside the 8-10 minute window that a stored spare must keep at write time
NON_BLOCKING = ("word_count_for_8_to_10_minutes",)  # length is decided by the measured audio, as in the pipeline


@dataclass
class Reserve:
    path: Path
    created: str
    slug: str
    subject: str
    language: str
    pack: ResearchPack
    script: Script


# ---- files --------------------------------------------------------------------------------------------
def reserve_dir(cfg: Config) -> Path:
    return Path(cfg.data_dir) / "reserve"


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


def _today(cfg: Config) -> dt.date:
    return dt.datetime.now(ZoneInfo(cfg.get("channel.timezone", "Asia/Kolkata"))).date()


def _load(path: Path) -> Optional[Reserve]:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        pack = ResearchPack.from_dict(raw["pack"])
        script = Script.from_dict(raw["script"])
        created = str(raw["created"])
        dt.datetime.fromisoformat(created)
        return Reserve(Path(path), created, str(raw.get("slug") or script.topic.slug),
                       str(raw.get("subject") or script.topic.subject), script.language, pack, script)
    except Exception as exc:  # noqa: BLE001
        log.warning("Unreadable reserve file %s (%s)", Path(path).name, type(exc).__name__)
        return None


def all_reserves(cfg: Config) -> List[Reserve]:
    """Readable reserve files, oldest first. Unreadable files are ignored (and reported by `clean`)."""
    folder = reserve_dir(cfg)
    found = [r for r in (_load(p) for p in sorted(folder.glob("*.json"))) if r] if folder.exists() else []
    return sorted(found, key=lambda r: (r.created, r.path.name))


def reserved_keys(cfg: Config) -> List[str]:
    """Slugs and subjects held in reserve: normal selection must not pick them."""
    out: List[str] = []
    try:
        for r in all_reserves(cfg):
            out += [x for x in (r.slug, r.subject) if x and x not in out]
    except Exception as exc:  # noqa: BLE001
        log.warning("Could not read the reserve (%s)", type(exc).__name__)
    return out


def discard(res_or_path, why: str = "") -> None:
    path = res_or_path.path if isinstance(res_or_path, Reserve) else Path(res_or_path)
    try:
        path.unlink()
        log.info("Reserve %s removed%s", path.name, (": " + why) if why else "")
    except OSError:
        pass


consume = discard


def _age_days(res: Reserve, now: dt.datetime) -> float:
    created = dt.datetime.fromisoformat(res.created)
    if created.tzinfo is None:
        created = created.replace(tzinfo=dt.timezone.utc)
    return (now - created).total_seconds() / 86400.0


def why_invalid(cfg: Config, res: Reserve, history: History, date: dt.date, now: Optional[dt.datetime] = None) -> str:
    """'' when the reserve can still be used, else the reason (plain words)."""
    now = now or _now()
    max_age = float(cfg.get("reserve.max_age_days", 21))
    if _age_days(res, now) > max_age:
        return "older than %g days" % max_age
    window = int(cfg.get("research.avoid_repeat_days", 365))
    recent = {s.casefold() for s in history.recent_subjects(window, today=date)}
    if res.slug.casefold() in recent or res.subject.casefold() in recent:
        return "subject '%s' was published meanwhile" % res.subject
    try:
        failed = [c for c in writing.checks.all_deterministic(cfg, res.script, res.pack,
                                                              evergreen=writing.checks.is_evergreen(res.script))
                  if c.blocking and not c.passed and c.name not in NON_BLOCKING]
    except Exception as exc:  # noqa: BLE001
        return "checks could not run (%s)" % type(exc).__name__
    if failed:
        return "checks fail: " + "; ".join(c.name for c in failed)
    return ""


def clean(cfg: Config, history: History, date: dt.date, now: Optional[dt.datetime] = None) -> List[Reserve]:
    """Delete every reserve that is no longer usable (and unreadable files); return the valid ones, oldest first."""
    folder = reserve_dir(cfg)
    if not folder.exists():
        return []
    readable = {r.path: r for r in all_reserves(cfg)}
    for path in sorted(folder.glob("*.json")):
        if path not in readable:
            discard(path, "unreadable")
    valid: List[Reserve] = []
    for res in readable.values():
        why = why_invalid(cfg, res, history, date, now)
        if why:
            discard(res, why)
        else:
            valid.append(res)
    return sorted(valid, key=lambda r: (r.created, r.path.name))


def candidates(cfg: Config, history: History, date: dt.date, language: str = "",
               now: Optional[dt.datetime] = None) -> List[Reserve]:
    """Valid spares in the order they are tried: the day's planned language first, then oldest first."""
    valid = clean(cfg, history, date, now)
    return sorted(valid, key=lambda r: (bool(language) and r.language != language, r.created, r.path.name))


def find_by_title(cfg: Config, title: str) -> Optional[Reserve]:
    """The stored spare whose video title is `title` (how a video found on YouTube is matched to its spare)."""
    wanted = (title or "").strip()
    if not wanted:
        return None
    for res in all_reserves(cfg):
        if (res.script.title or "").strip() == wanted:
            return res
    return None


def next_valid(cfg: Config, history: History, date: dt.date, now: Optional[dt.datetime] = None) -> Optional[Reserve]:
    valid = clean(cfg, history, date, now)
    return valid[0] if valid else None


# ---- writing ------------------------------------------------------------------------------------------
def _accepts(fn, name: str) -> bool:
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return name in params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())


def evergreen_pack(pack: ResearchPack) -> ResearchPack:
    """Copy of the pack for a script that may be published weeks later. The news sources stay (they are the only
    independent reporting), but their 'RECENT DEVELOPMENT (' label becomes 'DATED REPORT (' so the writer treats them as
    dated reports, not as today's news; the topic's own news list is emptied."""
    new = copy.deepcopy(pack)
    for s in new.sources:
        lead = s.text.lstrip()
        if lead.upper().startswith("RECENT DEVELOPMENT ("):
            s.text = "DATED REPORT (" + lead[len("RECENT DEVELOPMENT ("):]
    new.topic.news = []
    return new


def _safe_name(slug: str) -> str:
    return re.sub(r"[^a-z0-9-]+", "-", slug.lower()).strip("-")[:60] or "reserve"


def _save(cfg: Config, topic_slug: str, pack: ResearchPack, script: Script, now: dt.datetime, day: dt.date,
          evergreen_native: bool, measured_seconds: float = 0.0) -> Path:
    folder = reserve_dir(cfg)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / ("%s-%s.json" % (now.strftime("%Y%m%dT%H%M%SZ"), _safe_name(topic_slug)))
    payload = {"version": RESERVE_VERSION, "created": now.isoformat(), "created_day": day.isoformat(),
               "kind": pack.topic.kind, "language": script.language, "slug": pack.topic.slug,
               "subject": pack.topic.subject, "evergreen_native": evergreen_native,
               "measured_seconds": round(float(measured_seconds), 1),
               "pack": pack.to_dict(), "script": script.to_dict()}
    fd, tmp = tempfile.mkstemp(dir=str(folder), prefix=".reserve-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return path


def _language(cfg: Config, history: History, date: dt.date, valid: List[Reserve]) -> str:
    fixed = str(cfg.get("channel.language_mode", "alternate"))
    if fixed in ("en", "hi"):
        return fixed
    counts = {"en": 0, "hi": 0}
    for r in valid:
        counts[r.language] = counts.get(r.language, 0) + 1
    planned = history.plan_language(date + dt.timedelta(days=1))
    return min(("en", "hi"), key=lambda l: (counts[l], l != planned))


class _Ceiling(Exception):
    pass


def write_one(cfg: Config, llm, history: History, date: dt.date, news, valid: List[Reserve],
              now: Optional[dt.datetime] = None) -> Path:
    """Write and review ONE reserve script. Raises on any failure (write_if_needed turns that into a log line)."""
    now = now or _now()
    started = time.monotonic()
    requests_before = int(getattr(llm, "requests_made", 0) or 0)
    max_requests = int(cfg.get("reserve.max_requests", 80))
    max_seconds = float(cfg.get("reserve.max_minutes", 20)) * 60

    def room(step: str) -> None:
        used = int(getattr(llm, "requests_made", 0) or 0) - requests_before
        if used > max_requests:
            raise _Ceiling("request ceiling reached before %s (%d > %d)" % (step, used, max_requests))
        if time.monotonic() - started > max_seconds:
            raise _Ceiling("time ceiling reached before %s" % step)

    language = _language(cfg, history, date, valid)
    exclude = reserved_keys(cfg) + history.recent_subjects(int(cfg.get("research.avoid_repeat_days", 365)), today=date)
    topic = select_topic(cfg, llm, history, date, "documentary", language, news, exclude=exclude)
    room("research")
    pack = evergreen_pack(build_pack(cfg, llm, topic))
    need = int(cfg.get("research.min_sources", 3))
    if len(pack.sources) < need:
        raise RuntimeError("only %d sources for '%s'; need %d" % (len(pack.sources), topic.subject, need))
    problem = independence_problem(pack.sources, int(cfg.get("research.min_publisher_groups", 2)))
    if problem:
        raise RuntimeError("'%s': %s" % (topic.subject, problem))

    native = _accepts(writing.write_script, "evergreen")
    kw: Dict[str, Any] = {"evergreen": True} if native else {}
    room("writing")
    script = writing.write_script(cfg, llm, pack, **kw)
    rkw: Dict[str, Any] = {"evergreen": True} if _accepts(writing.review, "evergreen") else {}

    def reviewed(s: Script) -> QAReport:
        room("review")
        rep = writing.review(cfg, llm, s, pack, **rkw)
        for c in rep.checks:
            if c.name in NON_BLOCKING:
                c.blocking = False
        return rep

    report = reviewed(script)
    if not report.passed:
        room("revision")
        script = writing.revise(cfg, llm, script, pack, report)
        report = reviewed(script)
    if not report.passed:
        raise RuntimeError("script for '%s' failed review: %s" % (
            topic.subject, "; ".join("%s: %s" % (c.name, c.detail[:120]) for c in report.failures())))
    # The same voice fit as a normal video, with a wider margin: a stored spare is known to measure inside 8-10 minutes
    # with the real voice, and its final review passed on the fitted text.
    from . import pipeline  # lazy: pipeline imports this module
    room("voice")
    workdir = Path(cfg.root) / "work" / ("reserve-voice-" + now.strftime("%Y%m%dT%H%M%S"))
    try:
        workdir.mkdir(parents=True, exist_ok=True)
        script, clips, _final = pipeline._voice_fit(cfg, llm, script, pack, workdir, margin=SPARE_MARGIN)
        measured = pipeline.measured_seconds(cfg, clips)
    finally:
        shutil.rmtree(str(workdir), ignore_errors=True)
    path = _save(cfg, topic.slug, pack, script, now, date, native, measured)
    log.info("Reserve written: %s (evergreen parameter %s)", path.name, "used" if native else "not available, news sources dropped")
    return path


def _tighten_budget(cfg: Config, llm) -> None:
    """Make the spare script's own ceilings hard: the model client stops by itself at `reserve.max_requests` requests or
    `reserve.max_minutes` minutes, whichever comes first, even in the middle of a step (room() only looks between steps)."""
    budget = getattr(llm, "req_budget", None)
    if budget is None:
        return
    try:
        requests = int(cfg.get("reserve.max_requests", 80) or 0)
        seconds = float(cfg.get("reserve.max_minutes", 20) or 0) * 60
        if requests and (not budget.limit or requests < budget.limit):
            budget.limit = requests
        if seconds and (not budget.max_seconds or seconds < budget.max_seconds):
            budget.max_seconds = seconds
    except Exception as exc:  # noqa: BLE001
        log.warning("Could not tighten the AI budget for the reserve (%s)", type(exc).__name__)


def write_if_needed(cfg: Config, llm=None, news=None, now: Optional[dt.datetime] = None) -> Dict[str, str]:
    """The whole write decision. Never raises. Returns {"status": "written"|"skipped"|"failed", "detail": ...}."""
    try:
        if not cfg.get("reserve.enabled", True):
            return {"status": "skipped", "detail": "reserves are switched off (reserve.enabled)"}
        started = os.environ.get("JOB_START", "").strip()
        if started.isdigit():
            minutes = (time.time() - int(started)) / 60.0
            limit = float(cfg.get("reserve.start_before_minutes", 70))
            if minutes > limit:
                return {"status": "skipped", "detail": "the job already ran %.0f minutes; no time for a reserve" % minutes}
        now = now or _now()
        date = _today(cfg)
        history = History.load(cfg)
        if not history.already_published(date):
            return {"status": "skipped", "detail": "today's video is not published (reserves are written only after it)"}
        valid = clean(cfg, history, date, now)
        limit_n = int(cfg.get("reserve.max", 3))
        if len(valid) >= limit_n:
            return {"status": "skipped", "detail": "%d reserves already stored (maximum %d)" % (len(valid), limit_n)}
        per_day = int(cfg.get("reserve.per_day", 1))
        today_n = 0
        for r in valid:
            try:
                raw_day = json.loads(r.path.read_text(encoding="utf-8")).get("created_day")
            except Exception:  # noqa: BLE001
                raw_day = None
            today_n += 1 if raw_day == date.isoformat() else 0
        if today_n >= per_day:
            return {"status": "skipped", "detail": "a reserve was already written today"}
        llm = llm if llm is not None else get_llm(cfg)
        _tighten_budget(cfg, llm)
        if news is None:
            try:
                news = fetch_news(cfg)
            except Exception as exc:  # noqa: BLE001
                log.warning("No news for the reserve (%s)", type(exc).__name__)
                news = []
        path = write_one(cfg, llm, history, date, news, valid, now)
        return {"status": "written", "detail": path.name}
    except Exception as exc:  # noqa: BLE001  best effort: log only
        log.warning("Reserve not written: %s: %s", type(exc).__name__, str(exc)[:300])
        return {"status": "failed", "detail": "%s: %s" % (type(exc).__name__, str(exc)[:300])}
