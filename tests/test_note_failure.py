"""`python -m wealthdocs note-failure`: a publishing run that was killed before it wrote a result still counts as a
failed attempt, so the scheduler's attempt counter and pause keep working."""
import datetime as dt
import json
from pathlib import Path
from types import SimpleNamespace

import yaml

from wealthdocs import __main__ as cli
from wealthdocs.config import Config
from wealthdocs.history import History

ROOT = Path(__file__).resolve().parent.parent
DAY = dt.date(2027, 1, 4)


def make_cfg(tmp_path) -> Config:
    return Config({"channel": {"timezone": "Asia/Kolkata"}}, root=tmp_path)


def note(cfg, reason="killed by the time limit"):
    return cli._note_failure(SimpleNamespace(date=DAY.isoformat(), reason=reason), cfg)


def entry(cfg):
    return History.load(cfg).entries.get(DAY.isoformat()) or {}


def test_killed_run_is_counted_and_gets_a_result_file(tmp_path, monkeypatch):
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    cfg = make_cfg(tmp_path)
    assert note(cfg) == 0
    e = entry(cfg)
    assert e["published"] is False and e["failed"] is True and e["failed_runs"] == 1 and e["updated"]
    assert "time limit" in e["reason"]
    result = json.loads((tmp_path / "work" / "run-result.json").read_text(encoding="utf-8"))
    assert result["status"] == "failed" and "time limit" in result["reason"]


def test_second_killed_run_counts_again(tmp_path, monkeypatch):
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    cfg = make_cfg(tmp_path)
    note(cfg)
    (tmp_path / "work" / "run-result.json").unlink()  # a new run starts with an empty work folder
    note(cfg)
    assert entry(cfg)["failed_runs"] == 2


def test_nothing_is_noted_when_the_run_wrote_its_own_result(tmp_path):
    cfg = make_cfg(tmp_path)
    (tmp_path / "work").mkdir()
    (tmp_path / "work" / "run-result.json").write_text('{"status": "failed", "reason": "own"}', encoding="utf-8")
    assert note(cfg) == 0
    assert entry(cfg) == {}


def test_a_published_day_is_never_touched(tmp_path):
    cfg = make_cfg(tmp_path)
    h = History.load(cfg)
    h.record(DAY, {"date": DAY.isoformat(), "published": True, "video_id": "V1", "slug": "s", "subject": "S"})
    h.save()
    assert note(cfg) == 0
    assert entry(cfg)["published"] is True and "failed_runs" not in entry(cfg)
    assert not (tmp_path / "work" / "run-result.json").exists()


def test_it_never_fails_the_job(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    monkeypatch.setattr(cli.pipeline, "record_failure", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("disk")))
    assert note(cfg) == 0


def test_workflow_notes_a_killed_run_before_history_is_saved():
    steps = yaml.safe_load((ROOT / ".github" / "workflows" / "daily.yml").read_text(encoding="utf-8"))["jobs"]["make-video"]["steps"]
    names = [s.get("name", "") for s in steps]
    video, noted, saved = (names.index(n) for n in ("Make and publish today's video",
                                                    "Note a run that stopped without a result",
                                                    "Save history and spare scripts to main"))
    assert video < noted < saved
    step = steps[noted]
    assert "failure()" in step["if"] and "'publish'" in step["if"] and step["continue-on-error"] is True
    assert "note-failure" in step["run"] and step["env"]["DAY"] == "${{ steps.mode.outputs.day }}"
    assert steps[video]["timeout-minutes"] < yaml.safe_load(
        (ROOT / ".github" / "workflows" / "daily.yml").read_text(encoding="utf-8"))["jobs"]["make-video"]["timeout-minutes"]
