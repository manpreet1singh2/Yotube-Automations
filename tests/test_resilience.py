"""Self-healing behaviour: topic retry, quota stop, failure history, reconciliation, preflight, summary."""
from __future__ import annotations

import datetime as dt
import json

import pytest

from wealthdocs import __main__ as cli
from wealthdocs import pipeline, preflight, report
from wealthdocs.config import Config
from wealthdocs.history import History
from wealthdocs.llm import LLMError
from wealthdocs.models import (AudioClip, Check, QAReport, VisualAsset, ResearchPack, Script, Segment, Source, Topic)

DATE = dt.date(2026, 12, 31)


def make_cfg(tmp_path, **extra):
    data = {"channel": {"timezone": "Asia/Kolkata", "language_mode": "alternate", "kind_mode": "alternate"},
            "research": {"max_topic_attempts": 3, "min_sources": 3},
            "duration": {"min": 480, "max": 600, "intro_seconds": 3.0, "outro_seconds": 4.0, "max_fit_rounds": 1}}
    data.update(extra)
    return Config(data, root=tmp_path)


def topic(name):
    return Topic(kind="documentary", language="en", slug="documentary-" + name.lower(), title=name, subject=name)


def pack_for(t, n=3):
    return ResearchPack(topic=t, sources=[Source(id="S%d" % i, title="t", url="https://x/%d" % i) for i in range(1, n + 1)])


def script_for(t):
    return Script(topic=t, language="en", title="T", description="D",
                  segments=[Segment(index=0, section="hook", narration="x")])


class Stage:
    """Installs fakes for every stage before rendering. `bad` subjects fail review."""

    def __init__(self, monkeypatch, bad=(), quota_on=None, names=("Alpha", "Beta", "Gamma", "Delta")):
        self.selected = []
        self.excludes = []
        self.names = list(names)
        self.bad = set(bad)
        self.quota_on = quota_on
        self.current = None
        monkeypatch.setattr(pipeline, "select_topic", self.select)
        monkeypatch.setattr(pipeline, "build_pack", lambda cfg, llm, t: pack_for(t))
        monkeypatch.setattr(pipeline.writing, "write_script", self.write)
        monkeypatch.setattr(pipeline.writing, "revise", lambda cfg, llm, s, p, r, **kw: s)
        monkeypatch.setattr(pipeline, "_review", self.review)
        monkeypatch.setattr(pipeline.audio, "synthesize",
                            lambda cfg, s, wd: [AudioClip(segment=0, path="a.wav", duration=533.0)])

    def select(self, cfg, llm, history, date, kind, language, news, exclude=None):
        self.excludes.append(list(exclude or []))
        skip = {e.casefold() for e in (exclude or [])}
        for n in self.names:
            if n.casefold() not in skip and topic(n).slug not in skip:
                self.selected.append(n)
                self.current = n
                return topic(n)
        raise RuntimeError("no other subject")

    def write(self, cfg, llm, pack):
        if self.quota_on == pack.topic.subject:
            raise LLMError("All Gemini models failed or are out of quota. gemini-x: HTTP 429", api_wide=True)
        return script_for(pack.topic)

    def review(self, cfg, llm, script, pack):
        ok = script.topic.subject not in self.bad
        return QAReport([Check("claims_supported", ok, "" if ok else "unsupported claim")])


@pytest.fixture(autouse=True)
def no_llm(monkeypatch):
    monkeypatch.setattr(pipeline, "get_llm", lambda cfg: object())
    monkeypatch.setattr(pipeline, "fetch_news", lambda cfg: [])


def prepare(cfg, tmp_path, attempts=None):
    history = History.load(cfg)
    attempts = attempts if attempts is not None else []
    wd = tmp_path / "wd"
    wd.mkdir(exist_ok=True)
    return pipeline._choose_and_prepare(cfg, object(), history, DATE, "documentary", "en", [], wd, attempts), attempts, wd


def test_first_subject_fails_review_second_succeeds(tmp_path, monkeypatch):
    stage = Stage(monkeypatch, bad={"Alpha"})
    (res, attempts, wd) = prepare(make_cfg(tmp_path), tmp_path)
    assert res[0].subject == "Beta"
    assert stage.selected == ["Alpha", "Beta"]
    assert attempts[0]["subject"] == "Alpha" and "review" in attempts[0]["reason"]
    assert stage.excludes[1] == ["documentary-alpha", "Alpha"]
    rejected = json.loads((wd / "rejected_topics.json").read_text())
    assert rejected[0]["subject"] == "Alpha"


