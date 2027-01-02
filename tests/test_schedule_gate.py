"""The clock gate for scheduled runs (scripts/ci_mode.py): GitHub starts schedules hours late, so the hourly trigger
asks the real India-time clock and the day's history whether to do anything."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("ci_mode", ROOT / "scripts" / "ci_mode.py")
ci_mode = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ci_mode)

DAY = "2027-01-02"


def gate(tmp_path, now, entry=None, history="ok", **env):
    path = tmp_path / "history.json"
    if history == "ok":
        path.write_text(json.dumps({"version": 1, "entries": {DAY: entry} if entry is not None else {}}))
    elif history == "corrupt":
        path.write_text("{not json <<<<<<<")
    base = {"EVENT_NAME": "schedule", "HAVE_YT_ID": "true", "HAVE_YT_SECRET": "true", "HAVE_YT_TOKEN": "true",
            "NOW": now, "HISTORY_FILE": str(path)}
    base.update(env)
    return ci_mode.decide(base)


def failed(n=1, updated="2027-01-02T10:00:00+00:00"):  # 15:30 India time
    return {"date": DAY, "published": False, "failed": True, "failed_runs": n, "updated": updated}


def test_inside_window_without_history_goes_on(tmp_path):
    out = gate(tmp_path, "2027-01-02T18:00:00+05:30")
    assert out["mode"] == "publish" and out["run"] == "true" and out["last_slot"] == "false" and out["day"] == DAY


def test_window_boundaries(tmp_path):
    assert gate(tmp_path, "2027-01-02T17:29:59+05:30")["mode"] == "skip"
    assert gate(tmp_path, "2027-01-02T17:30:00+05:30")["mode"] == "publish"
    assert gate(tmp_path, "2027-01-02T23:29:59+05:30")["mode"] == "publish"
    out = gate(tmp_path, "2027-01-02T23:30:00+05:30")
    assert out["mode"] == "skip" and "17:30" in out["message"] and "23:30" in out["message"]
    assert gate(tmp_path, "2027-01-02T04:00:00+05:30")["run"] == "false"


def test_utc_timestamp_is_read_as_india_time(tmp_path):
    assert gate(tmp_path, "2027-01-02T12:00:00+00:00")["mode"] == "publish"   # 17:30 India
    assert gate(tmp_path, "2027-01-02T11:59:00+00:00")["mode"] == "skip"
    assert gate(tmp_path, "2027-01-02T12:30:00Z")["mode"] == "publish"


def test_published_today_skips_even_in_window_and_shows_url(tmp_path):
    out = gate(tmp_path, "2027-01-02T19:00:00+05:30", {"date": DAY, "published": True, "url": "https://youtu.be/X"})
    assert out["mode"] == "skip" and out["run"] == "false" and "already published" in out["message"] and "youtu.be/X" in out["message"]
    assert out["login_dead"] == "false" and out["last_slot"] == "false"


def test_published_has_priority_over_window(tmp_path):
    out = gate(tmp_path, "2027-01-02T03:00:00+05:30", {"date": DAY, "published": True})
    assert "already published" in out["message"]


def test_yesterdays_publication_does_not_block_today(tmp_path):
    path = tmp_path / "h.json"
    path.write_text(json.dumps({"entries": {"2027-01-01": {"published": True}}}))
    assert gate(tmp_path, "2027-01-02T19:00:00+05:30", history="none", HISTORY_FILE=str(path))["mode"] == "publish"


def test_attempts_used_up(tmp_path):
    out = gate(tmp_path, "2027-01-02T22:00:00+05:30", failed(3))
    assert out["mode"] == "skip" and "used up" in out["message"] and "Tomorrow" in out["message"]
    assert gate(tmp_path, "2027-01-02T22:00:00+05:30", failed(3), MAX_ATTEMPTS="4")["mode"] == "publish"


def test_gap_after_failure(tmp_path):
    entry = failed(1, "2027-01-02T12:30:00+00:00")  # failed at 18:00 India
    out = gate(tmp_path, "2027-01-02T19:29:00+05:30", entry)
    assert out["mode"] == "skip" and "19:30" in out["message"]
    assert gate(tmp_path, "2027-01-02T19:30:00+05:30", entry)["mode"] == "publish"
    assert gate(tmp_path, "2027-01-02T19:00:00+05:30", entry, MIN_GAP_MINUTES="10")["mode"] == "publish"
    assert gate(tmp_path, "2027-01-02T19:00:00+05:30", failed(1, "garbage"))["mode"] == "publish"


def test_last_chance_by_time(tmp_path):
    assert gate(tmp_path, "2027-01-02T20:29:00+05:30")["last_slot"] == "false"
    assert gate(tmp_path, "2027-01-02T20:30:00+05:30")["last_slot"] == "true"
    assert gate(tmp_path, "2027-01-02T20:30:00+05:30", LAST_CHANCE="21:00")["last_slot"] == "false"


def test_last_chance_by_count_and_outage_goes_on(tmp_path):
    assert gate(tmp_path, "2027-01-02T19:00:00+05:30", failed(1))["last_slot"] == "false"
    out = gate(tmp_path, "2027-01-02T19:00:00+05:30", failed(2, "2027-01-02T01:00:00+00:00"), LOGIN_STATE="temporary")
    assert out["last_slot"] == "true" and out["mode"] == "publish"
    early = gate(tmp_path, "2027-01-02T19:00:00+05:30", LOGIN_STATE="temporary")
    assert early["mode"] == "defer" and early["last_slot"] == "false"


def test_manual_runs_are_never_gated(tmp_path):
    night = "2027-01-02T03:00:00+05:30"
    out = gate(tmp_path, night, {"date": DAY, "published": True}, EVENT_NAME="workflow_dispatch", INPUT_DRY_RUN="false")
    assert out["mode"] == "publish" and out["last_slot"] == "false"
    assert gate(tmp_path, night, failed(3), EVENT_NAME="workflow_dispatch", INPUT_DRY_RUN="false",
                INPUT_USE_RESERVE="true")["last_slot"] == "true"
    assert gate(tmp_path, night, EVENT_NAME="workflow_dispatch", INPUT_DRY_RUN="true")["mode"] == "dry_run"
    assert gate(tmp_path, night, EVENT_NAME="workflow_dispatch", INPUT_PREFLIGHT="true")["mode"] == "preflight"


@pytest.mark.parametrize("history", ["missing", "corrupt"])
def test_missing_or_corrupt_history_counts_as_empty(tmp_path, history):
    out = gate(tmp_path, "2027-01-02T19:00:00+05:30", history=history, **({"HISTORY_FILE": str(tmp_path / "nope.json")} if history == "missing" else {}))
    assert out["mode"] == "publish"


def test_entry_of_wrong_shape_counts_as_empty(tmp_path):
    path = tmp_path / "h.json"
    path.write_text(json.dumps({"entries": {DAY: "oops"}}))
    assert gate(tmp_path, "2027-01-02T19:00:00+05:30", history="none", HISTORY_FILE=str(path))["mode"] == "publish"


def test_day_boundary_india_time(tmp_path):
    # 23:59 India on Jan 2 is still Jan 2 (and outside the window); 00:01 on Jan 3 is a new day with no entry.
    late = gate(tmp_path, "2027-01-02T23:59:00+05:30", {"date": DAY, "published": True})
    assert late["day"] == DAY and "already published" in late["message"]
    early = gate(tmp_path, "2027-01-03T00:01:00+05:30", {"date": DAY, "published": True})
    assert early["day"] == "2027-01-03" and "between" in early["message"]
    # the same instant in UTC: 18:29 UTC Jan 2 is 23:59 India Jan 2; 18:31 UTC is 00:01 Jan 3
    assert gate(tmp_path, "2027-01-02T18:29:00+00:00")["day"] == DAY
    assert gate(tmp_path, "2027-01-02T18:31:00+00:00")["day"] == "2027-01-03"


def test_every_path_writes_every_output(tmp_path):
    cases = [gate(tmp_path, "2027-01-02T03:00:00+05:30"), gate(tmp_path, "2027-01-02T19:00:00+05:30"),
             gate(tmp_path, "2027-01-02T19:00:00+05:30", LOGIN_STATE="dead"),
             gate(tmp_path, "2027-01-02T19:00:00+05:30", HAVE_YT_TOKEN="false"),
             gate(tmp_path, "2027-01-02T19:00:00+05:30", EVENT_NAME="workflow_dispatch", INPUT_DRY_RUN="false", HAVE_YT_TOKEN="false")]
    for out in cases:
        for key in ci_mode.OUTPUT_KEYS:
            assert key in out and isinstance(out[key], str), (out["mode"], key)
        assert out["last_slot"] in ("true", "false") and out["run"] in ("true", "false")


def test_main_skip_is_green_and_writes_summary(monkeypatch, tmp_path):
    out_file, summary = tmp_path / "out", tmp_path / "sum"
    for k, v in {"EVENT_NAME": "schedule", "GITHUB_OUTPUT": str(out_file), "GITHUB_STEP_SUMMARY": str(summary),
                 "NOW": "2027-01-02T03:00:00+05:30", "HISTORY_FILE": str(tmp_path / "none.json")}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(ci_mode, "probe_login", lambda env: pytest.fail("a skipped run must not ask Google"))
    assert ci_mode.main() == 0
    assert "mode=skip" in out_file.read_text() and "run=false" in out_file.read_text() and "between" in summary.read_text()


def test_workflow_reads_only_outputs_ci_mode_writes():
    import re
    text = (ROOT / ".github" / "workflows" / "daily.yml").read_text(encoding="utf-8")
    used = set(re.findall(r"steps\.mode\.outputs\.(\w+)", text))
    assert used and used <= set(ci_mode.OUTPUT_KEYS), used - set(ci_mode.OUTPUT_KEYS)
    for name in ("WINDOW_START", "WINDOW_END", "LAST_CHANCE", "MAX_ATTEMPTS", "MIN_GAP_MINUTES"):
        assert name + ":" in text
