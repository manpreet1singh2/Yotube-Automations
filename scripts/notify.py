#!/usr/bin/env python3
"""Owner notifications through GitHub issues (the only alert channel). Standard library plus the `gh` CLI.

    notify.py login      open/update the one "YouTube login expired" issue (env: LOGIN_DETAIL, RUN_URL)
    notify.py failure    after a failed publishing run: the "Daily video run failed" issue, or the login issue when
                         work/run-result.json says the YouTube login is the cause
    notify.py attention  open/update "A published video needs attention" when run-result.json lists alerts
    notify.py success    after a successful publishing run: close the failure and login issues; close the attention
                         issue too when this run found nothing wrong

All three issues carry the label `daily-run-failed`. There is at most one open issue per title. Never raises on a
GitHub error (a notification problem must not turn a good run red), but prints it.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional

LABEL = "daily-run-failed"
TITLE_FAILURE = "Daily video run failed"
TITLE_LOGIN = "YouTube login expired: action needed"
TITLE_ATTENTION = "A published video needs attention"
RESULT = Path("work") / "run-result.json"
DONE_STATUSES = ("published", "reconciled", "already_published")

MAX_BODY = 60000      # GitHub refuses issue bodies over 65536 characters
MAX_REASON = 300
_URL_QUERY = re.compile(r"(https?://[^\s?#]+)\?[^\s)\]>\"']*")
_SECRET = re.compile(r"(?i)([A-Za-z0-9_\-]*(?:key|token|secret|upload_id))=[^\s&\"')\]>]+")


def clean(value, limit: int = MAX_REASON) -> str:
    """Text from the outside world (headlines, LLM output, error messages) made safe for a public issue: URL query
    strings dropped, `key=value` secrets masked, `@` broken so nobody is mentioned, length capped."""
    text = " ".join(str(value if value is not None else "").split())
    text = _URL_QUERY.sub(r"\1", text)
    text = _SECRET.sub(r"\1=***", text)
    text = text.replace("@", "@\u200b")
    return text[:limit]


def cap(body: str) -> str:
    return body if len(body) <= MAX_BODY else body[:MAX_BODY] + "\n\n(shortened)"


LOGIN_STEPS = """How to fix it (about 10 minutes, once):

