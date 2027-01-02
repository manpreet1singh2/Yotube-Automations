"""Decide what the daily workflow does this time. Standard library only (runs before pip install).

Inputs (environment): EVENT_NAME, INPUT_DRY_RUN, INPUT_PREFLIGHT ("true" or anything else),
HAVE_YT_ID / HAVE_YT_SECRET / HAVE_YT_TOKEN ("true" when the secret is set), DRY_ARTIFACTS_TODAY (count of
today's `dry-run-<day>` artifacts), INPUT_USE_RESERVE (manual runs: the owner asked for a spare script),
CHANNEL_TZ (default Asia/Kolkata), and the three YouTube secrets themselves
(YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET, YOUTUBE_REFRESH_TOKEN) which are used only to ask Google whether the
login still works. LOGIN_STATE ("ok", "dead", "temporary") can be set instead of asking Google (tests).

Modes written to $GITHUB_OUTPUT: mode, run ("true" = do the work), dry ("true" = never upload), day, auto_dry,
login_dead ("true" = Google rejected the login: the owner must sign in again), login_detail, last_slot
("true" = last chance of the day: a stored spare script may be used and a merely "temporary" login check goes on).

Scheduled runs (EVENT_NAME == "schedule") pass a clock gate first, because GitHub starts them hours late and at
random: the hourly trigger only does something inside the daily window, never twice on a published day, at most
MAX_ATTEMPTS times a day and MIN_GAP_MINUTES apart. Settings (environment, with defaults): WINDOW_START 17:30,
WINDOW_END 23:30, LAST_CHANCE 20:30, MAX_ATTEMPTS 3, MIN_GAP_MINUTES 90, HISTORY_FILE data/history.json,
NOW (ISO timestamp, for tests). Manual runs are never gated.
  publish    normal: make the video and upload it
  dry_run    manual dry run
  auto_dry   scheduled run while YouTube secrets are missing or the login is dead: one dry run per channel day
  skip       auto_dry already happened today: do nothing
  defer      Google was unreachable when checking the login: this slot does nothing, a later slot tries
             (in the last slot, or by hand, the run goes on and the upload retries by itself)
  preflight  only check the setup
  fail       manual publish run without a working YouTube login: stop at once with a clear message
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable, Dict, Tuple
from zoneinfo import ZoneInfo

TOKEN_URL = "https://oauth2.googleapis.com/token"
# Google's answers that mean "the owner must sign in again". Keep equal to LOGIN_DEAD_CODES in
# wealthdocs/publish/youtube.py (a test compares them; this script must stay standard library only).
DEAD_CODES = ("invalid_grant", "invalid_client", "unauthorized_client", "deleted_client", "disabled_client",
              "invalid_scope")
MISSING_MESSAGE = ("YouTube secrets missing: dry run only — add YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET, "
                   "YOUTUBE_REFRESH_TOKEN")
DEAD_MESSAGE = ("YouTube login no longer works: dry run only until you sign in again — see the open GitHub issue "
                "'YouTube login expired: action needed'")
DEFER_MESSAGE = "Google could not be reached to check the YouTube login; this slot does nothing, a later slot tries"


def _true(value) -> bool:
    return str(value or "").strip().lower() == "true"


def classify_reply(status: int, body: str) -> Tuple[str, str]:
    """(state, detail) for Google's token endpoint reply. Never includes secret values.

    ok: the login works. dead: Google rejected it (expired or revoked token, client id/secret that do not belong
    together, missing upload permission): only the owner can fix that. temporary: outage, rate limit, odd reply.
    """
    try:
        data = json.loads(body) if body else {}
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    if status == 200 and data.get("access_token"):
        scope = str(data.get("scope") or "")
        if scope and not any(s.endswith("/auth/youtube.upload") or s.endswith("/auth/youtube") for s in scope.split()):
            return "dead", "insufficient_scope (the token may not upload videos)"
        return "ok", "login works"
    code = data.get("error")
    if status in (400, 401) and isinstance(code, str) and code in DEAD_CODES:
        return "dead", "%s (HTTP %d)" % (code, status)
    return "temporary", ("HTTP %d" % status) if status else "no answer"


def probe_login(env: Dict[str, str], post: Callable = None, sleep: Callable = time.sleep) -> Tuple[str, str]:
    """Ask Google once (with two short retries for outages) whether the refresh token still works."""
    form = urllib.parse.urlencode({
        "client_id": env.get("YOUTUBE_CLIENT_ID", ""), "client_secret": env.get("YOUTUBE_CLIENT_SECRET", ""),
        "refresh_token": env.get("YOUTUBE_REFRESH_TOKEN", ""), "grant_type": "refresh_token"}).encode("ascii", "ignore")

    def _post() -> Tuple[int, str]:
        req = urllib.request.Request(TOKEN_URL, data=form, headers={"User-Agent": "wealthdocs-ci/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:  # noqa: S310 (fixed https URL)
                return resp.status, resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, exc.read().decode("utf-8", "replace")
            except Exception:  # noqa: BLE001  (cut connection while reading the body)
                return exc.code, ""
        except Exception:  # noqa: BLE001  (any network trouble is "try later", never "login dead")
            return 0, ""

    post = post or _post
    state, detail = "temporary", "no answer"
    for attempt in range(3):
        try:
            status, body = post()
            state, detail = classify_reply(status, body)
        except Exception:  # noqa: BLE001
            state, detail = "temporary", "no answer"
        if state != "temporary":
            break
        if attempt < 2:
            sleep(3 * (attempt + 1))
    return state, detail


def _hhmm(value, default: str) -> dt.time:
    for text in (value, default):
        try:
            hour, minute = str(text).strip().split(":")
            return dt.time(int(hour), int(minute))
        except (ValueError, AttributeError):
            continue
    return dt.time(0, 0)


def _int(value, default: int) -> int:
    try:
        return int(str(value).strip())
    except (ValueError, TypeError):
        return default


def _now(env: Dict[str, str], tz: ZoneInfo) -> dt.datetime:
    raw = (env.get("NOW") or "").strip()
    if raw:
        try:
            when = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
            return (when if when.tzinfo else when.replace(tzinfo=tz)).astimezone(tz)
        except ValueError:
            pass
    return dt.datetime.now(tz)


def _today_entry(env: Dict[str, str], day: str) -> Dict:
    """Today's record from data/history.json; {} when the file is missing, unreadable or has none."""
    try:
        with open(env.get("HISTORY_FILE") or "data/history.json", encoding="utf-8") as fh:
            entry = (json.load(fh).get("entries") or {}).get(day)
        return entry if isinstance(entry, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _parse_time(value) -> "dt.datetime | None":
    try:
        when = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=dt.timezone.utc)


