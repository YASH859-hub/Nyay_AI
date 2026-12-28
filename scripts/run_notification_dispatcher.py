"""CLI entrypoint for the Nyay Saathi notification outbox dispatcher."""

from __future__ import annotations

import argparse
import os
import re
import signal
import sys
import uuid

from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.orm import Session, sessionmaker

from backend.app.automation.notification_worker import NotificationWorker
from backend.app.core.config import Settings, get_settings
from backend.app.database.connection import normalize_database_url
from backend.app.database.session import get_session_factory
from backend.app.services.notification_outbox import NotificationOutboxService

EXPECTED_DISPOSABLE_MARKER = "nyay_grievance_test_v1"
EXPECTED_COMPOSE_DB_HOST = "postgres"
EXPECTED_COMPOSE_DB_PORT = 5432
_APPROVED_DISPOSABLE_IDENT_RE = re.compile(r"^nyay_grievance_test(_[a-z0-9_]{1,32})?$")
_FORBIDDEN_APP_ENVS = frozenset({"production", "prod", "hosted", "staging"})
_ALLOWED_COMPOSE_SSLMODES = frozenset({"require", "verify-ca", "verify-full"})


def validate_compose_synthetic_database_url(settings: Settings) -> URL:
    """Strictly validate DATABASE_URL for the local notification Compose disposable target."""
    if settings.app_env.strip().casefold() in _FORBIDDEN_APP_ENVS:
        raise RuntimeError("Refusing synthetic event generation in non-disposable environment.")
    if (
        settings.supabase_url is not None
        or settings.supabase_secret_key is not None
        or settings.supabase_publishable_key is not None
    ):
        raise RuntimeError("Refusing synthetic event generation when hosted Supabase settings are configured.")
    if os.getenv("TEST_DISPOSABLE_MUTATION", "").strip().lower() != "true":
        raise RuntimeError("Set TEST_DISPOSABLE_MUTATION=true in a non-production disposable environment.")
    if os.getenv("TEST_DATABASE_MARKER", "").strip() != EXPECTED_DISPOSABLE_MARKER:
        raise RuntimeError("TEST_DATABASE_MARKER must match nyay_grievance_test_v1.")
    if os.getenv("NYAY_NOTIFICATION_COMPOSE_LOCAL", "").strip().lower() != "true":
        raise RuntimeError("NYAY_NOTIFICATION_COMPOSE_LOCAL=true is required for Compose synthetic enqueue.")
    if settings.database_url is None or not settings.database_url.get_secret_value().strip():
        raise RuntimeError("DATABASE_URL must be configured for Compose synthetic enqueue.")

    raw_url = settings.database_url.get_secret_value().strip()
    parsed_raw = make_url(raw_url)
    extra_query_keys = set(parsed_raw.query.keys()) - {"sslmode"}
    if extra_query_keys:
        raise RuntimeError("Refusing unsafe query parameters in Compose DATABASE_URL.")

    normalized = normalize_database_url(raw_url)
    if normalized.host != EXPECTED_COMPOSE_DB_HOST:
        raise RuntimeError("Refusing non-Compose database hostname for Compose synthetic enqueue.")
    if normalized.port != EXPECTED_COMPOSE_DB_PORT:
        raise RuntimeError("Refusing unexpected database port for Compose synthetic enqueue.")
    if not normalized.database or not _APPROVED_DISPOSABLE_IDENT_RE.fullmatch(normalized.database):
        raise RuntimeError("Refusing non-disposable database name for Compose synthetic enqueue.")
    if not normalized.username or not _APPROVED_DISPOSABLE_IDENT_RE.fullmatch(normalized.username):
        raise RuntimeError("Refusing non-disposable database role for Compose synthetic enqueue.")
    sslmode = normalized.query.get("sslmode")
    if not isinstance(sslmode, str) or sslmode.lower() not in _ALLOWED_COMPOSE_SSLMODES:
        raise RuntimeError("Compose synthetic enqueue requires sslmode=require or stronger.")

    # Refuse ambiguous TEST_DATABASE_URL overrides pointing to a different database target
    test_db_url = os.getenv("TEST_DATABASE_URL", "").strip()
    if test_db_url:
        other = normalize_database_url(test_db_url)
        if (other.host, other.port, other.database, other.username) != (
            normalized.host,
            normalized.port,
            normalized.database,
            normalized.username,
        ):
            raise RuntimeError("Refusing conflicting TEST_DATABASE_URL and DATABASE_URL targets.")

    return normalized


