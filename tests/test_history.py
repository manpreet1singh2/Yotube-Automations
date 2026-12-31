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
