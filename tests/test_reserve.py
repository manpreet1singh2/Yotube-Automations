"""Reserve scripts: writing, expiry, use in the last slot only, never a second video. All offline."""
from __future__ import annotations

import datetime as dt
import json

import pytest

from wealthdocs import __main__ as cli
from wealthdocs import pipeline, reserve
from wealthdocs.config import Config
from wealthdocs.history import History
from wealthdocs.llm import LLMError
from wealthdocs.models import (AudioClip, Check, QAReport, RenderResult, ResearchPack, Script, Segment, Source,
                               Topic, VisualAsset)
from wealthdocs.publish import youtube

DATE = dt.date(2027, 1, 2)
NOW = dt.datetime(2027, 1, 2, 12, 0, tzinfo=dt.timezone.utc)


def make_cfg(tmp_path, **extra):
    data = {"channel": {"timezone": "Asia/Kolkata", "language_mode": "alternate", "kind_mode": "alternate"},
            "research": {"max_topic_attempts": 2, "min_sources": 3, "avoid_repeat_days": 365},
            "duration": {"min": 480, "max": 600, "intro_seconds": 3.0, "outro_seconds": 4.0, "max_fit_rounds": 1},
            "reserve": {"max": 3, "max_age_days": 21}}
    data.update(extra)
    return Config(data, root=tmp_path)


def topic(name, lang="en"):
    return Topic(kind="documentary", language=lang, slug="documentary-" + name.lower(), title=name, subject=name)


def pack_for(t, n=4, recent=False):
    srcs = [Source(id="S%d" % i, title="t", url="https://site%d.example/%d" % (i, i), publisher="Pub%d" % i,
                   text="plain text " * 20) for i in range(1, n + 1)]
    if recent:
        srcs.append(Source(id="S%d" % (n + 1), title="n", url="https://news.example/n", publisher="News Daily", kind="news",
                           text="RECENT DEVELOPMENT (published 2027-01-01): something new " * 5))
    return ResearchPack(topic=t, sources=srcs)


def script_for(t):
    return Script(topic=t, language=t.language, title="T " + t.subject, description="D",
                  segments=[Segment(index=0, section="hook", narration="x")])


def add_reserve(cfg, name, lang="en", age_days=1.0, created_day=None):
    t = topic(name, lang)
    when = NOW - dt.timedelta(days=age_days)
    return reserve._save(cfg, t.slug, pack_for(t), script_for(t), when, created_day or DATE - dt.timedelta(days=1), True)


def mark_published(cfg, date=DATE, **extra):
    h = History.load(cfg)
    h.record(date, dict({"published": True, "video_id": "V0", "url": "u", "slug": "documentary-today", "subject": "Today"}, **extra))
    h.save()


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(pipeline, "get_llm", lambda cfg: object())
    monkeypatch.setattr(pipeline, "fetch_news", lambda cfg: [])
    monkeypatch.setattr(reserve, "get_llm", lambda cfg: type("L", (), {"requests_made": 0})())
    monkeypatch.setattr(reserve, "fetch_news", lambda cfg: [])
    monkeypatch.setattr(reserve.writing.checks, "all_deterministic", lambda cfg, s, p, evergreen=False: [])
    monkeypatch.delenv("JOB_START", raising=False)
    monkeypatch.setattr(reserve, "_today", lambda cfg: DATE)


# ---- writing ------------------------------------------------------------------------------------------
class Writer:
    def __init__(self, monkeypatch, native=True, bad=False, recent=True):
        self.calls = []
        self.kw = None
        self.review_kw = None
        self.bad = bad

        def select(cfg, llm, history, date, kind, language, news, exclude=None):
            self.calls.append({"kind": kind, "language": language, "exclude": list(exclude or [])})
            return topic("Fresh", language)
        monkeypatch.setattr(reserve, "select_topic", select)
        monkeypatch.setattr(reserve, "build_pack", lambda cfg, llm, t: pack_for(t, recent=recent))
        if native:
            def write(cfg, llm, pack, evergreen=False):
                self.kw = {"evergreen": evergreen, "sources": [s.id for s in pack.sources]}
                return script_for(pack.topic)

            def review(cfg, llm, script, pack, evergreen=False):
                self.review_kw = evergreen
                return self._report()
        else:
            def write(cfg, llm, pack):
                self.kw = {"sources": [s.id for s in pack.sources]}
                return script_for(pack.topic)

            def review(cfg, llm, script, pack):
                return self._report()
        self.fit = []

        def fit(cfg, llm, script, pack, workdir, margin=8.0, prereviewed=False):
            self.fit.append({"margin": margin, "workdir": workdir})
            return script, [AudioClip(segment=0, path="a.wav", duration=533.0)], QAReport()
        monkeypatch.setattr(pipeline, "_voice_fit", fit)
        monkeypatch.setattr(reserve.writing, "write_script", write)
        monkeypatch.setattr(reserve.writing, "review", review)
        monkeypatch.setattr(reserve.writing, "revise", lambda cfg, llm, s, p, r, **kw: s)

    def _report(self):
        return QAReport([Check("claims_supported", not self.bad, "" if not self.bad else "unsupported")])


