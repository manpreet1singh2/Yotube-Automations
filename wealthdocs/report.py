"""What the owner sees after a run: work/run-result.json and the GitHub job summary."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import List, Optional

from .config import Config
from .redact import mask_values, scrub


def _checks_table(workdir: Optional[Path]) -> str:
    if not workdir:
        return ""
    qa = Path(workdir) / "qa.json"
    if not qa.exists():
        return ""
    try:
        checks = json.loads(qa.read_text(encoding="utf-8"))
    except ValueError:
        return ""
    if isinstance(checks, dict):
        checks = checks.get("checks", [])
    rows = ["| Check | Result | Detail |", "|---|---|---|"]
    for c in checks:
        res = "pass" if c.get("passed") else ("FAIL" if c.get("blocking", True) else "warning")
        rows.append("| %s | %s | %s |" % (c.get("name", ""), res, str(c.get("detail", "")).replace("|", "/")[:200]))
    return "\n".join(rows)


def alerts_of(outcome: Optional[dict], health: Optional[dict]) -> List[str]:
    """Things the owner must hear about although the day itself may count as published (plain words)."""
    out: List[str] = []
    proof = (outcome or {}).get("proof") or {}
    for problem in proof.get("problems") or []:
        out.append("Today's video (%s): %s" % ((outcome or {}).get("url") or "upload", problem))
    h = health or {}
    for problem in h.get("problems") or []:
        out.append("The latest published video (%s, %s): %s" % (h.get("date", ""), h.get("url", ""), problem))
    return out


def build(status: str, outcome: Optional[dict] = None, reason: str = "", attempts: Optional[List[dict]] = None,
          workdir: Optional[Path] = None, date: str = "", health: Optional[dict] = None,
          login_dead: bool = False, login_detail: str = "") -> dict:
    outcome = outcome or {}
    attempts = [dict(a, reason=scrub(str(a.get("reason", "")))) if isinstance(a, dict) else a for a in (attempts or [])]
    return {
        "status": status,  # published | reconciled | dry_run | failed | already_published
        "date": outcome.get("date") or date,
        "subject": outcome.get("subject", ""),
        "language": outcome.get("language", ""),
        "kind": outcome.get("kind", ""),
        "title": outcome.get("title", ""),
        "duration": outcome.get("duration", 0),
        "url": outcome.get("url", ""),
        "reason": scrub(reason),
        "attempts": attempts,
        "workdir": str(workdir) if workdir else "",
        "video_id": outcome.get("video_id", ""),
        "from_reserve": bool(outcome.get("from_reserve")),
        "proof": outcome.get("proof") or {},
        "health": health or {},
        "alerts": alerts_of(outcome, health),
        "login_dead": bool(login_dead),
        "login_detail": scrub(login_detail),
    }


def markdown(result: dict) -> str:
    st = result["status"]
    heading = {"published": "Video published", "reconciled": "Today's video was already on YouTube (history repaired)",
               "dry_run": "Dry run finished (nothing uploaded)", "already_published": "Nothing to do: today's video is already published",
               "failed": "No video today"}.get(st, st)
    lines = ["## " + heading, ""]
    if result.get("date"):
        lines.append("- Date: %s" % result["date"])
    if result.get("subject"):
        lines.append("- Subject: %s" % result["subject"])
    if result.get("title"):
        lines.append("- Title: %s" % result["title"])
    if result.get("language"):
        lines.append("- Language: %s, kind: %s" % (result["language"], result.get("kind", "")))
    if result.get("duration"):
        m, s = divmod(int(result["duration"]), 60)
        lines.append("- Length: %d:%02d" % (m, s))
    if result.get("url"):
        lines.append("- Video: %s" % result["url"])
    if result.get("from_reserve"):
        lines.append("- Made from a stored reserve script (no new script could be written today)")
    proof = result.get("proof") or {}
    if proof:
        if proof.get("checked"):
            lines.append("- YouTube confirms: privacy %s (requested %s), upload status %s, processing %s" % (
                proof.get("privacy") or "?", proof.get("requested_privacy") or "?",
                proof.get("upload_status") or "?", proof.get("processing_status") or "?"))
        else:
            lines.append("- YouTube confirmation: not available (%s)" % (proof.get("note") or "unknown"))
    if result.get("reason"):
        lines += ["", "**Reason:** " + result["reason"]]
    if result.get("login_dead"):
        lines += ["", "**The YouTube login no longer works.** " + (result.get("login_detail") or "")
                  + " A GitHub issue explains how to fix it."]
    health = result.get("health") or {}
    if health.get("state") == "ok":
        lines += ["", "Health check of the previous video (%s): %s" % (health.get("date", ""), health.get("detail", ""))]
    elif health.get("state") == "problem":
        lines += ["", "**Health check of the previous video (%s) found a problem:** %s" % (
            health.get("date", ""), health.get("detail", ""))]
    if result.get("alerts"):
        lines += ["", "### Needs your attention", ""] + ["- " + a for a in result["alerts"]]
    if result.get("attempts"):
        lines += ["", "### Subjects tried", ""]
        for a in result["attempts"]:
            lines.append("- %s: %s" % (a.get("subject") or "(selection)", a.get("reason", "")))
    table = _checks_table(Path(result["workdir"])) if result.get("workdir") else ""
    if table:
        lines += ["", "### Quality checks", "", table]
    return "\n".join(lines) + "\n"


def write(cfg: Config, result: dict) -> None:
    """Write work/run-result.json and append to $GITHUB_STEP_SUMMARY. Never raises."""
    try:
        out = Path(cfg.root) / "work" / "run-result.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(mask_values(json.dumps(result, ensure_ascii=False, indent=2)), encoding="utf-8")
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            with open(summary, "a", encoding="utf-8") as fh:
                fh.write(mask_values(markdown(result)) + "\n")
    except Exception:  # noqa: BLE001
        pass
