"""Command line: python -m wealthdocs run [--dry-run] [--mock] [--kind ...] [--language ...]"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import sys

from . import config, pipeline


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
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = config.load(mock=args.mock)
    date = dt.date.fromisoformat(args.date) if args.date else None
    try:
        outcome = pipeline.run(cfg, date=date, publish=not (args.dry_run or args.mock),
                               kind=args.kind, language=args.language, workdir=args.workdir)
    except pipeline.NotPublished as stop:
        logging.getLogger("wealthdocs").error("Not published: %s", stop)
        # "Already published today" is a normal outcome for a repeated trigger.
        return 0 if "already published" in str(stop) else 1
    print(json.dumps(outcome, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