def schedule_gate(env: Dict[str, str], now: dt.datetime, entry: Dict) -> str:
    """'' when a scheduled run may go on, else the reason (plain words) why it does nothing this time."""
    tz = now.tzinfo
    start, end = _hhmm(env.get("WINDOW_START"), "17:30"), _hhmm(env.get("WINDOW_END"), "23:30")
    max_attempts = max(1, _int(env.get("MAX_ATTEMPTS"), 3))
    gap = _int(env.get("MIN_GAP_MINUTES"), 90)
    if entry.get("published") is True:
        return "Today's video is already published; nothing to do." + ((" " + str(entry["url"])) if entry.get("url") else "")
    if not (start <= now.time() < end):
        return ("The day's video is made between %s and %s (%s); nothing to do now."
                % (start.strftime("%H:%M"), end.strftime("%H:%M"), getattr(tz, "key", "channel time")))
    if _int(entry.get("failed_runs"), 0) >= max_attempts:
        return ("Today's attempts are used up (%d of %d failed); no video today. Tomorrow continues normally."
                % (_int(entry.get("failed_runs"), 0), max_attempts))
    if entry.get("failed") or _int(entry.get("failed_runs"), 0) > 0:
        when = _parse_time(entry.get("updated"))
        if when is not None:
            nxt = when + dt.timedelta(minutes=gap)
            if now < nxt:
                return ("The last attempt was less than %d minutes ago; the next attempt may start after %s."
                        % (gap, nxt.astimezone(tz).strftime("%H:%M")))
    return ""


