"""CLI entrypoint for the bounded E07 escalation monitor."""

from __future__ import annotations

import argparse
import math
import signal
import sys
import threading

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError

from backend.app.automation.escalation_monitor import (
    build_scheduled_escalation_monitor,
)
from backend.app.core.config import get_settings
from backend.app.database.connection import get_engine
from backend.app.database.session import get_session_factory
from backend.app.services.grievance_policy import utc_now

_ADVISORY_LOCK_KEY = 731946020217


class EscalationSchemaMissingError(RuntimeError):
    """Raised when migration 019's runtime tables are missing."""


def require_escalation_tables(connection: Connection) -> None:
    row = connection.execute(
        text(
            "SELECT "
            "pg_catalog.to_regclass('app.grievance_escalation_state') IS NOT NULL "
            "AS state_present, "
            "pg_catalog.to_regclass('app.grievance_escalation_history') IS NOT NULL "
            "AS history_present"
        )
    ).one()
    missing = [
        table_name
        for table_name, present in (
            ("app.grievance_escalation_state", row.state_present),
            ("app.grievance_escalation_history", row.history_present),
        )
        if not present
    ]
    if missing:
        raise EscalationSchemaMissingError(
            "E07 requires migration 019 tables; missing: "
            + ", ".join(missing)
            + ". Apply migration 019 before starting this worker."
        )


def try_acquire_worker_lock(connection: Connection) -> bool:
    return bool(
        connection.execute(
            text("SELECT pg_catalog.pg_try_advisory_lock(:lock_key)"),
            {"lock_key": _ADVISORY_LOCK_KEY},
        ).scalar_one()
    )


def release_worker_lock(connection: Connection) -> None:
    try:
        released = bool(
            connection.execute(
                text("SELECT pg_catalog.pg_advisory_unlock(:lock_key)"),
                {"lock_key": _ADVISORY_LOCK_KEY},
            ).scalar_one()
        )
        if not released:
            connection.invalidate()
            raise RuntimeError(
                "The E07 worker advisory lock was not held at shutdown."
            )
    except SQLAlchemyError:
        connection.invalidate()
        raise
    finally:
        connection.close()


def _bounded_interval(value: str) -> float:
    try:
        interval = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError("poll interval must be a number.") from None
    if not math.isfinite(interval) or not 1.0 <= interval <= 3600.0:
        raise argparse.ArgumentTypeError(
            "poll interval must be between 1 and 3600 seconds."
        )
    return interval


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    parser = argparse.ArgumentParser(
        description="Nyay Saathi Scheduled E07 Escalation Monitor"
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--once", action="store_true", help="Evaluate one bounded pass.")
    mode.add_argument("--worker", action="store_true", help="Run periodic E07 evaluation.")
    parser.add_argument(
        "--poll-interval",
        type=_bounded_interval,
        default=None,
        help="Worker polling interval in seconds (1-3600).",
    )
    args = parser.parse_args(argv)

    if not settings.escalation_monitor_enabled:
        print("ESCALATION_MONITOR_ENABLED is false; exiting cleanly.")
        return 0
    if settings.database_pool_size + settings.database_max_overflow < 3:
        print(
            "E07 worker requires at least three database connections for its "
            "singleton lock, transition transaction, and live-policy recheck.",
            file=sys.stderr,
        )
        return 2

    session_factory = get_session_factory(settings)
    lock_connection = get_engine(settings).connect().execution_options(
        isolation_level="AUTOCOMMIT"
    )
    lock_acquired = False
    try:
        lock_acquired = try_acquire_worker_lock(lock_connection)
        if not lock_acquired:
            print("An E07 escalation monitor is already running; exiting cleanly.")
            return 0
        require_escalation_tables(lock_connection)

        monitor = build_scheduled_escalation_monitor(
            session_factory,
            settings=settings,
            clock=utc_now,
        )
        print(
            "E07 notifications are inbox-only; this worker creates no external "
            "notification deliveries."
        )
        if args.once:
            print(monitor.run_once())
            return 0

        stop_event = threading.Event()

        def _handle_signal(_signum, _frame):
            stop_event.set()

        signal.signal(signal.SIGINT, _handle_signal)
        signal.signal(signal.SIGTERM, _handle_signal)
        interval = (
            args.poll_interval
            if args.poll_interval is not None
            else settings.escalation_monitor_poll_interval_seconds
        )
        while not stop_event.is_set():
            print(monitor.run_once())
            stop_event.wait(interval)
        return 0
    except EscalationSchemaMissingError as exc:
        print(f"Cannot start E07 escalation monitor: {exc}", file=sys.stderr)
        return 2
    finally:
        if lock_acquired:
            release_worker_lock(lock_connection)
        else:
            lock_connection.close()


if __name__ == "__main__":
    raise SystemExit(main())
