"""CLI entrypoint for scheduled deterministic SLA threshold evaluation."""

from __future__ import annotations

import argparse
import signal

from backend.app.automation.sla_monitor import ScheduledSlaMonitor
from backend.app.core.config import get_settings
from backend.app.database.session import get_session_factory


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Nyay Saathi Scheduled SLA Monitor CLI")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--once", action="store_true", help="Evaluate active SLA thresholds once and exit.")
    mode.add_argument("--worker", action="store_true", help="Run periodic SLA evaluation worker.")
    parser.add_argument("--interval", type=float, default=60.0, help="Worker poll interval in seconds.")
    args = parser.parse_args(argv)

    settings = get_settings()
    if not settings.sla_monitor_enabled:
        print("SLA_MONITOR_ENABLED is false; exiting cleanly.")
        return 0

    monitor = ScheduledSlaMonitor(
        get_session_factory(),
        settings=settings,
        enabled=True,
    )

    if args.once:
        summary = monitor.run_once()
        print(summary)
        return 0

    def _handle_sig(_signum, _frame):
        monitor.stop()

    signal.signal(signal.SIGINT, _handle_sig)
    signal.signal(signal.SIGTERM, _handle_sig)
    monitor.run_forever(interval_seconds=args.interval)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
