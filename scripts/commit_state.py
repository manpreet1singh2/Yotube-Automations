#!/usr/bin/env python3
"""Commit this run's state (data/history.json and data/reserve/) to main without ever rebasing.

Why not a plain pull/rebase: a conflict in a JSON file would wedge every later attempt. Instead, each attempt starts
from the newest main (`git reset --hard`), merges this run's history entries into main's file (a published day always
wins, see merge_history.py) and re-applies this run's reserve changes:
  * files this run ADDED (present now, not in the checked-out commit) are copied back;
  * files this run REMOVED (in the checked-out commit, gone now: used, expired or stale reserves) are deleted again,
    so the hard reset cannot bring a used reserve back to life;
  * reserve files nobody touched are left exactly as main has them, so nothing is lost.
Environment: REMOTE (default origin), BRANCH (default main), COMMIT_RETRY_SLEEP (seconds per attempt, default 5).
Exit code 1 only if every attempt to push failed.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import List, Set

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from merge_history import merge_files  # noqa: E402

HISTORY = "data/history.json"
RESERVE = "data/reserve"


def git(root: Path, *args: str, check: bool = True) -> str:
    done = subprocess.run(["git", *args], cwd=str(root), capture_output=True, text=True)
    if check and done.returncode != 0:
        raise RuntimeError("git %s: %s" % (" ".join(args[:2]), (done.stderr or done.stdout).strip()[:300]))
    return done.stdout


def _files(folder: Path) -> Set[str]:
    return {p.name for p in folder.glob("*.json")} if folder.is_dir() else set()


def _known_paths(root: Path) -> List[str]:
    """State paths git can be given: `git add` dies on a pathspec that is neither on disk nor tracked (an empty or
    never-created data/reserve), so only pass paths that exist in the working tree or the index."""
    found = []
    for path in (HISTORY, RESERVE):
        if (root / path).exists() or git(root, "ls-files", "--", path).strip():
            found.append(path)
    return found


def save(root: Path, remote: str = "origin", branch: str = "main", attempts: int = 6, pause: float = 5.0) -> int:
    root = Path(root)
    if not git(root, "status", "--porcelain", "--", HISTORY, RESERVE).strip():
        print("History and reserve unchanged.")
        return 0
    git(root, "config", "user.name", "github-actions[bot]")
    git(root, "config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com")

    keep = Path(tempfile.mkdtemp(prefix="state-"))
    try:
        mine_history = keep / "history.json"
        have_history = (root / HISTORY).exists()
        if have_history:
            shutil.copy2(root / HISTORY, mine_history)
        mine_reserve = keep / "reserve"
        if (root / RESERVE).is_dir():
            shutil.copytree(root / RESERVE, mine_reserve)
        mine = _files(mine_reserve)
        before = {Path(p).name for p in git(root, "ls-tree", "-r", "--name-only", "HEAD", "--", RESERVE).splitlines()
                  if p.endswith(".json")}
        removed: Set[str] = before - mine
        added: List[str] = sorted(mine - before)

        for attempt in range(1, attempts + 1):
            try:
                git(root, "fetch", remote, branch)
                git(root, "reset", "--hard", "FETCH_HEAD")
                if have_history:
                    merge_files(mine_history, root / HISTORY)
                folder = root / RESERVE
                for name in removed:
                    try:
                        (folder / name).unlink()
                    except OSError:
                        pass
                for name in added:
                    folder.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(mine_reserve / name, folder / name)
                for leftover in (folder.glob(".reserve-*.tmp") if folder.is_dir() else []):
                    try:  # half-written file of a killed step: never commit it
                        leftover.unlink()
                    except OSError:
                        pass
                paths = _known_paths(root)
                if paths:
                    git(root, "add", "-A", "--", *paths)
                if not git(root, "diff", "--cached", "--name-only").strip():
                    print("History and reserve already up to date on %s." % branch)
                    return 0
                git(root, "commit", "-q", "-m", "Update publish history [skip ci]")
                git(root, "push", remote, "HEAD:" + branch)
                print("Saved to %s (attempt %d)." % (branch, attempt))
                return 0
            except RuntimeError as exc:
                print("Attempt %d failed: %s" % (attempt, exc), file=sys.stderr)
                time.sleep(pause * attempt)
    finally:
        shutil.rmtree(keep, ignore_errors=True)
    print("Could not push history. If a video was published, the next run finds it on YouTube and repairs the "
          "record.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(save(Path.cwd(), os.environ.get("REMOTE", "origin"), os.environ.get("BRANCH", "main"),
                  pause=float(os.environ.get("COMMIT_RETRY_SLEEP", "5"))))
