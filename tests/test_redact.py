"""Secrets never reach public text; failed runs are counted. All offline."""
from __future__ import annotations

import datetime as dt
import json

from wealthdocs import pipeline, report
from wealthdocs.config import Config
from wealthdocs.history import History
from wealthdocs.redact import hide_paths, mask_values, scrub

SECRET = "dummy-secret-value-for-tests-1234567890"
DATE = dt.date(2027, 1, 2)


def test_mask_values_replaces_configured_secrets_only_when_long_enough(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", SECRET)
    monkeypatch.setenv("PEXELS_API_KEY", "short")
    text = "error for %s and short, see https://en.wikipedia.org/wiki/X?action=raw" % SECRET
    out = mask_values(text)
    assert SECRET not in out and "***" in out and "short" in out
    assert "https://en.wikipedia.org/wiki/X?action=raw" in out  # links stay intact


def test_mask_values_reads_the_config_secrets(monkeypatch):
    monkeypatch.setenv("YOUTUBE_REFRESH_TOKEN", "1//refresh-token-value-123")
    cfg = Config({}, root="/nonexistent")
    assert "refresh-token-value" not in mask_values("x 1//refresh-token-value-123 y", cfg)


def test_scrub_removes_credential_shapes_and_query_strings():
    out = scrub("GET https://x.example/v?key=abc123&part=id failed; access_token=ya29.zzz; Bearer ya29.AAAA-bb; "
                "upload_id=XYZ; refresh_token = 'r-1'; client_secret=s")
    for leaked in ("abc123", "ya29.zzz", "ya29.AAAA", "XYZ", "r-1", "part=id"):
        assert leaked not in out
    assert "https://x.example/v" in out and "access_token=***" in out and "Bearer ***" in out


def test_work_files_and_history_are_masked(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", SECRET)
    pipeline._save(tmp_path, "rejected_topics.json", [{"reason": "failed with " + SECRET}])
    assert SECRET not in (tmp_path / "rejected_topics.json").read_text()
    cfg = Config({}, root=tmp_path)
    h = History.load(cfg)
    h.record(DATE, {"published": False, "reason": "boom " + SECRET})
    h.save()
    assert SECRET not in (tmp_path / "data" / "history.json").read_text()


def test_failure_reasons_are_scrubbed_in_history_and_run_result(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", SECRET)
    cfg = Config({}, root=tmp_path)
    att = [{"slug": "s", "subject": "S", "reason": "GET https://g.example/x?key=%s&a=1 died" % SECRET, "at": "t"}]
    pipeline.record_failure(cfg, DATE, "Token refresh failed: refresh_token=abcdefghijk " + SECRET, att)
    raw = (tmp_path / "data" / "history.json").read_text()
    assert SECRET not in raw and "abcdefghijk" not in raw and "a=1" not in raw
    result = report.build("failed", reason="access_token=zzzzzzzz1 " + SECRET, attempts=att, login_detail="key=" + SECRET)
    report.write(cfg, result)
    assert SECRET not in (tmp_path / "work" / "run-result.json").read_text()
    assert "zzzzzzzz1" not in json.dumps(result)


def test_failed_runs_counts_each_failed_run_once_and_never_on_a_published_day(tmp_path):
    cfg = Config({}, root=tmp_path)
    pipeline.record_failure(cfg, DATE, "one", [])
    assert History.load(cfg).entries[DATE.isoformat()]["failed_runs"] == 1
    pipeline.record_failure(cfg, DATE, "two", [])
    pipeline.record_failure(cfg, DATE, "three", [])
    assert History.load(cfg).entries[DATE.isoformat()]["failed_runs"] == 3
    # an older entry without the key counts as 0
    h = History.load(cfg)
    h.record(DATE + dt.timedelta(days=1), {"published": False, "failed": True, "reason": "old"})
    h.save()
    pipeline.record_failure(cfg, DATE + dt.timedelta(days=1), "new", [])
    assert History.load(cfg).entries[(DATE + dt.timedelta(days=1)).isoformat()]["failed_runs"] == 1
    h = History.load(cfg)
    h.record(DATE + dt.timedelta(days=2), {"published": True, "video_id": "V"})
    h.save()
    pipeline.record_failure(cfg, DATE + dt.timedelta(days=2), "late", [])
    assert "failed_runs" not in History.load(cfg).entries[(DATE + dt.timedelta(days=2)).isoformat()]


def test_hide_paths_shortens_the_project_and_home_folders_and_leaves_links_alone(tmp_path, monkeypatch):
    home = tmp_path / "home" / "somebody"
    root = home / "My Projects" / "channel"
    monkeypatch.setenv("HOME", str(home))
    text = ('video "%s/work/run/video/x.mp4"; cache %s/.cache/piper/en.onnx; '
            "link https://site.example%s/work/x and %s-other/file; name %sX/y") % (root, home, root, root, home)
    out = hide_paths(text, root)
    assert '"./work/run/video/x.mp4"' in out and "~/.cache/piper/en.onnx" in out
    assert "https://site.example%s/work/x" % root in out   # the same letters inside a link are not a path of this machine
    assert "~/My Projects/channel-other/file" in out       # a longer folder name is another folder (still under home)
    assert "%sX/y" % home in out
    assert hide_paths("nothing to hide", root) == "nothing to hide" and hide_paths(None, root) == ""


def test_hide_paths_never_replaces_a_folder_too_short_to_be_safe(monkeypatch):
    monkeypatch.setenv("HOME", "/")
    assert hide_paths("a/b /c d", "/") == "a/b /c d"
    monkeypatch.setenv("HOME", "")
    assert hide_paths("a/b /c d", "") == "a/b /c d"


def test_saved_history_names_no_folder_of_this_machine(tmp_path):
    cfg = Config({}, root=tmp_path)
    h = History.load(cfg)
    video = tmp_path / "work" / "2027-01-02" / "video" / "documentary-x.mp4"
    h.record(DATE, {"published": True, "video": str(video), "url": "https://www.youtube.com/watch?v=abc",
                    "reason": "could not read %s/work/notes.txt" % tmp_path})
    h.save()
    raw = (tmp_path / "data" / "history.json").read_text()
    assert str(tmp_path) not in raw
    entry = History.load(cfg).entries[DATE.isoformat()]
    assert entry["video"] == "./work/2027-01-02/video/documentary-x.mp4"
    assert entry["reason"] == "could not read ./work/notes.txt"
    assert entry["url"] == "https://www.youtube.com/watch?v=abc"