1. Open the Google Cloud console > Google Auth Platform > Audience and press "Publish app" so the status is "In production". While the app stays in "Testing", Google expires the login every 7 days and this will happen again.
2. On a computer run: `python scripts/youtube_auth.py --port 8080`. If your OAuth client is a "Web application" client, first add `http://127.0.0.1:8080` as an authorised redirect URI; a "Desktop" client needs nothing. Sign in with the Google account that owns the channel and accept every box.
3. Copy the token the script prints into the GitHub Secret `YOUTUBE_REFRESH_TOKEN` (repository Settings > Secrets and variables > Actions > update the secret). If you created a new OAuth client, update `YOUTUBE_CLIENT_ID` and `YOUTUBE_CLIENT_SECRET` as well: all three must come from the same client.
4. That is all. The next scheduled run notices the new login by itself (or start it by hand: Actions > Daily video > Run workflow)."""


def body_login(detail: str, run_url: str) -> str:
    return "\n".join([
        "Google no longer accepts the YouTube login stored in this repository, so no video can be published.",
        "",
        "What Google answered: %s" % (clean(detail, 200) or "the login was rejected"),
        "",
        "Until this is fixed the channel publishes nothing. Each day one practice video is still made and kept as a "
        "workflow artifact for 3 days (called dry-run-<date>), but it is not uploaded. No days are made up afterwards.",
        "",
        LOGIN_STEPS,
        "",
        "This issue closes itself after the next successful publish.",
        "Run: %s" % clean(run_url, 300),
    ])


def _read_result(path: Path = RESULT) -> Dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def body_failure(result: Dict, run_url: str) -> str:
    status = result.get("status", "")
    if status in DONE_STATUSES:
        reason = ("Today's video WAS published (%s), but a later step of the run failed (usually saving the history "
                  "file). The next run finds the video on YouTube and repairs the record; no second video is made."
                  % (clean(result.get("url"), 200) or "no link"))
    elif result:
        lines = ["Date: %s" % clean(result.get("date", ""), 20), "",
                 "Reason: %s" % (clean(result.get("reason")) or "(none given)"), "", "Subjects tried:"]
        attempts = [a for a in (result.get("attempts") or []) if isinstance(a, dict)]
        lines += ["- %s: %s" % (clean(a.get("subject"), 100) or "(selection)", clean(a.get("reason", ""))) for a in attempts[:40]]
        if len(attempts) > 40:
            lines.append("- ... and %d more" % (len(attempts) - 40))
        reason = "\n".join(lines)
    else:
        reason = "The run failed before it could write a reason. Open the run and read the red step."
    return "\n".join([
        "No video was published by the latest run." if status not in DONE_STATUSES else "The latest run ended with an error.",
        "",
        reason,
        "",
        "Run: %s" % clean(run_url, 300),
        "",
        "What happens next: later scheduled runs the same day try again automatically. In the last run of the day a "
        "stored spare script is used if one exists and the problem was writing a new script. If today ends without a "
        "video, nothing is made up; tomorrow continues normally. This issue is closed automatically after the next "
        "successful run. See docs/SETUP.md, section 'When a day fails'.",
    ])


def body_attention(result: Dict, run_url: str) -> str:
    alerts = [clean(a, 500) for a in (result.get("alerts") or [])][:20]
    return "\n".join([
        "The daily run worked, but YouTube reports a problem with a published video. The day still counts as "
        "published and no second video is made.",
        "",
        *["- %s" % a for a in alerts],
        "",
        "What to do: open YouTube Studio > Content, open the video and read the notice (copyright, visibility, "
        "restrictions). If YouTube locked the video as private, you can review it there and set it to Public again.",
        "",
        "This issue closes itself after a later run finds the latest video healthy.",
        "Run: %s" % clean(run_url, 300),
    ])


# ---- GitHub -------------------------------------------------------------------------------------------
def _gh(*args: str) -> str:
    done = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=120)
    if done.returncode != 0:
        raise RuntimeError("gh %s failed: %s" % (" ".join(args[:2]), done.stderr.strip()[:300]))
    return done.stdout


def open_issues() -> List[Dict]:
    return json.loads(_gh("issue", "list", "--label", LABEL, "--state", "open", "--limit", "100",
                          "--json", "number,title") or "[]")


def sync_issue(title: str, body: str) -> None:
    """One open issue per title: update its text, or create it."""
    try:
        _gh("label", "create", LABEL, "--color", "B60205", "--description", "The daily video run failed", "--force")
    except RuntimeError:
        pass
    body = cap(body)
    found = [i for i in open_issues() if i.get("title") == title]
    if found:
        _gh("issue", "edit", str(found[0]["number"]), "--body", body)
    else:
        _gh("issue", "create", "--title", title, "--label", LABEL, "--body", body)


def close_issues(titles: List[str], comment: str) -> None:
    for issue in open_issues():
        if issue.get("title") in titles:
            _gh("issue", "close", str(issue["number"]), "--comment", comment)


# ---- commands -----------------------------------------------------------------------------------------
def run(command: str, env: Optional[Dict[str, str]] = None, result_path: Path = RESULT) -> int:
    env = dict(os.environ if env is None else env)
    run_url = env.get("RUN_URL", "")
    result = _read_result(result_path)
    try:
        if command == "login":
            sync_issue(TITLE_LOGIN, body_login(env.get("LOGIN_DETAIL", ""), run_url))
        elif command == "failure":
            if result.get("login_dead"):
                sync_issue(TITLE_LOGIN, body_login(result.get("login_detail", ""), run_url))
            else:
                sync_issue(TITLE_FAILURE, body_failure(result, run_url))
        elif command == "attention":
            if result.get("alerts"):
                sync_issue(TITLE_ATTENTION, body_attention(result, run_url))
        elif command == "success":
            close_issues([TITLE_FAILURE, TITLE_LOGIN], "Fixed: a later run succeeded (%s)." % run_url)
            healthy = (result.get("status") in DONE_STATUSES and not result.get("alerts")
                       and (result.get("health") or {}).get("state") in ("ok", "none"))
            if healthy:
                close_issues([TITLE_ATTENTION], "Fixed: the latest video looks healthy again (%s)." % run_url)
        else:
            print("unknown command %r" % command, file=sys.stderr)
            return 2
    except Exception as exc:  # noqa: BLE001
        print("Notification problem (the run itself is not affected): %s" % exc, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(run(sys.argv[1] if len(sys.argv) > 1 else ""))