def test_too_few_sources_is_rejected_then_next(tmp_path, monkeypatch):
    Stage(monkeypatch)
    calls = []

    def packs(cfg, llm, t):
        calls.append(t.subject)
        return pack_for(t, 1 if t.subject == "Alpha" else 3)
    monkeypatch.setattr(pipeline, "build_pack", packs)
    (res, attempts, _wd) = prepare(make_cfg(tmp_path), tmp_path)
    assert res[0].subject == "Beta" and "sources" in attempts[0]["reason"]


def test_gives_up_after_max_attempts(tmp_path, monkeypatch):
    stage = Stage(monkeypatch, bad={"Alpha", "Beta", "Gamma", "Delta"})
    attempts = []
    with pytest.raises(pipeline.NotPublished) as exc:
        prepare(make_cfg(tmp_path), tmp_path, attempts)
    assert stage.selected == ["Alpha", "Beta", "Gamma"]  # max_topic_attempts = 3
    assert len(exc.value.attempts) == 3 and not isinstance(exc.value, pipeline.Stopped)


def test_quota_stops_cleanly_without_trying_next_subject(tmp_path, monkeypatch):
    stage = Stage(monkeypatch, quota_on="Alpha")
    with pytest.raises(pipeline.Stopped):
        prepare(make_cfg(tmp_path), tmp_path)
    assert stage.selected == ["Alpha"]


def test_unusable_llm_answer_is_a_topic_problem(tmp_path, monkeypatch):
    stage = Stage(monkeypatch)
    orig = stage.write

    def write(cfg, llm, pack):
        if pack.topic.subject == "Alpha":
            raise LLMError("Gemini did not return valid JSON after a retry: boom")
        return orig(cfg, llm, pack)
    monkeypatch.setattr(pipeline.writing, "write_script", write)
    (res, attempts, _wd) = prepare(make_cfg(tmp_path), tmp_path)
    assert res[0].subject == "Beta" and "nothing usable" in attempts[0]["reason"]


def test_api_wide_classifier():
    assert pipeline.api_wide_failure(LLMError("Gemini request failed: HTTP 503", api_wide=True))
    assert not pipeline.api_wide_failure(LLMError("Gemini did not return valid JSON"))
    assert not pipeline.api_wide_failure(ValueError("x"))