def decide(env: Dict[str, str]) -> Dict[str, str]:
    manual = env.get("EVENT_NAME", "") == "workflow_dispatch"
    scheduled = env.get("EVENT_NAME", "") == "schedule"
    have_yt = all(_true(env.get(k)) for k in ("HAVE_YT_ID", "HAVE_YT_SECRET", "HAVE_YT_TOKEN"))
    login = (env.get("LOGIN_STATE") or "ok").strip().lower()
    login_dead = "false"
    tz = ZoneInfo(env.get("CHANNEL_TZ") or "Asia/Kolkata")
    now = _now(env, tz)
    day = now.date().isoformat()
    entry = _today_entry(env, day) if scheduled else {}

    def result(mode: str, message: str, last: bool, dead: str = "false") -> Dict[str, str]:
        return {"mode": mode, "run": "false" if mode in ("skip", "fail", "defer") else "true",
                "dry": "true" if mode in ("dry_run", "auto_dry") else "false",
                "auto_dry": "true" if mode == "auto_dry" else "false",
                "login_dead": dead, "login_detail": (env.get("LOGIN_DETAIL") or "").replace("\n", " ").replace("\r", " ")[:200],
                "day": day, "last_slot": "true" if last else "false", "message": message}

    if scheduled:
        why = schedule_gate(env, now, entry)
        if why:
            return result("skip", why, False)
        last = (now.time() >= _hhmm(env.get("LAST_CHANCE"), "20:30")
                or _int(entry.get("failed_runs"), 0) >= max(1, _int(env.get("MAX_ATTEMPTS"), 3)) - 1)
    else:
        last = _true(env.get("INPUT_USE_RESERVE"))

    def dry_once_per_day(message_dead: str, message_missing: str) -> Tuple[str, str]:
        try:
            done = int(env.get("DRY_ARTIFACTS_TODAY", "0") or 0)
        except ValueError:
            done = 0
        msg = message_dead or message_missing
        if done > 0:
            return "skip", msg + " (today's dry run already exists; nothing to do)"
        return "auto_dry", msg

    if manual and _true(env.get("INPUT_PREFLIGHT")):
        mode, message = "preflight", ""
    elif manual and _true(env.get("INPUT_DRY_RUN")):
        mode, message = "dry_run", ""
    elif have_yt and login == "ok":
        mode, message = "publish", ""
    elif have_yt and login == "temporary":
        if manual or last:  # nothing later to wait for: go on; the upload itself retries Google errors
            mode, message = "publish", ""
        else:
            mode, message = "defer", DEFER_MESSAGE
    elif have_yt:  # login is dead
        login_dead = "true"
        if manual:
            mode, message = "fail", "YouTube login no longer works: cannot publish. Sign in again (see the open GitHub issue or docs/SETUP.md)"
        else:
            mode, message = dry_once_per_day(DEAD_MESSAGE, "")
    elif manual:
        mode, message = "fail", MISSING_MESSAGE.replace("dry run only", "cannot publish")
    else:
        mode, message = dry_once_per_day("", MISSING_MESSAGE)
    return result(mode, message, last, login_dead)


OUTPUT_KEYS = ("mode", "run", "dry", "auto_dry", "day", "login_dead", "login_detail", "last_slot")


def main() -> int:
    env = dict(os.environ)
    if not (env.get("NOW") or "").strip():
        env["NOW"] = dt.datetime.now(dt.timezone.utc).isoformat()  # one clock reading for both decisions
    try:
        out = decide(env)
    except Exception as exc:  # noqa: BLE001  (never leave without outputs)
        out = {"mode": "fail", "run": "false", "dry": "false", "auto_dry": "false", "day": "", "login_dead": "false",
               "login_detail": "", "last_slot": "false",
               "message": "Internal error while deciding what to do (%s)" % type(exc).__name__}
    if out["mode"] == "publish":
        # About to publish for real: ask Google first, before any LLM call or render.
        try:
            try:
                state, detail = probe_login(env)
            except Exception:  # noqa: BLE001
                state, detail = "temporary", "no answer"
            env["LOGIN_STATE"], env["LOGIN_DETAIL"] = state, detail
            out = decide(env)
        except Exception:  # noqa: BLE001  fall back to the plain decision without the probe
            pass
    print("mode=%s day=%s login_dead=%s %s" % (out["mode"], out["day"], out["login_dead"], out["message"]))
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as fh:
            for key in OUTPUT_KEYS:
                fh.write("%s=%s\n" % (key, out[key]))
    if out["message"] and os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write("## " + out["message"] + "\n\n")
    if out["mode"] == "fail":
        print("::error::" + out["message"])
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
