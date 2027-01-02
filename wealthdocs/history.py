"""Publishing history: one JSON file, committed to the repo, entries keyed by ISO date.

Planning is a pure function of the date, so a missed day is never made up later:
- language alternates daily (even day ordinal = en, odd = hi);
- kind alternates every two days, so over any 4-day cycle each language gets both kinds
  (ordinal % 4: 0 = en documentary, 1 = hi documentary, 2 = en opportunity, 3 = hi opportunity).
If the language is fixed, the kind alternates daily instead. Fixed `kind_mode` values win.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import Config
from .redact import hide_paths, mask_values
from .models import KINDS, LANGUAGES

HISTORY_VERSION = 1
FAILED_KEEP_DAYS = 60   # failed (unpublished) day records older than this are dropped on save: bounded growth

log = logging.getLogger("wealthdocs.history")

_CONFLICT = re.compile(r"^(<<<<<<<[^\n]*\n)(.*?)(^=======[^\n]*\n)(.*?)(^>>>>>>>[^\n]*\n?)", re.S | re.M)


def _entries_of(raw) -> Dict[str, Dict[str, Any]]:
    """Valid `date -> entry` pairs from parsed JSON; anything malformed is dropped."""
    if not isinstance(raw, dict):
        return {}
    items = raw.get("entries", {})
    out: Dict[str, Dict[str, Any]] = {}
    if isinstance(items, dict):
        for key, value in items.items():
            try:
                dt.date.fromisoformat(str(key))
            except ValueError:
                continue
            if isinstance(value, dict):
                out[str(key)] = value
    return out


def merge_entries(base: Dict[str, Dict[str, Any]], other: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Union of two histories. A published day always beats an unpublished one; otherwise `other` wins."""
    merged = {k: dict(v) for k, v in base.items()}
    for key, entry in other.items():
        mine = merged.get(key)
        if mine is not None and mine.get("published") is True and entry.get("published") is not True:
            continue
        merged[key] = dict(entry)
    return merged


def parse_history_text(text: str) -> Dict[str, Dict[str, Any]]:
    """Parse history.json text. Understands git merge-conflict markers by merging both sides.

    Raises ValueError when nothing can be recovered.
    """
    text = text.strip()
    if not text:
        return {}
    try:
        return _entries_of(json.loads(text))
    except ValueError:
        pass
    if _CONFLICT.search(text):
        sides = []
        for pick in (2, 4):
            variant = _CONFLICT.sub(lambda m, pick=pick: m.group(pick), text)
            try:
                sides.append(_entries_of(json.loads(variant)))
            except ValueError:
                continue
        if sides:
            merged: Dict[str, Dict[str, Any]] = {}
            for side in sides:
                merged = merge_entries(merged, side)
            return merged
    raise ValueError("history file is not valid JSON")


def _as_date(value) -> dt.date:
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    return dt.date.fromisoformat(str(value)[:10])


class History:
    def __init__(self, path: Path, entries: Optional[Dict[str, Dict[str, Any]]] = None,
                 language_mode: str = "alternate", kind_mode: str = "alternate"):
        self.path = Path(path)
        self.entries: Dict[str, Dict[str, Any]] = entries if entries is not None else {}
        self.language_mode = language_mode
        self.kind_mode = kind_mode

    # ---- persistence -------------------------------------------------------------------------
    @classmethod
    def load(cls, cfg: Config) -> "History":
        path = cfg.data_dir / "history.json"
        entries: Dict[str, Dict[str, Any]] = {}
        if path.exists():
            try:
                entries = parse_history_text(path.read_text(encoding="utf-8"))
            except (ValueError, OSError) as exc:
                # A damaged file must never stop the channel for good. Keep it for the owner and start
                # fresh; the YouTube duplicate-day guard still prevents a second video for the day.
                backup = path.with_name("history.corrupt-%s.json" % dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d%H%M%S"))
                try:
                    os.replace(path, backup)
                except OSError:
                    pass
                log.error("history.json is unreadable (%s); moved to %s and starting empty.", exc, backup.name)
                entries = {}
        return cls(path, entries,
                   language_mode=str(cfg.get("channel.language_mode", "alternate")),
                   kind_mode=str(cfg.get("channel.kind_mode", "alternate")))

    def _prune(self) -> None:
        days = []
        for key in self.entries:
            try:
                days.append(dt.date.fromisoformat(key))
            except ValueError:
                pass
        if not days:
            return
        cutoff = max(days) - dt.timedelta(days=FAILED_KEEP_DAYS)  # relative to the newest record, not the clock
        for key in list(self.entries):
            entry = self.entries[key]
            if entry.get("published") is True:
                continue
            try:
                if dt.date.fromisoformat(key) < cutoff:
                    del self.entries[key]
            except ValueError:
                del self.entries[key]

    def save(self) -> None:
        self._prune()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"version": HISTORY_VERSION,
                   "entries": {k: self.entries[k] for k in sorted(self.entries)}}
        # The file is committed to a public repository: no secret value, no folder or account name of this machine.
        text = hide_paths(mask_values(json.dumps(payload, ensure_ascii=False, indent=2)), self.path.parent.parent) + "\n"
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), prefix=".history-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
            os.replace(tmp, self.path)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise

    # ---- queries -----------------------------------------------------------------------------
    def already_published(self, date) -> bool:
        entry = self.entries.get(_as_date(date).isoformat())
        return bool(entry and entry.get("published") is True)

    def record(self, date, outcome: Dict[str, Any]) -> None:
        key = _as_date(date).isoformat()
        entry = dict(outcome)
        entry["date"] = key
        entry.setdefault("published", False)
        self.entries[key] = entry

    def plan_language(self, date) -> str:
        if self.language_mode in LANGUAGES:
            return self.language_mode
        return "en" if _as_date(date).toordinal() % 2 == 0 else "hi"

    def plan_kind(self, date) -> str:
        if self.kind_mode in KINDS:
            return self.kind_mode
        n = _as_date(date).toordinal()
        step = n % 2 if self.language_mode in LANGUAGES else (n // 2) % 2
        return KINDS[step]

    def recent_subjects(self, days: int, today: Optional[dt.date] = None) -> List[str]:
        """Slugs and subjects of entries from the last `days` days (newest first)."""
        today = _as_date(today) if today else dt.date.today()
        cutoff = today - dt.timedelta(days=int(days))
        out: List[str] = []
        for key in sorted(self.entries, reverse=True):
            try:
                day = dt.date.fromisoformat(key)
            except ValueError:
                continue
            if day < cutoff:
                continue
            entry = self.entries[key]
            for field in ("slug", "subject"):
                value = entry.get(field)
                if value and value not in out:
                    out.append(value)
        return out