# ---- failure history and same-day retry ---------------------------------------------------------
def test_failed_day_is_recorded_and_does_not_block_retry(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    Stage(monkeypatch, bad={"Alpha", "Beta", "Gamma", "Delta"})
    monkeypatch.setattr(pipeline.youtube, "has_credentials", lambda c: False)
    with pytest.raises(pipeline.NotPublished):
        pipeline.run(cfg, date=DATE, publish=True, workdir=tmp_path / "w")
    h = History.load(cfg)
    entry = h.entries[DATE.isoformat()]
    assert entry["published"] is False and entry["failed"] is True and entry["reason"]
    assert [a["subject"] for a in entry["attempts"]] == ["Alpha", "Beta", "Gamma"]
    assert "slug" not in entry and "subject" not in entry  # not counted as a used subject
    assert not h.already_published(DATE) and h.recent_subjects(365, today=DATE) == []

    # Later slot, same day: previous subjects are skipped, Delta works, entry is overwritten.
    stage = Stage(monkeypatch, bad=())
    monkeypatch.setattr(pipeline, "_run", lambda *a, **k: _fake_success(cfg))
    out = pipeline.run(cfg, date=DATE, publish=True, workdir=tmp_path / "w")
    assert out["published"] is True
    h = History.load(cfg)
    assert h.already_published(DATE) and "failed" not in h.entries[DATE.isoformat()]
    del stage


def _fake_success(cfg):
    out = _success_outcome()
    h = History.load(cfg)
    h.record(DATE, out)
    h.save()
    return out


def _success_outcome():
    return {"date": DATE.isoformat(), "published": True, "video_id": "V1", "url": "u", "subject": "Delta",
            "slug": "documentary-delta", "kind": "documentary", "language": "en", "title": "T", "duration": 540}


def test_same_day_retry_skips_subjects_rejected_earlier_but_other_days_ignored(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    h = History.load(cfg)
    h.record(DATE, {"published": False, "failed": True, "reason": "r",
                    "attempts": [{"slug": "documentary-alpha", "subject": "Alpha", "reason": "bad"}]})
    h.record(DATE - dt.timedelta(days=1), {"published": False, "failed": True, "reason": "r",
                                           "attempts": [{"slug": "documentary-beta", "subject": "Beta", "reason": "bad"}]})
    assert [a["subject"] for a in pipeline._prior_attempts(h, DATE)] == ["Alpha"]
    stage = Stage(monkeypatch)
    (res, _a, _wd) = prepare(cfg, tmp_path, pipeline._prior_attempts(h, DATE))
    assert res[0].subject == "Beta"  # the earlier day's failure of Beta does not matter today
    assert stage.selected == ["Beta"]


def test_failure_never_overwrites_published(tmp_path):
    cfg = make_cfg(tmp_path)
    h = History.load(cfg)
    h.record(DATE, {"published": True, "video_id": "V"})
    h.save()
    pipeline.record_failure(cfg, DATE, "late failure", [])
    assert History.load(cfg).entries[DATE.isoformat()]["published"] is True


def test_unexpected_crash_is_recorded_too(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    monkeypatch.setattr(pipeline.youtube, "has_credentials", lambda c: False)

    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(pipeline, "_run", boom)
    with pytest.raises(OSError):
        pipeline.run(cfg, date=DATE, publish=True, workdir=tmp_path / "w")
    assert "disk full" in History.load(cfg).entries[DATE.isoformat()]["reason"]


def test_dry_run_records_nothing(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    monkeypatch.setattr(pipeline, "_run", lambda *a, **k: (_ for _ in ()).throw(pipeline.NotPublished("x")))
    with pytest.raises(pipeline.NotPublished):
        pipeline.run(cfg, date=DATE, publish=False, workdir=tmp_path / "w")
    assert History.load(cfg).entries == {}


# ---- reconciliation -----------------------------------------------------------------------------
def test_reconcile_records_video_found_on_youtube(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    monkeypatch.setattr(pipeline.youtube, "has_credentials", lambda c: True)
    monkeypatch.setattr(pipeline.youtube, "find_todays_upload",
                        lambda c: {"video_id": "ABC", "title": "Found", "url": "https://www.youtube.com/watch?v=ABC"})
    monkeypatch.setattr(pipeline, "_run", lambda *a, **k: pytest.fail("must not make a second video"))
    out = pipeline.run(cfg, date=DATE, publish=True, workdir=tmp_path / "w")
    assert out["published"] and out["reconciled"] and out["video_id"] == "ABC"
    assert History.load(cfg).already_published(DATE)


def test_reconcile_skipped_without_credentials_and_in_mock(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    called = []
    monkeypatch.setattr(pipeline.youtube, "find_todays_upload", lambda c: called.append(1))
    monkeypatch.setattr(pipeline.youtube, "has_credentials", lambda c: False)
    assert pipeline._reconcile(cfg, History.load(cfg), DATE) is None
    monkeypatch.setattr(pipeline.youtube, "has_credentials", lambda c: True)
    mock_cfg = make_cfg(tmp_path)
    mock_cfg.mock = True
    assert pipeline._reconcile(mock_cfg, History.load(cfg), DATE) is None
    assert called == []


def test_reconcile_lookup_error_does_not_stop_the_run(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    monkeypatch.setattr(pipeline.youtube, "has_credentials", lambda c: True)

    def fail(c):
        raise RuntimeError("network")
    monkeypatch.setattr(pipeline.youtube, "find_todays_upload", fail)
    assert pipeline._reconcile(cfg, History.load(cfg), DATE) is None


def test_find_todays_upload_none_in_mock(tmp_path):
    from wealthdocs.publish import youtube
    cfg = make_cfg(tmp_path)
    cfg.mock = True
    assert youtube.find_todays_upload(cfg) is None


# ---- check command ------------------------------------------------------------------------------
def test_check_command_exit_codes(monkeypatch, capsys):
    monkeypatch.setattr(preflight, "run_checks", lambda cfg, offline=False: [
        Check("a", True, "fine"), Check("b", False, "broken thing"), Check("c", False, "meh", blocking=False)])
    assert cli.main(["check"]) == 1
    out = capsys.readouterr().out
    assert "FAIL  b" in out and "WARN  c" in out and "PASS  a" in out
    monkeypatch.setattr(preflight, "run_checks", lambda cfg, offline=False: [Check("a", True, "ok")])
    assert cli.main(["check", "--offline"]) == 0


def test_run_checks_online_with_fakes(tmp_path, monkeypatch):
    for n in preflight.REQUIRED_SECRETS:
        monkeypatch.setenv(n, "x-" + n)
    cfg = make_cfg(tmp_path, voice={"engine_order": ["piper"], "piper_voice": {"en": "en_US-joe-medium", "hi": "hi_IN-rasa_male-medium"}})

    class FakeLLM:
        def __init__(self, cfg):
            pass

        def discover(self):
            return ["gemini-a"]

        def models_for(self, role):
            return ["gemini-a"]
    import wealthdocs.llm as llm_mod
    from wealthdocs.publish import youtube
    monkeypatch.setattr(llm_mod, "GeminiLLM", FakeLLM)
    monkeypatch.setattr(youtube, "channel_info", lambda c: {"title": "My Channel", "id": "UC1"})
    monkeypatch.setattr(preflight, "check_ffmpeg", lambda c: [Check("ffmpeg", True, "/bin/ffmpeg")])
    monkeypatch.setattr(preflight, "check_voices", lambda c, network=True: [Check("voice", True, "cached")])
    monkeypatch.setattr(preflight, "check_fonts", lambda c: [Check("fonts", True, "ok")])
    monkeypatch.setattr(preflight, "check_shaping", lambda c: Check("hindi text shaping", True, "ok"))
    checks = preflight.run_checks(cfg)
    names = {c.name: c for c in checks}
    assert "gemini-a" in names["gemini key"].detail and "My Channel" in names["youtube login"].detail
    assert preflight.ok(checks)
    assert "x-GEMINI_API_KEY" not in preflight.render_table(checks)


def test_missing_secret_is_blocking_and_named(tmp_path, monkeypatch):
    for n in preflight.REQUIRED_SECRETS + preflight.OPTIONAL_SECRETS:
        monkeypatch.delenv(n, raising=False)
    checks = preflight.check_secrets(make_cfg(tmp_path))
    failed = [c.name for c in checks if c.blocking and not c.passed]
    assert failed == ["secret " + n for n in preflight.REQUIRED_SECRETS]
    assert not preflight.ok(checks)


def test_offline_check_skips_secrets_and_network(tmp_path, monkeypatch):
    monkeypatch.setattr(preflight, "check_ffmpeg", lambda c: [Check("ffmpeg", True, "x")])
    monkeypatch.setattr(preflight, "check_shaping", lambda c: Check("hindi text shaping", True, "ok"))
    cfg = make_cfg(tmp_path, voice={"engine_order": ["gemini"]})
    names = [c.name for c in preflight.run_checks(cfg, offline=True)]
    assert not any(n.startswith("secret") or n in ("gemini key", "youtube login") for n in names)


# ---- run result and summary ---------------------------------------------------------------------
def test_failure_report_and_summary(tmp_path, monkeypatch):
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    cfg = make_cfg(tmp_path)
    wd = tmp_path / "wd"
    wd.mkdir()
    (wd / "qa.json").write_text(json.dumps({"passed": False, "checks": [
        {"name": "claims_supported", "passed": False, "detail": "bad", "blocking": True}]}))
    report.write(cfg, report.build("failed", reason="No subject", attempts=[{"subject": "Alpha", "reason": "review"}],
                                   workdir=wd, date="2026-12-31"))
    data = json.loads((tmp_path / "work" / "run-result.json").read_text())
    assert data["status"] == "failed" and data["reason"] == "No subject"
    text = summary.read_text()
    assert "No video today" in text and "Alpha" in text and "claims_supported" in text


def test_main_run_failure_exit_code_and_result(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    monkeypatch.setattr(cli.config, "load", lambda mock=False: cfg)

    def stop(*a, **k):
        raise pipeline.Stopped("quota", [{"subject": "A", "reason": "quota"}], None)
    monkeypatch.setattr(cli.pipeline, "run", stop)
    monkeypatch.setattr(cli.pipeline.youtube, "has_credentials", lambda c: True)
    assert cli.main(["run"]) == 1
    assert json.loads((tmp_path / "work" / "run-result.json").read_text())["status"] == "failed"
    monkeypatch.setattr(cli.pipeline, "run", lambda *a, **k: (_ for _ in ()).throw(pipeline.AlreadyPublished("A video was already published on x; one per day.")))
    assert cli.main(["run"]) == 0


# ---- the publishing half of _run (rendering stubbed out) ----------------------------------------
class FakeResult:
    path = "v.mp4"
    duration = 540.0
    thumbnail_path = ""
    srt_path = ""
    chapters = []


def stub_render(monkeypatch, upload):
    Stage(monkeypatch)
    monkeypatch.setattr(pipeline.visuals, "gather", lambda cfg, s, wd: [VisualAsset(segment=0, path="p.jpg")])
    monkeypatch.setattr(pipeline.video, "render", lambda *a, **k: FakeResult())
    monkeypatch.setattr(pipeline.visuals, "thumbnail", lambda *a, **k: "t.jpg")
    monkeypatch.setattr(pipeline.video, "verify", lambda *a, **k: [])
    monkeypatch.setattr(pipeline.metadata, "build", lambda *a, **k: {"title": "T"})
    monkeypatch.setattr(pipeline.youtube, "upload", upload)
    monkeypatch.setattr(pipeline.youtube, "has_credentials", lambda c: False)


def test_publish_half_records_success(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    stub_render(monkeypatch, lambda c, m, r: {"video_id": "V9", "url": "https://y/V9"})
    out = pipeline.run(cfg, date=DATE, publish=True, workdir=tmp_path / "w")
    assert out["published"] and out["video_id"] == "V9"
    entry = History.load(cfg).entries[DATE.isoformat()]
    assert entry["published"] is True and "workdir" not in entry
    assert (tmp_path / "w" / "qa.json").exists()


def test_upload_found_duplicate_is_recorded_not_failed(tmp_path, monkeypatch):
    from wealthdocs.publish import youtube

    def dup(c, m, r):
        raise youtube.AlreadyUploaded("already uploaded today", "OLD", "Old title")
    cfg = make_cfg(tmp_path)
    stub_render(monkeypatch, dup)
    out = pipeline.run(cfg, date=DATE, publish=True, workdir=tmp_path / "w")
    assert out["published"] and out["video_id"] == "OLD"
    assert History.load(cfg).already_published(DATE)


def test_late_render_past_midnight_is_not_published(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    stub_render(monkeypatch, lambda c, m, r: pytest.fail("must not upload"))
    days = iter([DATE, DATE + dt.timedelta(days=1)])
    monkeypatch.setattr(pipeline, "today", lambda c: next(days))
    with pytest.raises(pipeline.NotPublished, match="day changed"):
        pipeline.run(cfg, publish=True, workdir=tmp_path / "w")
    assert not History.load(cfg).already_published(DATE)
    assert History.load(cfg).entries[DATE.isoformat()]["published"] is False


# ---- orchestration hardening -------------------------------------------------------------------
def test_api_wide_attribute_wins_over_message():
    flagged = LLMError("something unrecognised")
    flagged.api_wide = True
    assert pipeline.api_wide_failure(flagged)
    unflagged = LLMError("Gemini request rejected: HTTP 400 bad prompt")
    unflagged.api_wide = False
    assert not pipeline.api_wide_failure(unflagged)


def test_already_published_is_its_own_type_and_exit_zero(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    monkeypatch.setattr(cli.config, "load", lambda mock=False: cfg)
    monkeypatch.setattr(cli.pipeline.youtube, "has_credentials", lambda c: True)

    def stop(*a, **k):
        raise pipeline.AlreadyPublished("anything at all")
    monkeypatch.setattr(cli.pipeline, "run", stop)
    assert cli.main(["run"]) == 0


def test_publish_run_without_youtube_secrets_fails_fast_and_records_nothing(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    monkeypatch.setattr(cli.config, "load", lambda mock=False: cfg)
    for name in ("YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(cli.pipeline, "run", lambda *a, **k: pytest.fail("must not start the pipeline"))
    assert cli.main(["run"]) == 1
    data = json.loads((tmp_path / "work" / "run-result.json").read_text())
    assert "YouTube secrets missing" in data["reason"]
    assert not (tmp_path / "data" / "history.json").exists()


def test_failure_after_script_accepted_excludes_subject_next_slot(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    stub_render(monkeypatch, lambda c, m, r: {"video_id": "V", "url": "u"})

    def boom(*a, **k):
        raise RuntimeError("ffmpeg exploded")
    monkeypatch.setattr(pipeline.video, "render", boom)
    with pytest.raises(RuntimeError):
        pipeline.run(cfg, date=DATE, publish=True, workdir=tmp_path / "w")
    entry = History.load(cfg).entries[DATE.isoformat()]
    assert entry["attempts"] and entry["attempts"][0]["subject"] == "Alpha"
    assert "ffmpeg exploded" in entry["attempts"][0]["reason"]


def test_history_save_failure_after_upload_is_not_a_failed_run(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    stub_render(monkeypatch, lambda c, m, r: {"video_id": "V9", "url": "https://y/V9"})

    def broken_save(self):
        raise OSError("disk full")
    monkeypatch.setattr(History, "save", broken_save)
    out = pipeline.run(cfg, date=DATE, publish=True, workdir=tmp_path / "w")
    assert out["published"] and out["video_id"] == "V9"
