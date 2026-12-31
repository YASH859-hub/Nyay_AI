"""CLI worker for dry-run inspection and bounded deletion of expired/failed evidence."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
import sys

from backend.app.core.config import get_settings
from backend.app.database.session import get_session_factory
from backend.app.services.evidence import EvidenceService
from backend.app.storage.supabase_storage import SupabaseStorageAdapter


def _open_session():
    factory = get_session_factory()

    @contextmanager
    def _ctx():
        session = factory()
        try:
            yield session
        except BaseException:
            session.rollback()
            raise
        finally:
            session.close()

    return _ctx


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Reconcile expired or failed grievance evidence reservations safely (dry-run default)."
    )
    parser.add_argument(
        "--confirm-delete",
        action="store_true",
        help="Explicit opt-in required to delete expired/failed storage objects and mark DELETED.",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=None,
        help="Maximum rows evaluated in one pass (defaults to EVIDENCE_CLEANUP_BATCH_SIZE).",
    )
    parser.add_argument(
        "--ready-retention-seconds",
        type=int,
        default=None,
        help="Age threshold in seconds for abandoned unlinked READY evidence cleanup (defaults to EVIDENCE_READY_RETENTION_SECONDS).",
    )
    args = parser.parse_args(argv)

    if args.batch_size is not None and (args.batch_size <= 0 or args.batch_size > 500):
        print("Refusing cleanup: --batch-size must be between 1 and 500.", file=sys.stderr)
        return 2
    if args.ready_retention_seconds is not None and (
        args.ready_retention_seconds < 60 or args.ready_retention_seconds > 2592000
    ):
        print(
            "Refusing cleanup: --ready-retention-seconds must be between 60 and 2592000.",
            file=sys.stderr,
        )
        return 2

    settings = get_settings()
    if args.confirm_delete:
        try:
            supabase_url, secret_key, _ = settings.require_evidence_storage_credentials()
        except ValueError as exc:
            print(f"Refusing cleanup delete: {exc}", file=sys.stderr)
            return 2
        storage = SupabaseStorageAdapter(
            supabase_url=supabase_url,
            secret_key=secret_key,
            connect_timeout_seconds=settings.evidence_storage_connect_timeout_seconds,
            read_timeout_seconds=settings.evidence_storage_read_timeout_seconds,
        )
    else:
        storage = None

    try:
        service = EvidenceService(_open_session(), storage=storage, settings=settings)
        summary = service.cleanup_expired_and_failed(
            confirm_delete=args.confirm_delete,
            batch_size=args.batch_size,
            ready_retention_seconds=args.ready_retention_seconds,
        )
        summary_out = {
            "mode": "delete" if args.confirm_delete else "dry-run",
            **summary,
        }
        print(json.dumps(summary_out, indent=2))
        return 0 if summary["storage_errors"] == 0 else 1
    finally:
        if storage is not None:
            storage.close()


if __name__ == "__main__":
    raise SystemExit(main())
