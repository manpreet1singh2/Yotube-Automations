"""Proof that a video really is on YouTube, and the next-day health check of the latest published video.

Both only read (videos.list, 1 quota unit). Neither ever raises into the daily run: a problem is reported in plain
words (job summary, run-result.json and the GitHub issue), and a lookup that could not be made is "unchecked",
never "broken".
"""
from __future__ import annotations

import datetime as dt
import logging
from typing import Any, Dict, List, Optional

from . import youtube

log = logging.getLogger("wealthdocs.proof")

_REJECTIONS = {
    "duplicate": "it is a duplicate of a video that was already uploaded",
    "copyright": "a copyright claim",
    "claim": "a rights claim",
    "inappropriate": "it was judged inappropriate",
    "length": "its length is not allowed",
    "termsOfUse": "it broke the terms of use",
    "trademark": "a trademark claim",
    "uploaderAccountClosed": "the uploader account is closed",
    "uploaderAccountSuspended": "the uploader account is suspended",
}


def _why(reason: str) -> str:
    return _REJECTIONS.get(reason, reason) if reason else "no reason given"


def problems_in(facts: Optional[Dict[str, Any]], requested_privacy: str) -> List[str]:
    """Plain-words problems found in `youtube.video_facts` output. Empty when fine or when nothing is known."""
    if not facts or not facts.get("checked"):
        return []
    if not facts.get("exists"):
        return ["YouTube does not list this video any more: it was removed or never finished uploading."]
    out: List[str] = []
    upload = facts.get("upload_status") or ""
    if upload == "rejected":
        out.append("YouTube rejected the upload (%s)." % _why(facts.get("rejection_reason", "")))
    elif upload == "failed":
        out.append("YouTube could not process the upload (%s)." % _why(facts.get("failure_reason", "")))
    elif upload == "deleted":
        out.append("YouTube shows the video as deleted.")
    if (facts.get("processing_status") or "") in ("failed", "terminated") and upload not in ("rejected", "failed"):
        out.append("YouTube stopped processing the video (%s)." % facts["processing_status"])
    privacy = facts.get("privacy") or ""
    if privacy and requested_privacy and privacy != requested_privacy:
        out.append("YouTube set the video to '%s' although '%s' was requested%s." % (
            privacy, requested_privacy, ", so viewers cannot see it" if privacy == "private" else ""))
    if facts.get("blocked_regions"):
        out.append("The video is blocked in %d countries." % len(facts["blocked_regions"]))
    return out


def summarize(facts: Optional[Dict[str, Any]], requested_privacy: str, now: Optional[dt.datetime] = None) -> Dict[str, Any]:
    """The compact proof stored in history.json, run-result.json and the job summary."""
    facts = facts or {}
    now = now or dt.datetime.now(dt.timezone.utc)
    return {"checked": bool(facts.get("checked")), "exists": bool(facts.get("exists")),
            "privacy": facts.get("privacy", ""), "requested_privacy": requested_privacy,
            "upload_status": facts.get("upload_status", ""), "processing_status": facts.get("processing_status", ""),
            "problems": problems_in(facts, requested_privacy),
            "note": "" if facts.get("checked") else ("could not ask YouTube (%s)" % facts.get("error", "no answer")
                                                      if facts else "not checked"),
            "checked_at": now.replace(microsecond=0).isoformat()}


def latest_published(history) -> Optional[Dict[str, Any]]:
    """Newest history entry that is a published video with a real video id."""
    for key in sorted(history.entries, reverse=True):
        entry = history.entries[key]
        vid = str(entry.get("video_id") or "")
        if entry.get("published") is True and vid and not vid.startswith("MOCK"):
            return entry
    return None


def health_check(cfg, history) -> Dict[str, Any]:
    """Look at the most recent published video: still there, not rejected, not blocked, not made private?

    Returns {"state": "ok"|"problem"|"unchecked"|"none", "video_id", "url", "date", "problems", "detail"}.
    Silent without credentials and in mock mode; never raises; never blocks the run.
    """
    result: Dict[str, Any] = {"state": "unchecked", "video_id": "", "url": "", "date": "", "problems": [], "detail": ""}
    try:
        if cfg.mock or not youtube.has_credentials(cfg):
            result["detail"] = "not checked (no YouTube login in this run)"
            return result
        entry = latest_published(history)
        if not entry:
            result.update(state="none", detail="no published video in history yet")
            return result
        vid = str(entry["video_id"])
        result.update(video_id=vid, url=entry.get("url") or "https://www.youtube.com/watch?v=" + vid,
                      date=str(entry.get("date", "")))
        token = youtube.refresh_access_token(cfg)
        facts = youtube.video_facts(token, vid)
        if not facts.get("checked"):
            result["detail"] = "YouTube could not be asked (%s)" % facts.get("error", "no answer")
            return result
        requested = ((entry.get("proof") or {}).get("requested_privacy")
                     or str(cfg.get("publish.privacy", "public")))
        problems = problems_in(facts, requested)
        if problems:
            result.update(state="problem", problems=problems, detail=" ".join(problems))
        else:
            result.update(state="ok", detail="still online (%s, %s)" % (facts.get("privacy", "?"),
                                                                        facts.get("upload_status") or "status unknown"))
    except Exception as exc:  # noqa: BLE001
        log.warning("Health check skipped (%s)", type(exc).__name__)
        result.update(state="unchecked", detail="not checked (%s)" % type(exc).__name__)
    return result