def verify_connected_disposable_session(
    session: Session,
    *,
    expected_db: str,
    expected_user: str,
    require_ssl: bool,
) -> None:
    """Verify database identity, TLS (when required), and marker on the active write transaction."""
    current_db, current_user = session.execute(
        text("SELECT pg_catalog.current_database(), CURRENT_USER")
    ).one()
    if current_db != expected_db or not _APPROVED_DISPOSABLE_IDENT_RE.fullmatch(str(current_db)):
        raise RuntimeError("Connected database identity failed disposable verification.")
    if current_user != expected_user or not _APPROVED_DISPOSABLE_IDENT_RE.fullmatch(str(current_user)):
        raise RuntimeError("Connected database role failed disposable verification.")

    if require_ssl:
        ssl_active = bool(
            session.execute(
                text(
                    "SELECT COALESCE(ssl, false) "
                    "FROM pg_catalog.pg_stat_ssl "
                    "WHERE pid = pg_catalog.pg_backend_pid()"
                )
            ).scalar_one_or_none()
        )
        if not ssl_active:
            raise RuntimeError("Refusing unencrypted PostgreSQL connection for Compose synthetic enqueue.")

    marker_rel = session.execute(
        text("SELECT pg_catalog.to_regclass('app.test_environment_marker')")
    ).scalar_one_or_none()
    if marker_rel is None:
        raise RuntimeError("Server-side disposable marker table app.test_environment_marker is missing.")

    markers = list(
        session.execute(
            text("SELECT marker FROM app.test_environment_marker ORDER BY marker")
        ).scalars().all()
    )
    if markers != [EXPECTED_DISPOSABLE_MARKER]:
        raise RuntimeError("Server-side disposable marker verification failed.")


def _enqueue_synthetic_event(
    *,
    alias: str,
    locale: str,
    template: str,
) -> int:
    settings = get_settings()
    if settings.app_env.strip().casefold() in _FORBIDDEN_APP_ENVS:
        print("Refusing synthetic event generation in non-disposable environment.", file=sys.stderr)
        return 2
    if os.getenv("TEST_DISPOSABLE_MUTATION", "").strip().lower() != "true":
        print("Set TEST_DISPOSABLE_MUTATION=true in a non-production disposable environment.", file=sys.stderr)
        return 2

    is_compose_mode = os.getenv("NYAY_NOTIFICATION_COMPOSE_LOCAL", "").strip().lower() == "true"
    bootstrap = None
    session: Session | None = None
    try:
        if is_compose_mode:
            target_url = validate_compose_synthetic_database_url(settings)
            expected_db = str(target_url.database)
            expected_user = str(target_url.username)
            session_factory = get_session_factory(settings)
            session = session_factory()
            verify_connected_disposable_session(
                session,
                expected_db=expected_db,
                expected_user=expected_user,
                require_ssl=True,
            )
        else:
            from backend.tests.grievance_db_support import validate_disposable_grievance_bootstrap

            bootstrap = validate_disposable_grievance_bootstrap()
            parsed_boot = make_url(bootstrap.url)
            if settings.database_url is not None and settings.database_url.get_secret_value().strip():
                parsed_app = normalize_database_url(settings.database_url)
                if (parsed_app.host, parsed_app.port, parsed_app.database, parsed_app.username) != (
                    parsed_boot.host,
                    parsed_boot.port,
                    parsed_boot.database,
                    parsed_boot.username,
                ):
                    raise RuntimeError("Refusing mismatched DATABASE_URL and TEST_DATABASE_URL targets.")
            # Bind the write session directly to the validated disposable bootstrap engine
            session = sessionmaker(bind=bootstrap.engine, autoflush=False, expire_on_commit=False)()
            verify_connected_disposable_session(
                session,
                expected_db=str(parsed_boot.database),
                expected_user=str(parsed_boot.username),
                require_ssl=False,
            )
    except Exception as exc:
        if session is not None:
            session.rollback()
            session.close()
        if bootstrap is not None:
            bootstrap.engine.dispose()
        print(f"Refusing synthetic event generation: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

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
        if bootstrap is not None:
            bootstrap.engine.dispose()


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
