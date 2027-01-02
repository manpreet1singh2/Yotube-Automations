"""Upload a finished video to YouTube with plain `requests` (no Google client library).

Steps: refresh token -> access token, duplicate-day guard, resumable upload (videos.insert),
then best-effort thumbnail and captions, then a short wait for processing.
Secrets are read through cfg.secret and never put in logs or exception messages.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import time
import uuid
from typing import Any, Dict, Optional
from zoneinfo import ZoneInfo

import requests

from .metadata import MARKER

log = logging.getLogger("wealthdocs.youtube")

TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/youtube/v3"
UPLOAD_API = "https://www.googleapis.com/upload/youtube/v3"
USER_AGENT = "wealthdocs/1.0 (YouTube documentary bot)"
CHUNK = 8 * 1024 * 1024  # must be a multiple of 256 KiB
TIMEOUT = 60
MAX_RETRIES = 8


LAST_SCOPE = ""  # scopes Google reported on the latest token refresh (preflight uses it)


def can_upload(scope: str) -> bool:
    """True when a granted-scope string allows videos.insert (youtube.upload or the full youtube scope)."""
    for item in (scope or "").split():
        if item.endswith("/auth/youtube.upload") or item.endswith("/auth/youtube"):
            return True
    return False


# Google answers that mean "the owner must sign in again". Anything else (odd 400/401 bodies, outages) is retried and
# ends as a plain UploadError. Keep equal to DEAD_CODES in scripts/ci_mode.py (a test compares them).
LOGIN_DEAD_CODES = ("invalid_grant", "invalid_client", "unauthorized_client", "deleted_client", "disabled_client",
                    "invalid_scope")


class UploadError(RuntimeError):
    """Upload failed. Messages never contain secrets."""


class LoginDead(UploadError):
    """Google rejected the stored login (expired or revoked refresh token, or client id/secret/token that do not
    belong together). Retrying cannot help: the owner must sign in again. `code` is Google's error code."""

    def __init__(self, message: str, code: str = ""):
        super().__init__(message)
        self.code = code


class AlreadyUploaded(UploadError):
    """This tool already published today's video (found on the channel itself)."""

    def __init__(self, message: str, video_id: str = "", title: str = ""):
        super().__init__(message)
        self.video_id = video_id
        self.title = title


def _sleep(seconds: float) -> None:  # separate function so tests can skip waiting
    time.sleep(seconds)


def _request(method: str, url: str, **kwargs) -> requests.Response:
    headers = dict(kwargs.pop("headers", {}) or {})
    headers.setdefault("User-Agent", USER_AGENT)
    kwargs.setdefault("timeout", TIMEOUT)
    return requests.request(method, url, headers=headers, **kwargs)


def _error_reason(resp) -> str:
    """Short, secret-free description of an API error response."""
    try:
        err = resp.json().get("error")
        if isinstance(err, dict):
            reasons = ",".join(str(e.get("reason", "")) for e in err.get("errors", []) if isinstance(e, dict))
            return f"{err.get('code', resp.status_code)} {err.get('status', '')} {reasons}".strip()
        if err:
            return f"{resp.status_code} {err}"
    except Exception:
        pass
    return str(resp.status_code)


def _error_code(resp) -> str:
    """Google's OAuth `error` string (for example invalid_grant), or ''."""
    try:
        err = resp.json().get("error")
        return err if isinstance(err, str) else ""
    except Exception:  # noqa: BLE001
        return ""


