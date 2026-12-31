"""Decide what the daily workflow does this time. Standard library only (runs before pip install).

Inputs (environment): EVENT_NAME, INPUT_DRY_RUN, INPUT_PREFLIGHT ("true" or anything else),
HAVE_YT_ID / HAVE_YT_SECRET / HAVE_YT_TOKEN ("true" when the secret is set), DRY_ARTIFACTS_TODAY (count of
today's `dry-run-<day>` artifacts), CHANNEL_TZ (default Asia/Kolkata).

Modes written to $GITHUB_OUTPUT: mode, run ("true" = do the work), dry ("true" = never upload), day, auto_dry.
  publish    normal: make the video and upload it
  dry_run    manual dry run
  auto_dry   scheduled run while YouTube secrets are missing: one dry run per channel day
  skip       auto_dry already happened today: do nothing
  preflight  only check the setup
  fail       manual publish run without YouTube secrets: stop at once with a clear message
"""
from __future__ import annotations

import datetime as dt
import os
import sys
from typing import Dict
from zoneinfo import ZoneInfo

MISSING_MESSAGE = ("YouTube secrets missing: dry run only — add YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET, "
                   "YOUTUBE_REFRESH_TOKEN")


def _true(value) -> bool:
    return str(value or "").strip().lower() == "true"


def decide(env: Dict[str, str]) -> Dict[str, str]:
    manual = env.get("EVENT_NAME", "") == "workflow_dispatch"
    have_yt = all(_true(env.get(k)) for k in ("HAVE_YT_ID", "HAVE_YT_SECRET", "HAVE_YT_TOKEN"))
    if manual and _true(env.get("INPUT_PREFLIGHT")):
        mode, message = "preflight", ""
    elif manual and _true(env.get("INPUT_DRY_RUN")):
        mode, message = "dry_run", ""
    elif have_yt:
        mode, message = "publish", ""
    elif manual:
        mode, message = "fail", MISSING_MESSAGE.replace("dry run only", "cannot publish")
    else:
        try:
            done = int(env.get("DRY_ARTIFACTS_TODAY", "0") or 0)
        except ValueError:
            done = 0
        if done > 0:
            mode, message = "skip", MISSING_MESSAGE + " (today's dry run already exists; nothing to do)"
        else:
            mode, message = "auto_dry", MISSING_MESSAGE
    tz = ZoneInfo(env.get("CHANNEL_TZ") or "Asia/Kolkata")
    return {"mode": mode, "run": "false" if mode in ("skip", "fail") else "true",
            "dry": "true" if mode in ("dry_run", "auto_dry") else "false",
            "auto_dry": "true" if mode == "auto_dry" else "false",
            "day": dt.datetime.now(tz).date().isoformat(), "message": message}


def main() -> int:
    out = decide(dict(os.environ))
    print("mode=%s day=%s %s" % (out["mode"], out["day"], out["message"]))
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as fh:
            for key in ("mode", "run", "dry", "auto_dry", "day"):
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
