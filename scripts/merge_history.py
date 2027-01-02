"""Merge this run's history file into the one currently on main: merge_history.py MINE TARGET.

Standard library plus the repo's own history module. A published day always beats an unpublished record.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from wealthdocs.history import HISTORY_VERSION, merge_entries, parse_history_text  # noqa: E402


def _count(entry) -> int:
    try:
        return max(0, int(entry.get("failed_runs") or 0))
    except (TypeError, ValueError):
        return 0


def merge_files(mine: Path, target: Path) -> None:
    ours = parse_history_text(Path(mine).read_text(encoding="utf-8"))
    theirs = parse_history_text(Path(target).read_text(encoding="utf-8")) if Path(target).exists() else {}
    merged = merge_entries(theirs, ours)
    for key, entry in ours.items():  # two unpublished records of one day: the higher failure count survives
        other = theirs.get(key)
        if other and entry.get("published") is not True and other.get("published") is not True:
            count = max(_count(entry), _count(other))
            if count or "failed_runs" in merged[key]:
                merged[key]["failed_runs"] = count
    payload = {"version": HISTORY_VERSION, "entries": {k: merged[k] for k in sorted(merged)}}
    Path(target).parent.mkdir(parents=True, exist_ok=True)
    Path(target).write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    merge_files(Path(sys.argv[1]), Path(sys.argv[2]))