def refresh_access_token(cfg) -> str:
    cid = cfg.secret("YOUTUBE_CLIENT_ID")
    csec = cfg.secret("YOUTUBE_CLIENT_SECRET")
    rtok = cfg.secret("YOUTUBE_REFRESH_TOKEN")
    missing = [n for n, v in (("YOUTUBE_CLIENT_ID", cid), ("YOUTUBE_CLIENT_SECRET", csec),
                              ("YOUTUBE_REFRESH_TOKEN", rtok)) if not v]
    if missing:
        raise UploadError("Missing GitHub Secrets: " + ", ".join(missing))
    last = "no response"
    for attempt in range(4):
        try:
            resp = _request("POST", TOKEN_URL, data={
                "client_id": cid, "client_secret": csec,
                "refresh_token": rtok, "grant_type": "refresh_token"})
        except requests.RequestException as exc:
            last = type(exc).__name__
            _sleep(2 ** attempt)
            continue
        if resp.status_code == 200:
            body = resp.json()
            token = body.get("access_token")
            if token:
                global LAST_SCOPE
                LAST_SCOPE = str(body.get("scope") or "")
                if LAST_SCOPE and not can_upload(LAST_SCOPE):
                    raise LoginDead("The login works but does not allow uploading videos (missing the "
                                    "youtube.upload permission). Sign in again with scripts/youtube_auth.py "
                                    "and accept every box.", "insufficient_scope")
                return token
            raise UploadError("Google returned no access token.")
        reason = _error_reason(resp)
        if resp.status_code in (400, 401) and _error_code(resp) in LOGIN_DEAD_CODES:
            hint = ("The refresh token was rejected. If the OAuth app is in 'Testing' status the token "
                    "expires after 7 days; publish the app ('In production') and run "
                    "scripts/youtube_auth.py again. See docs/SETUP.md.")
            raise LoginDead(f"Token refresh failed ({reason}). {hint}", _error_code(resp))
        last = reason
        _sleep(2 ** attempt)
    raise UploadError(f"Token refresh failed ({last}).")


def login_state(cfg) -> tuple:
    """(state, detail): state is "ok", "dead" (owner must sign in again), "temporary" (Google outage or network;
    try again later) or "missing" (secrets not set). One token refresh; never raises; detail has no secrets."""
    if not has_credentials(cfg):
        return "missing", "YouTube secrets missing"
    try:
        refresh_access_token(cfg)
    except LoginDead as exc:
        return "dead", "%s (%s)" % (exc.code or "rejected", str(exc)[:160])
    except UploadError as exc:
        return "temporary", str(exc)[:200]
    except Exception as exc:  # noqa: BLE001
        return "temporary", type(exc).__name__
    return "ok", "login works"


def _auth(token: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _channel_day(cfg, when: dt.datetime) -> dt.date:
    return when.astimezone(ZoneInfo(cfg.get("channel.timezone", "Asia/Kolkata"))).date()


def _parse_time(value: str) -> Optional[dt.datetime]:
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.timezone.utc)


def todays_upload(cfg, token: str, now: Optional[dt.datetime] = None) -> Optional[Dict[str, str]]:
    """The video this tool already uploaded today (channel timezone), as {"video_id","title"}, else None.

    Independent of data/history.json: asks YouTube for the channel's latest uploads.
    Costs 2 quota units (channels.list + playlistItems.list).
    """
    now = now or dt.datetime.now(dt.timezone.utc)
    today = _channel_day(cfg, now)
    resp = _request("GET", f"{API}/channels", headers=_auth(token),
                    params={"part": "contentDetails", "mine": "true"})
    if resp.status_code != 200:
        raise UploadError(f"Could not read the channel ({_error_reason(resp)}); not uploading to be safe.")
    items = resp.json().get("items") or []
    if not items:
        raise UploadError("No YouTube channel found for this Google account; not uploading.")
    uploads = items[0]["contentDetails"]["relatedPlaylists"]["uploads"]
    resp = _request("GET", f"{API}/playlistItems", headers=_auth(token),
                    params={"part": "snippet", "playlistId": uploads, "maxResults": 15})
    if resp.status_code != 200:
        raise UploadError(f"Could not list recent uploads ({_error_reason(resp)}); not uploading to be safe.")
    for item in resp.json().get("items", []):
        snip = item.get("snippet", {})
        if MARKER not in (snip.get("description") or ""):
            continue
        published = _parse_time(snip.get("publishedAt", ""))
        if published and _channel_day(cfg, published) == today:
            return {"video_id": (snip.get("resourceId") or {}).get("videoId") or "unknown",
                    "title": snip.get("title") or ""}
    return None


def already_uploaded_today(cfg, token: str, now: Optional[dt.datetime] = None) -> Optional[str]:
    found = todays_upload(cfg, token, now)
    return found["video_id"] if found else None