def test_writes_one_reserve_when_published_and_below_max(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    mark_published(cfg)
    w = Writer(monkeypatch, native=True)
    out = reserve.write_if_needed(cfg, now=NOW)
    assert out["status"] == "written"
    files = list((tmp_path / "data" / "reserve").glob("*.json"))
    assert len(files) == 1
    stored = json.loads(files[0].read_text())
    assert stored["subject"] == "Fresh" and stored["script"]["title"] == "T Fresh" and stored["pack"]["sources"]
    assert w.kw["evergreen"] is True and w.review_kw is True
    assert w.kw["sources"] == ["S1", "S2", "S3", "S4", "S5"]  # the news source stays (independent reporting) ...
    assert stored["pack"]["sources"][4]["text"].startswith("DATED REPORT (published 2027-01-01)")  # ... relabelled
    assert stored["pack"]["topic"]["news"] == []
    assert w.fit[0]["margin"] == 20.0 and stored["measured_seconds"] == 540.0  # 533 + intro 3 + outro 4
    assert not list((tmp_path / "work").glob("reserve-voice-*"))  # throwaway audio folder removed
    assert w.calls[0]["kind"] == "documentary"
    assert reserve.all_reserves(cfg)[0].subject == "Fresh"


def test_fallback_without_evergreen_parameter_still_writes(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    mark_published(cfg)
    Writer(monkeypatch, native=False)
    assert reserve.write_if_needed(cfg, now=NOW)["status"] == "written"
    assert json.loads(next((tmp_path / "data" / "reserve").glob("*.json")).read_text())["evergreen_native"] is False


def test_spare_needs_independent_sources_like_build_pack(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    mark_published(cfg)
    Writer(monkeypatch, recent=False)
    only_wiki = lambda cfg_, llm, t: ResearchPack(topic=t, sources=[  # noqa: E731
        Source(id="S%d" % i, title="w", url="https://en.wikipedia.org/wiki/%d" % i, publisher="Wikipedia",
               text="plain text " * 30) for i in range(1, 5)])
    monkeypatch.setattr(reserve, "build_pack", only_wiki)
    out = reserve.write_if_needed(cfg, now=NOW)
    assert out["status"] == "failed" and "independent" in out["detail"]
    assert not list((tmp_path / "data" / "reserve").glob("*.json"))


def test_spare_that_cannot_be_voiced_inside_the_window_is_not_stored(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    mark_published(cfg)
    Writer(monkeypatch)

    def no_fit(*a, **k):
        raise pipeline.TopicRejected("Could not fit the script to 8-10 minutes (got 300s).")
    monkeypatch.setattr(pipeline, "_voice_fit", no_fit)
    out = reserve.write_if_needed(cfg, now=NOW)
    assert out["status"] == "failed" and "fit" in out["detail"]
    assert not list((tmp_path / "data" / "reserve").glob("*.json"))


def test_evergreen_pack_relabels_news_and_keeps_every_source():
    t = topic("X")
    t.news = ["n"]
    p = pack_for(t, recent=True)
    new = reserve.evergreen_pack(p)
    assert len(new.sources) == 5 and new.topic.news == [] and t.news == ["n"]
    assert new.sources[4].text.startswith("DATED REPORT (published 2027-01-01)") and not new.sources[4].text.startswith("RECENT")
    assert p.sources[4].text.startswith("RECENT DEVELOPMENT")  # the input is not changed


def test_subject_excludes_reserved_and_recently_published(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    mark_published(cfg)
    add_reserve(cfg, "Held")
    w = Writer(monkeypatch)
    reserve.write_if_needed(cfg, now=NOW)
    ex = w.calls[0]["exclude"]
    assert "documentary-held" in ex and "Held" in ex and "Today" in ex and "documentary-today" in ex


def test_skips_when_at_max_not_published_or_already_written_today(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path, reserve={"max": 2, "max_age_days": 21})
    w = Writer(monkeypatch)
    assert "not published" in reserve.write_if_needed(cfg, now=NOW)["detail"]
    mark_published(cfg)
    add_reserve(cfg, "A")
    add_reserve(cfg, "B")
    out = reserve.write_if_needed(cfg, now=NOW)
    assert out["status"] == "skipped" and "maximum 2" in out["detail"] and w.calls == []
    cfg2 = make_cfg(tmp_path, reserve={"max": 5, "max_age_days": 21})
    add_reserve(cfg2, "C", created_day=DATE)
    assert "already written today" in reserve.write_if_needed(cfg2, now=NOW)["detail"]
    assert w.calls == []


def test_write_failure_is_logged_only_and_never_raises(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    mark_published(cfg)
    before = json.loads((tmp_path / "data" / "history.json").read_text())
    Writer(monkeypatch, bad=True)
    assert reserve.write_if_needed(cfg, now=NOW)["status"] == "failed"
    monkeypatch.setattr(reserve, "select_topic", lambda *a, **k: (_ for _ in ()).throw(LLMError("quota", api_wide=True)))
    assert reserve.write_if_needed(cfg, now=NOW)["status"] == "failed"
    assert not list((tmp_path / "data" / "reserve").glob("*.json")) if (tmp_path / "data" / "reserve").exists() else True
    assert json.loads((tmp_path / "data" / "history.json").read_text()) == before  # today's record untouched
    assert not (tmp_path / "work" / "run-result.json").exists()


def test_request_ceiling_stops_writing(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path, reserve={"max": 3, "max_requests": 5})
    mark_published(cfg)
    Writer(monkeypatch)
    llm = type("L", (), {"requests_made": 0})()
    monkeypatch.setattr(reserve, "get_llm", lambda c: llm)

    def greedy(cfg_, llm_, pack, evergreen=False):
        llm.requests_made += 50
        return script_for(pack.topic)
    monkeypatch.setattr(reserve.writing, "write_script", greedy)
    out = reserve.write_if_needed(cfg, now=NOW)
    assert out["status"] == "failed" and "ceiling" in out["detail"]


def test_no_time_left_in_the_job_skips(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    mark_published(cfg)
    w = Writer(monkeypatch)
    import time
    monkeypatch.setenv("JOB_START", str(int(time.time()) - 80 * 60))
    assert reserve.write_if_needed(cfg, now=NOW)["status"] == "skipped" and w.calls == []


def test_cli_reserve_always_exits_zero(tmp_path, monkeypatch, capsys):
    cfg = make_cfg(tmp_path)
    monkeypatch.setattr(reserve, "write_if_needed", lambda c: {"status": "failed", "detail": "boom"})
    assert cli._reserve(None, cfg) == 0
    assert "failed" in capsys.readouterr().out


# ---- validity / cleanup -------------------------------------------------------------------------------
def test_expired_published_and_failing_reserves_are_deleted(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    old = add_reserve(cfg, "Old", age_days=22)
    pub = add_reserve(cfg, "Pub")
    bad = add_reserve(cfg, "Bad")
    good = add_reserve(cfg, "Good", age_days=2)
    junk = reserve.reserve_dir(cfg) / "junk.json"
    junk.write_text("{not json")
    h = History.load(cfg)
    h.record(DATE - dt.timedelta(days=3), {"published": True, "video_id": "V", "slug": "documentary-pub", "subject": "Pub"})
    real = lambda cfg_, s, p, evergreen=False: [Check("claims", s.topic.subject != "Bad", "no")]  # noqa: E731
    monkeypatch.setattr(reserve.writing.checks, "all_deterministic", real)
    valid = reserve.clean(cfg, h, DATE, NOW)
    assert [r.subject for r in valid] == ["Good"]
    assert good.exists() and not any(p.exists() for p in (old, pub, bad, junk))


def test_oldest_valid_reserve_is_taken_first(tmp_path):
    cfg = make_cfg(tmp_path)
    add_reserve(cfg, "Newer", age_days=1)
    add_reserve(cfg, "Older", age_days=5)
    assert reserve.next_valid(cfg, History.load(cfg), DATE, NOW).subject == "Older"


# ---- using a reserve ----------------------------------------------------------------------------------
class Live:
    """Stubs for the stages before and after the script. `bad` = all new subjects fail review."""

    def __init__(self, monkeypatch, tmp_path, new_script_fails=True, render_error=None, upload_error=None):
        self.uploads = []
        self.renders = 0
        names = ["Alpha", "Beta"]

        def select(cfg, llm, history, date, kind, language, news, exclude=None):
            skip = {e.casefold() for e in (exclude or [])}
            for n in names:
                if n.casefold() not in skip and topic(n).slug not in skip:
                    self.selected = getattr(self, "selected", []) + [n]
                    self.excludes = getattr(self, "excludes", []) + [list(exclude or [])]
                    return topic(n)
            raise RuntimeError("no other subject")
        monkeypatch.setattr(pipeline, "select_topic", select)
        monkeypatch.setattr(pipeline, "build_pack", lambda cfg, llm, t: pack_for(t))
        monkeypatch.setattr(pipeline.writing, "write_script", lambda cfg, llm, pack: script_for(pack.topic))
        monkeypatch.setattr(pipeline.writing, "revise", lambda cfg, llm, s, p, r, **kw: s)
        fails = new_script_fails

        def review(cfg, llm, script, pack):
            ok = not (fails and script.topic.subject in names)
            return QAReport([Check("claims_supported", ok, "" if ok else "unsupported claim")])
        monkeypatch.setattr(pipeline, "_review", review)
        monkeypatch.setattr(pipeline.audio, "synthesize",
                            lambda cfg, s, wd: [AudioClip(segment=0, path="a.wav", duration=533.0)])
        monkeypatch.setattr(pipeline.visuals, "gather", lambda cfg, s, d: [VisualAsset(segment=0, path="v.jpg")])
        monkeypatch.setattr(pipeline.visuals, "relevance_checks", lambda s, a: [])
        monkeypatch.setattr(pipeline.visuals, "thumbnail", lambda cfg, s, a, p: str(p))
        monkeypatch.setattr(pipeline.video, "verify", lambda *a: [])
        monkeypatch.setattr(pipeline.metadata, "build", lambda cfg, s, p, a, r: {"title": s.title, "privacy": "public"})
        monkeypatch.setattr(pipeline.youtube, "has_credentials", lambda c: False)

        def render(cfg, script, clips, assets, d):
            self.renders += 1
            if render_error:
                raise render_error
            return RenderResult(path=str(tmp_path / "v.mp4"), duration=540.0, width=1920, height=1080)
        monkeypatch.setattr(pipeline.video, "render", render)

        def upload(cfg, meta, result):
            self.uploads.append(meta["title"])
            if upload_error:
                raise upload_error
            return {"video_id": "RES1", "url": "https://www.youtube.com/watch?v=RES1",
                    "facts": {"checked": True, "exists": True, "privacy": "public", "upload_status": "processed",
                              "processing_status": "succeeded"}}
        monkeypatch.setattr(pipeline.youtube, "upload", upload)


def run(cfg, tmp_path, use_reserve=True):
    return pipeline.run(cfg, date=DATE, publish=True, workdir=tmp_path / "wd", use_reserve=use_reserve)


def test_last_slot_uses_oldest_reserve_after_script_failure(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    kept = add_reserve(cfg, "Newer", age_days=1)
    used = add_reserve(cfg, "Older", lang="hi", age_days=5)
    live = Live(monkeypatch, tmp_path)
    out = run(cfg, tmp_path)
    assert out["published"] and out["from_reserve"] is True and out["subject"] == "Older" and out["video_id"] == "RES1"
    assert out["language"] == "hi" and out["kind"] == "documentary"
    assert not used.exists() and kept.exists()  # used file deleted, the other stays
    entry = History.load(cfg).entries[DATE.isoformat()]
    assert entry["from_reserve"] is True and entry["published"] is True and entry["proof"]["checked"] is True
    assert live.uploads == ["T Older"]
    assert "Newer" not in (live.selected if hasattr(live, "selected") else [])


def test_records_language_differing_from_the_plan(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    planned = History.load(cfg).plan_language(DATE)
    other = "hi" if planned == "en" else "en"
    add_reserve(cfg, "Spare", lang=other)
    Live(monkeypatch, tmp_path)
    out = run(cfg, tmp_path)
    assert out["language"] == other and out["planned_language"] == planned
    assert History.load(cfg).entries[DATE.isoformat()]["planned_language"] == planned


def test_not_used_in_earlier_slots(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    kept = add_reserve(cfg, "Spare")
    live = Live(monkeypatch, tmp_path)
    with pytest.raises(pipeline.NotPublished):
        run(cfg, tmp_path, use_reserve=False)
    assert kept.exists() and live.uploads == []
    assert not History.load(cfg).already_published(DATE)


def test_no_reserve_available_keeps_the_original_failure(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    Live(monkeypatch, tmp_path)
    with pytest.raises(pipeline.NotPublished, match="No subject could be turned"):
        run(cfg, tmp_path)


def _no_ai(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("no AI call is allowed for a pre-reviewed spare")
    monkeypatch.setattr(pipeline, "_review", boom)


def test_llm_outage_in_last_slot_also_uses_reserve(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    used = add_reserve(cfg, "Spare")
    live = Live(monkeypatch, tmp_path)

    def down(cfg_):
        raise LLMError("All Gemini models failed or are out of quota", api_wide=True)
    monkeypatch.setattr(pipeline, "get_llm", down)
    _no_ai(monkeypatch)  # the real path: _NoLLM, deterministic re-check only, no review call
    out = run(cfg, tmp_path)
    assert out["from_reserve"] and not used.exists() and live.uploads == ["T Spare"]


def test_real_review_with_no_llm_raises_api_wide(monkeypatch):
    from wealthdocs import writing
    monkeypatch.setattr(writing.checks, "all_deterministic", lambda cfg, s, p, evergreen=False: [])
    t = topic("X")
    with pytest.raises(LLMError) as err:
        writing.review(Config({}, root="/nonexistent"), pipeline._NoLLM(), script_for(t), pack_for(t))
    assert err.value.api_wide


def test_rewritten_spare_needs_the_full_review_and_stays_when_ai_is_down(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    kept = add_reserve(cfg, "Spare")
    live = Live(monkeypatch, tmp_path)
    lengths = iter([400.0, 533.0])  # too short first: the fit loop must rewrite
    monkeypatch.setattr(pipeline.audio, "synthesize",
                        lambda cfg_, s, wd: [AudioClip(segment=0, path="a.wav", duration=next(lengths))])
    monkeypatch.setattr(pipeline.writing, "fit_duration", lambda cfg_, llm, s, p, secs: s)
    monkeypatch.setattr(pipeline, "get_llm", lambda c: (_ for _ in ()).throw(LLMError("quota", api_wide=True)))

    def review(cfg_, llm, s, p):
        raise LLMError("The AI is not available right now.", api_wide=True)
    monkeypatch.setattr(pipeline, "_review", review)
    with pytest.raises(pipeline.NotPublished, match="No reserve script could be used"):
        run(cfg, tmp_path)
    assert kept.exists() and live.uploads == [] and live.renders == 0


# ---- several spares ----------------------------------------------------------------------------------
def test_planned_language_is_tried_first_then_oldest(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    planned = History.load(cfg).plan_language(DATE)
    other = "hi" if planned == "en" else "en"
    add_reserve(cfg, "WrongLang", lang=other, age_days=9)
    add_reserve(cfg, "RightNew", lang=planned, age_days=1)
    add_reserve(cfg, "RightOld", lang=planned, age_days=5)
    order = [r.subject for r in reserve.candidates(cfg, History.load(cfg), DATE, planned, NOW)]
    assert order == ["RightOld", "RightNew", "WrongLang"]


def test_a_bad_spare_is_deleted_and_the_next_one_is_used(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    bad = add_reserve(cfg, "Bad", age_days=9)
    good = add_reserve(cfg, "Good", age_days=2)
    live = Live(monkeypatch, tmp_path)
    monkeypatch.setattr(pipeline.audio, "synthesize", lambda cfg_, s, wd: [AudioClip(
        segment=0, path="a.wav", duration=100.0 if s.topic.subject == "Bad" else 533.0)])
    monkeypatch.setattr(pipeline.writing, "fit_duration", lambda cfg_, llm, s, p, secs: s)
    _no_ai(monkeypatch)
    out = run(cfg, tmp_path)
    assert out["subject"] == "Good" and not bad.exists() and not good.exists()
    assert live.uploads == ["T Good"] and live.renders == 1


def test_final_checks_failing_deletes_that_spare_and_tries_the_next(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    bad = add_reserve(cfg, "Bad", age_days=9)
    good = add_reserve(cfg, "Good", age_days=2)
    live = Live(monkeypatch, tmp_path)
    _no_ai(monkeypatch)
    monkeypatch.setattr(pipeline.video, "verify", lambda cfg_, result, script, *a: [
        Check("no_wrong_person", script.topic.subject != "Bad", "wrong person")])
    out = run(cfg, tmp_path)
    assert out["subject"] == "Good" and not bad.exists() and not good.exists() and live.renders == 2
    assert live.uploads == ["T Good"]


def test_infrastructure_failures_keep_every_spare_and_stop_at_two_renders(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    files = [add_reserve(cfg, n, age_days=a) for n, a in (("A", 9), ("B", 8), ("C", 7))]
    live = Live(monkeypatch, tmp_path, render_error=RuntimeError("ffmpeg died"))
    _no_ai(monkeypatch)
    with pytest.raises(pipeline.NotPublished):
        run(cfg, tmp_path)
    assert live.renders == 2 and live.uploads == [] and all(f.exists() for f in files)
    entry = History.load(cfg).entries[DATE.isoformat()]
    assert entry["failed"] is True and entry["failed_runs"] == 1


def test_upload_error_never_leads_to_another_spare(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    files = [add_reserve(cfg, "A", age_days=9), add_reserve(cfg, "B", age_days=2)]
    live = Live(monkeypatch, tmp_path, upload_error=youtube.UploadError("nope"))
    _no_ai(monkeypatch)
    with pytest.raises(youtube.UploadError):
        run(cfg, tmp_path)
    assert live.uploads == ["T A"] and live.renders == 1 and all(f.exists() for f in files)


def test_channel_day_change_stops_the_spares(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    files = [add_reserve(cfg, "A", age_days=9), add_reserve(cfg, "B", age_days=2)]
    live = Live(monkeypatch, tmp_path)
    _no_ai(monkeypatch)
    monkeypatch.setattr(pipeline, "today", lambda c: DATE + dt.timedelta(days=1))
    (tmp_path / "wd2").mkdir()
    with pytest.raises(pipeline.NotPublished, match="channel day changed"):
        pipeline._use_reserve(cfg, DATE, True, "documentary", "en", tmp_path / "wd2", [], pipeline.NotPublished("x"),
                              pipeline._NoLLM())
    assert live.uploads == [] and live.renders == 1 and all(f.exists() for f in files)


# ---- matching a video that is already on YouTube -------------------------------------------------------
def test_found_video_with_a_spares_title_consumes_that_spare(tmp_path):
    cfg = make_cfg(tmp_path)
    spare = add_reserve(cfg, "Spare")
    h = History.load(cfg)
    out = pipeline._record_found(h, DATE, {"video_id": "V9", "title": "T Spare"}, cfg)
    assert out["subject"] == "Spare" and out["slug"] == "documentary-spare" and out["from_reserve"] is True
    assert not spare.exists()
    assert History.load(cfg).entries[DATE.isoformat()]["subject"] == "Spare"


def test_already_uploaded_with_the_same_title_uses_the_script_in_hand(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    kept = add_reserve(cfg, "Spare")
    Live(monkeypatch, tmp_path, upload_error=youtube.AlreadyUploaded("dup", "OLDVID", "T Spare"))
    _no_ai(monkeypatch)
    out = run(cfg, tmp_path)
    assert out["reconciled"] and out["subject"] == "Spare" and out["from_reserve"] is True and not kept.exists()


def test_history_write_error_does_not_turn_a_live_video_into_a_failure(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    Live(monkeypatch, tmp_path, new_script_fails=False,
         upload_error=youtube.AlreadyUploaded("dup", "OLDVID", "other title"))

    def broken(self):
        raise OSError("disk full")
    monkeypatch.setattr(History, "save", broken)
    out = run(cfg, tmp_path, use_reserve=False)
    assert out["video_id"] == "OLDVID" and out["reconciled"] is True


def test_not_used_after_render_failure_and_file_stays(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    kept = add_reserve(cfg, "Spare")
    # a NEW script works, the render then fails: that is not a script problem -> no reserve, no second try
    live = Live(monkeypatch, tmp_path, new_script_fails=False, render_error=RuntimeError("ffmpeg died"))
    with pytest.raises(RuntimeError, match="ffmpeg died"):
        run(cfg, tmp_path)
    assert live.renders == 1 and live.uploads == [] and kept.exists()


def test_reserve_video_that_fails_keeps_its_file(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    kept = add_reserve(cfg, "Spare")
    live = Live(monkeypatch, tmp_path, render_error=RuntimeError("ffmpeg died"))
    with pytest.raises(RuntimeError):
        run(cfg, tmp_path)
    assert kept.exists() and live.uploads == []
    assert not History.load(cfg).already_published(DATE)
    assert History.load(cfg).entries[DATE.isoformat()]["failed"] is True


def test_upload_and_login_failures_never_consume_or_repeat(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    kept = add_reserve(cfg, "Spare")
    live = Live(monkeypatch, tmp_path, new_script_fails=False, upload_error=youtube.LoginDead("bad", "invalid_grant"))
    with pytest.raises(youtube.LoginDead):
        run(cfg, tmp_path)
    assert live.uploads == ["T Alpha"] and kept.exists()  # one upload attempt, reserve untouched


def test_reserve_upload_failure_keeps_file(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    kept = add_reserve(cfg, "Spare")
    live = Live(monkeypatch, tmp_path, upload_error=youtube.UploadError("nope"))
    with pytest.raises(youtube.UploadError):
        run(cfg, tmp_path)
    assert kept.exists() and live.uploads == ["T Spare"]


def test_double_publish_is_impossible(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    kept = add_reserve(cfg, "Spare")
    live = Live(monkeypatch, tmp_path)
    mark_published(cfg)
    with pytest.raises(pipeline.AlreadyPublished):
        run(cfg, tmp_path)
    assert live.uploads == [] and kept.exists()

    # Published meanwhile by another process: the fresh history check before the reserve path stops it.
    cfg2 = make_cfg(tmp_path / "two")
    kept2 = add_reserve(cfg2, "Spare")
    live2 = Live(monkeypatch, tmp_path)
    real = pipeline._choose_and_prepare

    def sneaky(*a, **k):
        try:
            return real(*a, **k)
        finally:
            mark_published(cfg2)
    monkeypatch.setattr(pipeline, "_choose_and_prepare", sneaky)
    with pytest.raises(pipeline.AlreadyPublished):
        run(cfg2, tmp_path)
    assert live2.uploads == [] and kept2.exists()


def test_reserve_path_still_meets_the_youtube_day_guard(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    kept = add_reserve(cfg, "Spare")
    live = Live(monkeypatch, tmp_path, upload_error=youtube.AlreadyUploaded("dup", "OLDVID", "t"))
    out = run(cfg, tmp_path)
    assert out["reconciled"] is True and out["video_id"] == "OLDVID"
    assert kept.exists() and live.uploads == ["T Spare"]  # YouTube refused inside upload(): nothing was posted by us


def test_reserved_subjects_are_excluded_from_normal_selection(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    add_reserve(cfg, "Alpha")  # the subject the normal path would pick first
    live = Live(monkeypatch, tmp_path, new_script_fails=False)
    out = run(cfg, tmp_path, use_reserve=False)
    assert out["subject"] == "Beta" and live.selected == ["Beta"]
    assert "documentary-alpha" in live.excludes[0]


def test_locked_private_video_still_counts_as_published_with_reason(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    live = Live(monkeypatch, tmp_path, new_script_fails=False)
    monkeypatch.setattr(pipeline.youtube, "upload", lambda c, m, r: {
        "video_id": "LOCK1", "url": "https://www.youtube.com/watch?v=LOCK1",
        "facts": {"checked": True, "exists": True, "privacy": "private", "upload_status": "processed",
                  "processing_status": "succeeded"}})
    out = run(cfg, tmp_path, use_reserve=False)
    assert out["published"] and out["proof"]["privacy"] == "private" and "cannot see it" in out["proof"]["problems"][0]
    entry = History.load(cfg).entries[DATE.isoformat()]
    assert entry["published"] is True and entry["proof"]["problems"] and entry["video_id"] == "LOCK1"
    from wealthdocs import report
    result = report.build("published", out)
    assert result["alerts"] and "LOCK1" in result["alerts"][0]
    # a second run the same day is a no-op: never a second upload
    with pytest.raises(pipeline.AlreadyPublished):
        run(cfg, tmp_path, use_reserve=False)
    assert live.renders == 1
