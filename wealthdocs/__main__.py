"""Command line.

    python -m wealthdocs run [--dry-run] [--mock] [--kind ...] [--language ...]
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

from . import config, pipeline, preflight, report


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
    try:
        outcome = pipeline.run(cfg, date=date, publish=publish, kind=args.kind, language=args.language,
                               workdir=args.workdir)
    except pipeline.NotPublished as stop:
        log.error("Not published: %s", stop)
        # "Already published today" is a normal outcome for a repeated trigger.
        if isinstance(stop, pipeline.AlreadyPublished):
            report.write(cfg, report.build("already_published", reason=str(stop), date=shown))
            return 0
        report.write(cfg, report.build("failed", reason=str(stop), attempts=stop.attempts,
                                       workdir=stop.workdir, date=shown))
        return 1
    except Exception as exc:  # noqa: BLE001
        log.exception("Run crashed")
        report.write(cfg, report.build("failed", reason=f"{type(exc).__name__}: {exc}", date=shown))
        return 1
    workdir = outcome.pop("workdir", None)
    if outcome.get("published"):
        status = "reconciled" if outcome.get("reconciled") else "published"
    else:
        status = "dry_run"
    report.write(cfg, report.build(status, outcome, workdir=Path(workdir) if workdir else None))
    print(json.dumps(outcome, ensure_ascii=False, indent=2))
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
    check = sub.add_parser("check", help="preflight: verify secrets, keys, ffmpeg, voices, fonts (publishes nothing)")
    check.add_argument("--offline", action="store_true", help="only checks that need no secrets or network")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = config.load(mock=getattr(args, "mock", False))
    return _run(args, cfg) if args.command == "run" else _check(args, cfg)


if __name__ == "__main__":
    sys.exit(main())