def has_credentials(cfg) -> bool:
    return all(cfg.secret(n) for n in ("YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN"))


def find_todays_upload(cfg) -> Optional[Dict[str, str]]:
    """Reconciliation lookup. None when mock mode, no credentials, or nothing uploaded today."""
    if cfg.mock or not has_credentials(cfg):
        return None
    found = todays_upload(cfg, refresh_access_token(cfg))
    if found:
        found["url"] = "https://www.youtube.com/watch?v=" + found["video_id"]
    return found


def channel_info(cfg) -> Dict[str, str]:
    """{"title","id"} of the channel the refresh token belongs to (1 quota unit)."""
    token = refresh_access_token(cfg)
    resp = _request("GET", f"{API}/channels", headers=_auth(token), params={"part": "snippet", "mine": "true"})
    if resp.status_code != 200:
        raise UploadError(f"Could not read the channel ({_error_reason(resp)}).")
    items = resp.json().get("items") or []
    if not items:
        raise UploadError("The Google account has no YouTube channel.")
    return {"title": items[0].get("snippet", {}).get("title", ""), "id": items[0].get("id", "")}


def _video_body(meta: Dict[str, Any]) -> Dict[str, Any]:
    snippet = {
        "title": meta["title"],
        "description": meta["description"],
        "tags": meta.get("tags", []),
        "categoryId": str(meta.get("category_id", "27")),
        "defaultLanguage": meta.get("language", "en"),
        "defaultAudioLanguage": meta.get("language", "en"),
    }
    status = {
        "privacyStatus": meta.get("privacy", "public"),
        "selfDeclaredMadeForKids": bool(meta.get("made_for_kids", False)),
        "containsSyntheticMedia": bool(meta.get("contains_synthetic_media", True)),
        "embeddable": True,
        "license": "youtube",
    }
    return {"snippet": snippet, "status": status}


def _start_session(token: str, meta: Dict[str, Any], size: int) -> str:
    headers = _auth(token)
    headers.update({
        "Content-Type": "application/json; charset=UTF-8",
        "X-Upload-Content-Length": str(size),
        "X-Upload-Content-Type": "video/mp4",
    })
    for attempt in range(4):
        try:
            resp = _request("POST", f"{UPLOAD_API}/videos", headers=headers,
                            params={"uploadType": "resumable", "part": "snippet,status"},
                            data=json.dumps(_video_body(meta)).encode("utf-8"))
        except requests.RequestException as exc:
            log.warning("Could not start upload session (%s); retrying", type(exc).__name__)
            _sleep(2 ** attempt)
            continue
        if resp.status_code == 200 and resp.headers.get("Location"):
            return resp.headers["Location"]
        if resp.status_code >= 500:
            _sleep(2 ** attempt)
            continue
        raise UploadError(f"YouTube refused the upload ({_error_reason(resp)}).")
    raise UploadError("Could not start the upload session.")


def _next_offset(session: str, size: int) -> Optional[int]:
    """Ask YouTube how many bytes it has. Returns the offset, or None if the upload is already complete."""
    resp = _request("PUT", session, headers={"Content-Range": f"bytes */{size}", "Content-Length": "0"})
    if resp.status_code in (200, 201):
        return None
    if resp.status_code == 308:
        rng = resp.headers.get("Range", "")
        if rng.startswith("bytes=0-"):
            return int(rng.split("-")[1]) + 1
        return 0
    raise UploadError(f"Could not resume the upload ({_error_reason(resp)}).")


