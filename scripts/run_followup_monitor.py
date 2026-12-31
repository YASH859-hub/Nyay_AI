"""Standalone CLI entry point for running the E05 Follow-Up & Reminder Monitor worker."""

from __future__ import annotations

import argparse
import json
import sys

from backend.app.automation.followup_monitor import FollowupMonitor
from backend.app.core.config import get_settings
from backend.app.database.session import get_session_factory


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Nyay Saathi E05 Follow-Up & Reminder Monitor.")
    parser.add_argument("--once", action="store_true", help="Run a single bounded batch sweep and exit.")
    parser.add_argument(
        "--interval-seconds",
        type=float,
        default=60.0,
        help="Polling interval in seconds for continuous worker mode.",
    )
    parser.add_argument(
        "--max-cycles",
        type=int,
        default=None,
        help="Optional cycle cap for continuous mode.",
    )
    args = parser.parse_args(argv)

    settings = get_settings()
    monitor = FollowupMonitor(get_session_factory(), settings=settings)

    if args.once:
        summary = monitor.run_once()
        print(
            json.dumps(
                {
                    "scanned": summary.scanned,
                    "reminders_sent": summary.reminders_sent,
                    "interventions_flagged": summary.interventions_flagged,
                    "duplicates_skipped": summary.duplicates_skipped,
                    "closed_cancelled": summary.closed_cancelled,
                },
                indent=2,
            )
        )
        return 0

    cycles = monitor.run_forever(
        interval_seconds=args.interval_seconds,
        max_cycles=args.max_cycles,
    )
    print(json.dumps({"cycles_completed": cycles}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
