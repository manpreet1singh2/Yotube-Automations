"""Command line.

    python -m wealthdocs run [--dry-run] [--mock] [--kind ...] [--language ...] [--use-reserve]
    python -m wealthdocs reserve      (write one spare script after today's video is published; never fails)
    python -m wealthdocs note-failure --date YYYY-MM-DD --reason "..."   (a run was killed before it wrote a result)
    python -m wealthdocs check [--offline]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import os
import sys
from pathlib import Path

from . import config, pipeline, preflight, report, reserve
from .history import History


def _run(args, cfg) -> int:
    log = logging.getLogger("wealthdocs")
    date = dt.date.fromisoformat(args.date) if args.date else None
    publish = not (args.dry_run or args.mock)
    shown = date.isoformat() if date else pipeline.today(cfg).isoformat()
    if publish and not pipeline.youtube.has_credentials(cfg):
        # Fail in seconds, not after a 20-minute render. Nothing is recorded in history.
        reason = ("YouTube secrets missing: cannot publish. Add YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET, "
                  "YOUTUBE_REFRESH_TOKEN (or use --dry-run).")
        log.error(reason)
        report.write(cfg, report.build("failed", reason=reason, date=shown))
        return 1
    health: dict = {}
    if publish:
        state, detail = pipeline.youtube.login_state(cfg)
        if state == "dead":
            # Fail in seconds and say exactly what is wrong; no LLM call, no render.
            reason = "The YouTube login no longer works: " + detail
            log.error(reason)
            report.write(cfg, report.build("failed", reason=reason, date=shown, login_dead=True, login_detail=detail))
            return 1
        if state != "ok":
            log.warning("YouTube login could not be checked now (%s); continuing.", detail)
        elif cfg.get("publish.health_check", True):  # silent in mock mode and without credentials; never blocks the run
            try:
                health = pipeline.proof.health_check(cfg, History.load(cfg))
            except Exception as exc:  # noqa: BLE001
                log.warning("Health check skipped (%s)", type(exc).__name__)
    try:
        outcome = pipeline.run(cfg, date=date, publish=publish, kind=args.kind, language=args.language,
                               workdir=args.workdir, use_reserve=bool(args.use_reserve))
    except pipeline.NotPublished as stop:
        log.error("Not published: %s", stop)
        # "Already published today" is a normal outcome for a repeated trigger.
        if isinstance(stop, pipeline.AlreadyPublished):
            report.write(cfg, report.build("already_published", reason=str(stop), date=shown, health=health))
            return 0
        report.write(cfg, report.build("failed", reason=str(stop), attempts=stop.attempts,
                                       workdir=stop.workdir, date=shown, health=health))
        return 1
    except Exception as exc:  # noqa: BLE001
        log.exception("Run crashed")
        dead = isinstance(exc, pipeline.youtube.LoginDead) or isinstance(exc.__cause__, pipeline.youtube.LoginDead)
        report.write(cfg, report.build("failed", reason=f"{type(exc).__name__}: {exc}", date=shown, health=health,
                                       login_dead=dead, login_detail=str(exc)[:200] if dead else ""))
        return 1
    workdir = outcome.pop("workdir", None)
    if outcome.get("published"):
        status = "reconciled" if outcome.get("reconciled") else "published"
    else:
        status = "dry_run"
    report.write(cfg, report.build(status, outcome, workdir=Path(workdir) if workdir else None, health=health))
    print(json.dumps(outcome, ensure_ascii=False, indent=2))
    return 0


def _reserve(args, cfg) -> int:
    """Best effort: always exit 0. Touches neither history.json nor work/run-result.json."""
    outcome = reserve.write_if_needed(cfg)
    line = "Reserve script: %s (%s)" % (outcome["status"], outcome["detail"])
    print(line)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        try:
            with open(summary, "a", encoding="utf-8") as fh:
                fh.write("## " + line + "\n\n")
        except OSError:
            pass
    return 0


def _note_failure(args, cfg) -> int:
    """A publishing run ended without writing work/run-result.json (killed by the step's time limit, or a hard crash).

    Record the failed attempt so the day's attempt counter and the pause before the next attempt still work, and write
    the result file so the issue and the summary say what happened. Does nothing when the run wrote its own result.
    Never fails the job and never touches a published day.
    """
    try:
        if (Path(cfg.root) / "work" / "run-result.json").exists():
            print("The run wrote its own result; nothing to note.")
            return 0
        date = dt.date.fromisoformat(args.date) if args.date else pipeline.today(cfg)
        reason = (args.reason or "").strip() or "The run stopped before it could write a result."
        if History.load(cfg).already_published(date):
            print("%s already has its video; nothing to note." % date.isoformat())
            return 0
        pipeline.record_failure(cfg, date, reason, [])
        report.write(cfg, report.build("failed", reason=reason, date=date.isoformat()))
        print("Noted a failed attempt for %s." % date.isoformat())
    except Exception as exc:  # noqa: BLE001
        print("Could not note the failed attempt (%s)." % type(exc).__name__)
    return 0


def _check(args, cfg) -> int:
    checks = preflight.run_checks(cfg, offline=args.offline)
    print(preflight.render_table(checks))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write("## Setup check\n\n" + preflight.markdown_table(checks) + "\n\n")
    good = preflight.ok(checks)
    print("\nRESULT: " + ("all blocking checks passed" if good else "BLOCKING PROBLEMS FOUND (see FAIL lines)"))
    return 0 if good else 1


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="wealthdocs")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="make today's video and publish it")
    run.add_argument("--dry-run", action="store_true", help="make the video but do not publish")
    run.add_argument("--mock", action="store_true", help="offline: no network, no API calls (for tests)")
    run.add_argument("--kind", choices=["documentary", "opportunity"])
    run.add_argument("--language", choices=["en", "hi"])
    run.add_argument("--date", help="YYYY-MM-DD, default today in the channel timezone")
    run.add_argument("--workdir")
    run.add_argument("--use-reserve", action="store_true",
                     help="last slot of the day: if no new script can be made, publish a stored reserve script")
    res = sub.add_parser("reserve", help="write one spare script after today's video is published (best effort)")
    res.add_argument("--mock", action="store_true", help="offline: fixtures instead of network (for tests)")
    note = sub.add_parser("note-failure", help="record a publishing run that was killed before it wrote a result")
    note.add_argument("--date", help="YYYY-MM-DD: the channel day the run was for (default today)")
    note.add_argument("--reason", default="")
    check = sub.add_parser("check", help="preflight: verify secrets, keys, ffmpeg, voices, fonts (publishes nothing)")
    check.add_argument("--offline", action="store_true", help="only checks that need no secrets or network")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = config.load(mock=getattr(args, "mock", False))
    if args.command == "run":
        return _run(args, cfg)
    if args.command == "reserve":
        return _reserve(args, cfg)
    if args.command == "note-failure":
        return _note_failure(args, cfg)
    return _check(args, cfg)


if __name__ == "__main__":
    sys.exit(main())
