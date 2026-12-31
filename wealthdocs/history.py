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
import os
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import Config
from .models import KINDS, LANGUAGES

HISTORY_VERSION = 1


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
            text = path.read_text(encoding="utf-8").strip()
            if text:
                raw = json.loads(text)
                entries = dict(raw.get("entries", {})) if isinstance(raw, dict) else {}
        return cls(path, entries,
                   language_mode=str(cfg.get("channel.language_mode", "alternate")),
                   kind_mode=str(cfg.get("channel.kind_mode", "alternate")))

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"version": HISTORY_VERSION,
                   "entries": {k: self.entries[k] for k in sorted(self.entries)}}
        text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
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