def _resumable_upload(token: str, meta: Dict[str, Any], path: str) -> Dict[str, Any]:
    size = os.path.getsize(path)
    if size <= 0:
        raise UploadError("The video file is empty.")
    session = _start_session(token, meta, size)
    offset = 0
    failures = 0
    with open(path, "rb") as fh:
        while True:
            fh.seek(offset)
            data = fh.read(CHUNK)
            end = offset + len(data) - 1
            headers = {"Content-Range": f"bytes {offset}-{end}/{size}", "Content-Type": "video/mp4"}
            try:
                resp = _request("PUT", session, headers=headers, data=data, timeout=300)
                status = resp.status_code
            except requests.RequestException as exc:
                log.warning("Upload chunk failed (%s); will resume", type(exc).__name__)
                resp, status = None, 0
            if status in (200, 201):
                return resp.json()
            if status == 308:
                rng = resp.headers.get("Range", "")
                offset = int(rng.split("-")[1]) + 1 if rng.startswith("bytes=0-") else 0
                failures = 0
                continue
            if status == 0 or status >= 500:
                failures += 1
                if failures > MAX_RETRIES:
                    raise UploadError("Upload kept failing; giving up (nothing was published).")
                _sleep(min(2 ** failures, 60))
                try:
                    resumed = _next_offset(session, size)
                except (requests.RequestException, UploadError) as exc:
                    log.warning("Resume check failed (%s)", type(exc).__name__)
                    continue
                if resumed is None:
                    # Finished on YouTube's side but we missed the reply: look it up by guard.
                    raise UploadError("Upload finished but the reply was lost; check the channel before retrying.")
                offset = resumed
                continue
            raise UploadError(f"Upload failed ({_error_reason(resp)}).")


def _set_thumbnail(token: str, video_id: str, path: str) -> None:
    with open(path, "rb") as fh:
        data = fh.read()
    resp = _request("POST", f"{UPLOAD_API}/thumbnails/set", headers={**_auth(token), "Content-Type": "image/jpeg"},
                    params={"videoId": video_id, "uploadType": "media"}, data=data)
    if resp.status_code != 200:
        raise UploadError(f"thumbnails.set failed ({_error_reason(resp)})")


def _insert_captions(token: str, video_id: str, path: str, language: str, title: str) -> None:
    with open(path, "rb") as fh:
        srt = fh.read()
    boundary = "wd" + uuid.uuid4().hex
    snippet = json.dumps({"snippet": {"videoId": video_id, "language": language,
                                      "name": {"hi": "Hindi"}.get(language, "English"), "isDraft": False}})
    body = (
        f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{snippet}\r\n"
        f"--{boundary}\r\nContent-Type: application/octet-stream\r\n\r\n"
    ).encode("utf-8") + srt + f"\r\n--{boundary}--\r\n".encode("utf-8")
    resp = _request("POST", f"{UPLOAD_API}/captions", headers={
        **_auth(token), "Content-Type": f"multipart/related; boundary={boundary}"},
        params={"part": "snippet", "uploadType": "multipart"}, data=body)
    if resp.status_code != 200:
        raise UploadError(f"captions.insert failed ({_error_reason(resp)})")


def _wait_processing(token: str, video_id: str, polls: int = 6, delay: float = 10.0) -> str:
    state = "unknown"
    for _ in range(polls):
        try:
            resp = _request("GET", f"{API}/videos", headers=_auth(token),
                            params={"part": "status,processingDetails", "id": video_id})
            items = resp.json().get("items", []) if resp.status_code == 200 else []
            if items:
                state = items[0].get("status", {}).get("uploadStatus", "unknown")
                proc = items[0].get("processingDetails", {}).get("processingStatus", "")
                if state in ("failed", "rejected"):
                    log.error("YouTube reports the upload as %s: %s", state,
                              items[0].get("status", {}).get("failureReason")
                              or items[0].get("status", {}).get("rejectionReason", ""))
                    return state
                if proc in ("succeeded", "failed", "terminated"):
                    return proc
        except (requests.RequestException, ValueError) as exc:
            log.warning("Status check failed (%s)", type(exc).__name__)
        _sleep(delay)
    return state


