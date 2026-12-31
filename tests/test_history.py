from __future__ import annotations

import datetime as dt
import json

from wealthdocs.config import Config
from wealthdocs.history import History


def make_cfg(tmp_path, **channel):
    data = {"channel": {"language_mode": "alternate", "kind_mode": "alternate"}}
    data["channel"].update(channel)
    return Config(data, root=tmp_path)


def test_missing_file_is_empty(tmp_path):
    h = History.load(make_cfg(tmp_path))
    assert h.entries == {}
    assert not h.already_published(dt.date(2026, 1, 1))


def test_four_day_cycle_gives_each_language_both_kinds(tmp_path):
    h = History.load(make_cfg(tmp_path))
    start = dt.date(2026, 3, 1)
    for offset in range(0, 40, 4):
        plans = [(h.plan_language(start + dt.timedelta(days=offset + i)),
                  h.plan_kind(start + dt.timedelta(days=offset + i))) for i in range(4)]
        assert sorted(plans) == [("en", "documentary"), ("en", "opportunity"),
                                 ("hi", "documentary"), ("hi", "opportunity")]
    days = [start + dt.timedelta(days=i) for i in range(30)]
    assert all(h.plan_language(a) != h.plan_language(b) for a, b in zip(days, days[1:]))


def test_deterministic_and_accepts_strings(tmp_path):
    h1, h2 = History.load(make_cfg(tmp_path)), History.load(make_cfg(tmp_path))
    d = dt.date(2027, 7, 9)
    assert (h1.plan_kind(d), h1.plan_language(d)) == (h2.plan_kind(d), h2.plan_language(d))
    assert h1.plan_kind("2027-07-09") == h1.plan_kind(d)


def test_fixed_modes(tmp_path):
    h = History.load(make_cfg(tmp_path, language_mode="hi", kind_mode="documentary"))
    days = [dt.date(2026, 5, 1) + dt.timedelta(days=i) for i in range(8)]
    assert {h.plan_language(d) for d in days} == {"hi"}
    assert {h.plan_kind(d) for d in days} == {"documentary"}
    # fixed language only: kind then alternates daily so both kinds still appear
    h = History.load(make_cfg(tmp_path, language_mode="en"))
    assert {h.plan_kind(d) for d in days} == {"documentary", "opportunity"}
    assert h.plan_kind(days[0]) != h.plan_kind(days[1])
    # fixed kind only: languages still alternate
    h = History.load(make_cfg(tmp_path, kind_mode="opportunity"))
    assert {h.plan_language(d) for d in days} == {"en", "hi"}


def test_record_save_load_roundtrip(tmp_path):
    cfg = make_cfg(tmp_path)
    h = History.load(cfg)
    d = dt.date(2026, 12, 31)
    h.record(d, {"slug": "documentary-warren-buffett", "subject": "Warren Buffett", "published": False})
    assert not h.already_published(d)
    h.record(d, {"slug": "documentary-warren-buffett", "subject": "Warren Buffett", "published": True, "url": "u"})
    h.record(dt.date(2026, 12, 30), {"slug": "opportunity-solar", "subject": "Solar"})
    h.save()
    raw = json.loads((tmp_path / "data" / "history.json").read_text(encoding="utf-8"))
    assert list(raw["entries"]) == ["2026-12-30", "2026-12-31"]  # sorted, keyed by ISO date
    h2 = History.load(cfg)
    assert h2.already_published(d) and h2.already_published("2026-12-31")
    assert not h2.already_published(dt.date(2026, 12, 30))  # recorded without published=true
    assert h2.entries["2026-12-30"]["published"] is False


def test_recent_subjects_window(tmp_path):
    h = History.load(make_cfg(tmp_path))
    h.record(dt.date(2026, 12, 30), {"slug": "documentary-a", "subject": "A", "published": True})
    h.record(dt.date(2026, 6, 1), {"slug": "opportunity-old", "subject": "Old theme", "published": True})
    today = dt.date(2026, 12, 31)
    recent = h.recent_subjects(30, today=today)
    assert "documentary-a" in recent and "A" in recent and "Old theme" not in recent
    both = h.recent_subjects(365, today=today)
    assert "opportunity-old" in both and "Old theme" in both
    assert h.recent_subjects(365) is not None  # default today works


def test_committed_history_file_is_valid():
    from wealthdocs.config import ROOT
    raw = json.loads((ROOT / "data" / "history.json").read_text(encoding="utf-8"))
    assert raw["version"] == 1 and isinstance(raw["entries"], dict)


def test_corrupt_file_does_not_stop_the_channel(tmp_path):
    cfg = make_cfg(tmp_path)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "history.json").write_text("{ not json", encoding="utf-8")
    h = History.load(cfg)
    assert h.entries == {}
    assert list((tmp_path / "data").glob("history.corrupt-*.json"))  # kept for the owner
    h.record(dt.date(2026, 12, 31), {"published": True})
    h.save()
    assert History.load(cfg).already_published("2026-12-31")


def test_merge_conflict_markers_are_merged_not_fatal(tmp_path):
    cfg = make_cfg(tmp_path)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "history.json").write_text(
        '{\n"version": 1,\n"entries": {\n<<<<<<< HEAD\n"2026-12-30": {"published": true, "slug": "a"}\n=======\n'
        '"2026-12-30": {"published": false, "failed": true}\n>>>>>>> origin/main\n}\n}\n', encoding="utf-8")
    h = History.load(cfg)
    assert h.already_published("2026-12-30")  # a published day always survives


def test_merge_entries_published_wins_and_junk_dropped():
    from wealthdocs.history import merge_entries, parse_history_text
    merged = merge_entries({"2026-01-01": {"published": True}}, {"2026-01-01": {"published": False}, "2026-01-02": {"published": False}})
    assert merged["2026-01-01"]["published"] is True and "2026-01-02" in merged
    assert parse_history_text('{"entries": {"bad": {}, "2026-01-03": 5, "2026-01-04": {"published": true}}}').keys() == {"2026-01-04"}


def test_old_failed_days_are_pruned_published_kept(tmp_path):
    cfg = make_cfg(tmp_path)
    h = History.load(cfg)
    h.record("2026-01-01", {"published": False, "failed": True})
    h.record("2026-01-02", {"published": True})
    h.record("2026-12-31", {"published": False})
    h.save()
    assert set(History.load(cfg).entries) == {"2026-01-02", "2026-12-31"}


def test_merge_history_script(tmp_path):
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("merge_history", Path(__file__).resolve().parent.parent / "scripts" / "merge_history.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mine, theirs = tmp_path / "mine.json", tmp_path / "theirs.json"
    mine.write_text(json.dumps({"entries": {"2026-12-31": {"published": True, "video_id": "V"}}}))
    theirs.write_text(json.dumps({"entries": {"2026-12-30": {"published": True}, "2026-12-31": {"published": False}}}))
    mod.merge_files(mine, theirs)
    merged = json.loads(theirs.read_text())["entries"]
    assert merged["2026-12-31"]["video_id"] == "V" and merged["2026-12-30"]["published"] is True
