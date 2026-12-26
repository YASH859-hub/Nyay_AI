"""CLI entrypoint for the Nyay Saathi notification outbox dispatcher."""

from __future__ import annotations

import argparse
import os
import signal
import sys
import uuid

from backend.app.automation.notification_worker import NotificationWorker
from backend.app.core.config import get_settings
from backend.app.database.session import get_session_factory
from backend.app.services.notification_outbox import NotificationOutboxService


def _enqueue_synthetic_event(
    *,
    alias: str,
    locale: str,
    template: str,
) -> int:
    settings = get_settings()
    if settings.app_env.strip().casefold() in {"production", "prod", "hosted", "staging"}:
        print("Refusing synthetic event generation in non-disposable environment.", file=sys.stderr)
        return 2
    if os.getenv("TEST_DISPOSABLE_MUTATION", "").lower() != "true":
        print("Set TEST_DISPOSABLE_MUTATION=true in a non-production disposable environment.", file=sys.stderr)
        return 2
    try:
        from backend.tests.grievance_db_support import validate_disposable_grievance_bootstrap

        bootstrap = validate_disposable_grievance_bootstrap()
    except Exception as exc:
        print(f"Refusing synthetic event generation: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    finally:
        if "bootstrap" in locals():
            bootstrap.engine.dispose()

    session_factory = get_session_factory()
    session = session_factory()
    try:
        service = NotificationOutboxService(session, enabled=True, settings=settings)
        event_type_map = {
            "grievance_registered": "GRIEVANCE_REGISTERED",
            "grievance_assigned": "GRIEVANCE_ASSIGNED",
            "sla_warning": "SLA_WARNING",
            "resolution_proposed": "RESOLUTION_PROPOSED",
            "grievance_reopened": "GRIEVANCE_REOPENED",
        }
        outbox = service.enqueue_intent(
            action_key=f"syn:{uuid.uuid4().hex[:24]}:{alias}",
            grievance_id=None,
            source_event_id=None,
            event_type=event_type_map[template],  # type: ignore[arg-type]
            recipient_alias=alias,  # type: ignore[arg-type]
            preferred_language=locale,
            template=template,  # type: ignore[arg-type]
            is_sensitive_masked=False,
        )
        session.commit()
        print(f"Enqueued synthetic outbox event_id={outbox.event_id if outbox else 'none'}")
        return 0
    except Exception:
        session.rollback()
        print("Failed to enqueue synthetic event.", file=sys.stderr)
        return 1
    finally:
        session.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Nyay Saathi Notification Dispatcher CLI")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--once", action="store_true", help="Run a single dispatch batch and exit.")
    mode.add_argument("--worker", action="store_true", help="Run continuous polling dispatcher worker.")
    mode.add_argument(
        "--enqueue-synthetic",
        action="store_true",
        help="Enqueue one safe synthetic delivery set in non-production DB for simulator verification.",
    )
    parser.add_argument("--poll-interval", type=float, default=5.0, help="Worker poll interval in seconds.")
    parser.add_argument("--alias", choices=["citizen-demo", "supervisor-demo", "department-demo"], default="citizen-demo")
    parser.add_argument("--locale", choices=["mr", "hi", "en"], default="mr")
    parser.add_argument(
        "--template",
        choices=[
            "grievance_registered",
            "grievance_assigned",
            "sla_warning",
            "resolution_proposed",
            "grievance_reopened",
        ],
        default="grievance_registered",
    )
    args = parser.parse_args(argv)

    if args.enqueue_synthetic:
        return _enqueue_synthetic_event(
            alias=args.alias,
            locale=args.locale,
            template=args.template,
        )

    settings = get_settings()
    if not settings.notification_dispatcher_enabled:
        print("NOTIFICATION_DISPATCHER_ENABLED is false; exiting cleanly.")
        return 0

    worker = NotificationWorker(
        get_session_factory(),
        settings=settings,
        poll_interval_seconds=args.poll_interval,
    )

    if args.once:
        summary = worker.run_once()
        print(summary)
        return 0

    def _handle_sig(_signum, _frame):
        worker.stop()

    signal.signal(signal.SIGINT, _handle_sig)
    signal.signal(signal.SIGTERM, _handle_sig)
    worker.run_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
