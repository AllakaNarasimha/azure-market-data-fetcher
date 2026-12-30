"""Run a non-trading candle audit through the viewer's historical market API."""

import argparse
import json
import logging
import sqlite3
from math import isfinite
from pathlib import Path

from .journal import ResearchJournal, ResearchJournalReader
from .market_api import HttpHistoricalApi
from .runner import ResearchRunner
from .strategies import CandleAuditStrategy


def create_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="Run the candle audit; orders are disabled")
    run.add_argument("--server", default="http://127.0.0.1:8765")
    run.add_argument("--symbol", required=True)
    run.add_argument("--start", required=True)
    run.add_argument("--end", required=True)
    run.add_argument("--interval", choices=("1", "5", "15", "30", "60"), default="5")
    run.add_argument("--journal", type=Path, required=True)
    run.add_argument("--run-id", required=True)
    run.add_argument("--resume", action="store_true")
    run.add_argument("--event-wait", type=float, default=0)
    journal = commands.add_parser("journal", help="Read a persisted journal without starting a runner or server")
    journal.add_argument("--journal", type=Path, required=True)
    journal.add_argument("--run-id", required=True)
    journal.add_argument("--after", type=int, default=0)
    journal.add_argument("--limit", type=int, default=100)
    return parser


def main() -> int:
    args = create_parser().parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    try:
        if args.command == "journal":
            report = ResearchJournalReader(args.journal).report(args.run_id, args.after, args.limit)
            print(json.dumps(report, indent=2))
            return 0
        if not isfinite(args.event_wait) or args.event_wait < 0:
            raise ValueError("Event wait must be finite and non-negative")
        market = HttpHistoricalApi(args.server, args.symbol, args.start, args.end, args.interval)
        try:
            runner = ResearchRunner(args.run_id, CandleAuditStrategy(), market, ResearchJournal(args.journal),
                                    market.source, resume=args.resume)
            print(json.dumps(runner.run(event_wait=args.event_wait), indent=2))
        finally:
            market.close()
    except KeyboardInterrupt:
        return 130
    except (ValueError, OSError, RuntimeError, sqlite3.Error) as error:
        logging.error("%s", error)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