def video_facts(token: str, video_id: str) -> Dict[str, Any]:
    """What YouTube says about one video (videos.list, 1 quota unit). Never raises.

    {"checked": bool, "exists": bool, "privacy", "upload_status", "processing_status", "failure_reason",
     "rejection_reason", "blocked_regions", "error"}. checked=False means the API could not be asked (outage,
    network): nothing is known, which is not the same as "the video is gone" (exists=False with checked=True).
    """
    facts: Dict[str, Any] = {"checked": False, "exists": False, "privacy": "", "upload_status": "",
                             "processing_status": "", "failure_reason": "", "rejection_reason": "",
                             "blocked_regions": [], "error": ""}
    try:
        resp = _request("GET", f"{API}/videos", headers=_auth(token),
                        params={"part": "status,processingDetails,contentDetails", "id": video_id})
    except requests.RequestException as exc:
        facts["error"] = type(exc).__name__
        return facts
    if resp.status_code != 200:
        facts["error"] = "HTTP " + _error_reason(resp)
        return facts
    try:
        items = resp.json().get("items") or []
    except ValueError:
        facts["error"] = "unreadable reply"
        return facts
    facts["checked"] = True
    if not items:
        return facts
    item = items[0]
    status = item.get("status") or {}
    region = (item.get("contentDetails") or {}).get("regionRestriction") or {}
    facts.update(exists=True, privacy=str(status.get("privacyStatus") or ""),
                 upload_status=str(status.get("uploadStatus") or ""),
                 processing_status=str((item.get("processingDetails") or {}).get("processingStatus") or ""),
                 failure_reason=str(status.get("failureReason") or ""),
                 rejection_reason=str(status.get("rejectionReason") or ""),
                 blocked_regions=list(region.get("blocked") or []))
    return facts


def prove_upload(token: str, video_id: str, polls: int = 6, delay: float = 10.0) -> Dict[str, Any]:
    """Ask YouTube (up to `polls` times, until processing has an outcome) what became of the upload."""
    facts = video_facts(token, video_id)
    for _ in range(max(0, polls - 1)):
        done = facts["checked"] and (not facts["exists"] or facts["upload_status"] in ("failed", "rejected", "deleted")
                                     or facts["processing_status"] in ("succeeded", "failed", "terminated"))
        if done:
            break
        _sleep(delay)
        facts = video_facts(token, video_id)
    return facts


def upload(cfg, meta: dict, result) -> dict:
    if cfg.mock:
        log.info("Mock mode: not uploading.")
        return {"video_id": "MOCKVIDEO01", "url": "https://www.youtube.com/watch?v=MOCKVIDEO01"}

    token = refresh_access_token(cfg)
    existing = todays_upload(cfg, token)
    if existing:
        raise AlreadyUploaded(
            f"A video was already uploaded today by this tool ({existing['video_id']}); refusing a second one.",
            existing["video_id"], existing["title"])

    if meta.get("privacy") == "private":
        log.warning("Privacy is 'private': the video will not be visible to the public.")
    created = _resumable_upload(token, meta, result.path)
    video_id = created.get("id")
    if not video_id:
        raise UploadError("Upload finished but YouTube returned no video id.")
    url = f"https://www.youtube.com/watch?v={video_id}"
    log.info("Uploaded %s", url)

    # Best effort from here on: the video is already live, so nothing below may fail the run.
    try:  # a slow upload can outlive the 1-hour access token
        token = refresh_access_token(cfg)
    except Exception as exc:  # noqa: BLE001
        log.warning("Could not renew the token (%s); trying the old one.", type(exc).__name__)
    thumb = meta.get("thumbnail_path") or getattr(result, "thumbnail_path", "")
    if thumb and os.path.exists(thumb):
        try:
            _set_thumbnail(token, video_id, thumb)
        except Exception as exc:
            log.warning("Thumbnail not set (%s). Custom thumbnails need a verified channel.", exc)
    srt = meta.get("srt_path") or getattr(result, "srt_path", "")
    if srt and os.path.exists(srt):
        try:
            _insert_captions(token, video_id, srt, meta.get("language", "en"), meta.get("title", ""))
        except Exception as exc:
            log.warning("Captions not added (%s)", exc)
    try:
        facts = prove_upload(token, video_id)
        log.info("YouTube says: privacy=%s upload=%s processing=%s", facts["privacy"], facts["upload_status"],
                 facts["processing_status"])
    except Exception as exc:  # noqa: BLE001
        log.warning("Could not check the upload (%s)", type(exc).__name__)
        facts = {"checked": False, "error": type(exc).__name__}
    return {"video_id": video_id, "url": url, "facts": facts}
