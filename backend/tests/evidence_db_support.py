"""Disposable PostgreSQL 17 isolation helpers for Phase 6.3 evidence verification."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from backend.tests.grievance_db_support import _quote_ident
from backend.tests.grievance_feedback_db_support import compute_canonical_rows_digest
from backend.tests.grievance_workflow_db_support import strip_outer_transaction_wrapper
from backend.tests.notification_db_support import (
    BootstrapGrievanceDatabase,
    IsolatedGrievanceDatabase,
    apply_migration_010,
    build_role_database_url,
    cleanup_isolated_grievance_database,
    ensure_notification_runtime_role,
    provision_isolated_phase6_2_database,
    validate_disposable_grievance_bootstrap,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
MIGRATION_011_PATH = (
    _REPO_ROOT / "scripts" / "sql" / "migrations" / "011_grievance_evidence.sql"
)
ROLLBACK_011_PATH = (
    _REPO_ROOT / "scripts" / "sql" / "rollback" / "011_grievance_evidence.sql"
)
VERIFICATION_6_3_SQL_PATH = (
    _REPO_ROOT / "scripts" / "sql" / "verification" / "phase_6_3_evidence.sql"
)

EVIDENCE_RUNTIME_ROLE = "nyay_evidence_runtime"
EVIDENCE_RUNTIME_PASSWORD = "nyay_ci_evidence_runtime_only"

PHASE_6_3_EVIDENCE_TABLES: dict[str, tuple[str, str]] = {
    "grievance_attachments": (
        "SELECT id, grievance_id, uploaded_by, evidence_type, assignment_id, "
        "resolution_id, feedback_id, reopening_id, storage_bucket, storage_object_key, "
        "thumbnail_object_key, source_mime_type, source_size_bytes, source_sha256, "
        "mime_type, file_size_bytes, thumbnail_size_bytes, width, height, "
        "thumbnail_width, thumbnail_height, content_sha256, thumbnail_sha256, "
        "caption, upload_status, idempotency_key, request_fingerprint, failure_code, "
        "storage_object_written, thumbnail_object_written, pending_expires_at, "
        "created_at, updated_at, finalized_at, deleted_at, deleted_by, version "
        "FROM app.grievance_attachments ORDER BY id",
        "id,grievance_id,uploaded_by,evidence_type,assignment_id,resolution_id,feedback_id,"
        "reopening_id,storage_bucket,storage_object_key,thumbnail_object_key,"
        "source_mime_type,source_size_bytes,source_sha256,mime_type,file_size_bytes,"
        "thumbnail_size_bytes,width,height,thumbnail_width,thumbnail_height,"
        "content_sha256,thumbnail_sha256,caption,upload_status,idempotency_key,"
        "request_fingerprint,failure_code,storage_object_written,thumbnail_object_written,"
        "pending_expires_at,created_at,updated_at,finalized_at,deleted_at,deleted_by,version",
    ),
    "grievance_attachment_audit": (
        "SELECT id, attachment_id, grievance_id, event_type, actor_user_id, "
        "actor_role, variant, detail_code, occurred_at "
        "FROM app.grievance_attachment_audit ORDER BY id",
        "id,attachment_id,grievance_id,event_type,actor_user_id,actor_role,"
        "variant,detail_code,occurred_at",
    ),
}


def apply_migration_011(engine: Engine) -> None:
    sql_text = MIGRATION_011_PATH.read_text(encoding="utf-8")
    with engine.connect().execution_options(
        isolation_level="AUTOCOMMIT",
        no_parameters=True,
    ) as conn:
        conn.exec_driver_sql(sql_text)


def execute_migration_011_in_transaction(conn: Connection) -> None:
    raw_sql = MIGRATION_011_PATH.read_text(encoding="utf-8")
    body = strip_outer_transaction_wrapper(raw_sql)
    conn.exec_driver_sql(body, execution_options={"no_parameters": True})


def ensure_evidence_runtime_role(
    engine: Engine,
    *,
    role_name: str = EVIDENCE_RUNTIME_ROLE,
    password: str = EVIDENCE_RUNTIME_PASSWORD,
) -> None:
    """Create non-superuser NOBYPASSRLS role with least-privileged evidence & workflow access."""
    ensure_notification_runtime_role(engine, role_name=role_name, password=password)
    role_ident = _quote_ident(role_name)
    with engine.begin() as conn:
        conn.exec_driver_sql(
            f"GRANT EXECUTE ON FUNCTION app.is_valid_grievance_event_metadata(text, jsonb) TO {role_ident}"
        )
        conn.exec_driver_sql(
            f"GRANT SELECT, INSERT, UPDATE ON TABLE app.grievance_attachments TO {role_ident}"
        )
        conn.exec_driver_sql(
            f"GRANT SELECT, INSERT ON TABLE app.grievance_attachment_audit TO {role_ident}"
        )
        for tbl in ("grievance_attachments", "grievance_attachment_audit"):
            policy_name = f"evidence_runtime_{tbl}"
            pol_exists = conn.execute(
                text(
                    "SELECT 1 FROM pg_catalog.pg_policies "
                    "WHERE schemaname = 'app' AND tablename = :t AND policyname = :p"
                ),
                {"t": tbl, "p": policy_name},
            ).scalar_one_or_none()
            if pol_exists is None:
                conn.exec_driver_sql(
                    f"CREATE POLICY {policy_name} ON app.{tbl} "
                    f"FOR ALL TO {role_ident} USING (true) WITH CHECK (true)"
                )

        # Workflow & feedback writes needed during full end-to-end evidence tests
        for rw_tbl in (
            "grievances",
            "grievance_events",
            "grievance_assignments",
            "grievance_resolutions",
            "grievance_workflow_audit",
            "grievance_workflow_requests",
            "grievance_feedback",
            "grievance_reopenings",
            "grievance_feedback_requests",
        ):
            conn.exec_driver_sql(
                f"GRANT SELECT, INSERT, UPDATE ON TABLE app.{rw_tbl} TO {role_ident}"
            )
            pol_name = f"evidence_runtime_{rw_tbl}"
            exists = conn.execute(
                text(
                    "SELECT 1 FROM pg_catalog.pg_policies "
                    "WHERE schemaname = 'app' AND tablename = :t AND policyname = :p"
                ),
                {"t": rw_tbl, "p": pol_name},
            ).scalar_one_or_none()
            if exists is None:
                conn.exec_driver_sql(
                    f"CREATE POLICY {pol_name} ON app.{rw_tbl} "
                    f"FOR ALL TO {role_ident} USING (true) WITH CHECK (true)"
                )

        # Workflow & feedback repositories issue SELECT ... FOR UPDATE on profiles and department_memberships.
        # In PostgreSQL 17, FOR UPDATE requires UPDATE privilege and an UPDATE/ALL RLS policy.
        for lock_tbl in ("profiles", "department_memberships"):
            conn.exec_driver_sql(
                f"GRANT SELECT, UPDATE ON TABLE app.{lock_tbl} TO {role_ident}"
            )
            pol_name = f"evidence_runtime_{lock_tbl}_lock"
            exists = conn.execute(
                text(
                    "SELECT 1 FROM pg_catalog.pg_policies "
                    "WHERE schemaname = 'app' AND tablename = :t AND policyname = :p"
                ),
                {"t": lock_tbl, "p": pol_name},
            ).scalar_one_or_none()
            if exists is None:
                conn.exec_driver_sql(
                    f"CREATE POLICY {pol_name} ON app.{lock_tbl} "
                    f"FOR UPDATE TO {role_ident} USING (true) WITH CHECK (true)"
                )


def provision_isolated_phase6_3_database(
    bootstrap: BootstrapGrievanceDatabase,
) -> IsolatedGrievanceDatabase:
    isolated = provision_isolated_phase6_2_database(bootstrap)
    try:
        apply_migration_011(isolated.engine)
        ensure_evidence_runtime_role(isolated.engine)
        return isolated
    except BaseException:
        cleanup_isolated_grievance_database(bootstrap, isolated)
        raise


def collect_phase6_3_table_fingerprints(
    conn: Connection,
) -> tuple[dict[str, int], dict[str, str]]:
    counts: dict[str, int] = {}
    digests: dict[str, str] = {}
    for table_name, (sql, cols_csv) in PHASE_6_3_EVIDENCE_TABLES.items():
        if (
            conn.execute(
                text("SELECT pg_catalog.to_regclass(:reg) IS NOT NULL"),
                {"reg": f"app.{table_name}"},
            ).scalar_one()
            is False
        ):
            continue
        rows = conn.execute(text(sql)).all()
        cnt, digest = compute_canonical_rows_digest(
            table_name,
            tuple(cols_csv.split(",")),
            rows,
        )
        counts[table_name] = cnt
        digests[table_name] = digest
    return counts, digests


__all__ = [
    "EVIDENCE_RUNTIME_PASSWORD",
    "EVIDENCE_RUNTIME_ROLE",
    "MIGRATION_011_PATH",
    "PHASE_6_3_EVIDENCE_TABLES",
    "ROLLBACK_011_PATH",
    "VERIFICATION_6_3_SQL_PATH",
    "apply_migration_010",
    "apply_migration_011",
    "build_role_database_url",
    "cleanup_isolated_grievance_database",
    "collect_phase6_3_table_fingerprints",
    "ensure_evidence_runtime_role",
    "execute_migration_011_in_transaction",
    "provision_isolated_phase6_3_database",
    "validate_disposable_grievance_bootstrap",
]
