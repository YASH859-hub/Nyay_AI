"""Disposable PostgreSQL 17 isolation helpers for Phase 6.3 evidence verification."""

from __future__ import annotations

from pathlib import Path
from uuid import UUID

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine

from backend.tests.grievance_db_support import _quote_ident
from backend.tests.grievance_feedback_db_support import compute_canonical_rows_digest
from backend.tests.grievance_workflow_db_support import strip_outer_transaction_wrapper
from backend.tests.notification_db_support import (
    BootstrapGrievanceDatabase,
    IsolatedGrievanceDatabase,
    NOTIFY_RUNTIME_ROLE,
    apply_migration_010,
    build_role_database_url,
    build_role_policy_name,
    cleanup_isolated_grievance_database,
    ensure_notification_runtime_role,
    ensure_role_table_policy,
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
        "storage_object_written, thumbnail_object_written, upload_attempt_id, "
        "processing_lease_expires_at, pending_expires_at, created_at, updated_at, "
        "finalized_at, deleted_at, deleted_by, version "
        "FROM app.grievance_attachments ORDER BY id",
        "id,grievance_id,uploaded_by,evidence_type,assignment_id,resolution_id,feedback_id,"
        "reopening_id,storage_bucket,storage_object_key,thumbnail_object_key,"
        "source_mime_type,source_size_bytes,source_sha256,mime_type,file_size_bytes,"
        "thumbnail_size_bytes,width,height,thumbnail_width,thumbnail_height,"
        "content_sha256,thumbnail_sha256,caption,upload_status,idempotency_key,"
        "request_fingerprint,failure_code,storage_object_written,thumbnail_object_written,"
        "upload_attempt_id,processing_lease_expires_at,pending_expires_at,created_at,"
        "updated_at,finalized_at,deleted_at,deleted_by,version",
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
        ensure_role_table_policy(
            conn,
            table_name="grievance_attachments",
            role_name=role_name,
            policy_name=build_role_policy_name("ev", role_name, "grievance_attachments"),
            cmd="ALL",
            using_expr="true",
            with_check_expr="true",
        )
        # Audit table is append-only (SELECT + INSERT only)
        ensure_role_table_policy(
            conn,
            table_name="grievance_attachment_audit",
            role_name=role_name,
            policy_name=build_role_policy_name("ev_sel", role_name, "grievance_attachment_audit"),
            cmd="SELECT",
            using_expr="true",
        )
        ensure_role_table_policy(
            conn,
            table_name="grievance_attachment_audit",
            role_name=role_name,
            policy_name=build_role_policy_name("ev_ins", role_name, "grievance_attachment_audit"),
            cmd="INSERT",
            with_check_expr="true",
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
            rw_ident = _quote_ident(rw_tbl)
            conn.exec_driver_sql(
                f"GRANT SELECT, INSERT, UPDATE ON TABLE app.{rw_ident} TO {role_ident}"
            )
            ensure_role_table_policy(
                conn,
                table_name=rw_tbl,
                role_name=role_name,
                policy_name=build_role_policy_name("ev_rw", role_name, rw_tbl),
                cmd="ALL",
                using_expr="true",
                with_check_expr="true",
            )

        # Workflow & feedback repositories issue SELECT ... FOR UPDATE on profiles and department_memberships.
        # In PostgreSQL 17, FOR UPDATE requires UPDATE privilege and an UPDATE/ALL RLS policy,
        # while SELECT visibility is provided by ensure_notification_runtime_role() under a role-specific name.
        for lock_tbl in ("profiles", "department_memberships"):
            lock_ident = _quote_ident(lock_tbl)
            conn.exec_driver_sql(
                f"GRANT SELECT, UPDATE ON TABLE app.{lock_ident} TO {role_ident}"
            )
            ensure_role_table_policy(
                conn,
                table_name=lock_tbl,
                role_name=role_name,
                policy_name=build_role_policy_name("ev_lck", role_name, lock_tbl),
                cmd="UPDATE",
                using_expr="true",
                with_check_expr="true",
            )


def verify_evidence_runtime_preflight(
    isolated: IsolatedGrievanceDatabase,
    *,
    citizen_id: UUID,
    officer_user_id: UUID,
    supervisor_user_id: UUID,
    role_name: str = EVIDENCE_RUNTIME_ROLE,
    password: str = EVIDENCE_RUNTIME_PASSWORD,
) -> dict[str, object]:
    """Validate runtime isolation and RLS row visibility using the REAL evidence runtime role."""
    with isolated.engine.connect() as admin_conn:
        for check_role in (NOTIFY_RUNTIME_ROLE, role_name):
            role_row = admin_conn.execute(
                text(
                    "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb, rolinherit "
                    "FROM pg_catalog.pg_roles WHERE rolname = :r"
                ),
                {"r": check_role},
            ).first()
            if role_row is None:
                raise RuntimeError(f"Runtime role preflight failed: missing role {check_role!r}.")
            if any(bool(flag) for flag in role_row):
                raise RuntimeError(
                    f"Runtime role preflight failed: role {check_role!r} has elevated attributes."
                )

        # Ensure client roles retain zero direct evidence privileges
        client_leak = admin_conn.execute(
            text(
                "SELECT EXISTS ("
                "  SELECT 1 FROM (VALUES ('grievance_attachments'), ('grievance_attachment_audit')) AS t(tbl) "
                "  JOIN pg_catalog.pg_roles r ON r.rolname IN ('anon', 'authenticated') "
                "  WHERE pg_catalog.has_table_privilege(r.rolname, 'app.' || t.tbl, 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER') "
                "     OR pg_catalog.has_any_column_privilege(r.rolname, 'app.' || t.tbl, 'SELECT,INSERT,UPDATE,REFERENCES')"
                ")"
            )
        ).scalar_one()
        if bool(client_leak):
            raise RuntimeError("Runtime preflight failed: client role evidence privileges detected.")

    rt_url = build_role_database_url(isolated.url, username=role_name, password=password)
    rt_engine = create_engine(rt_url, pool_pre_ping=True)
    try:
        with rt_engine.connect() as conn:
            cur_user = conn.execute(text("SELECT current_user")).scalar_one()
            if cur_user != role_name:
                raise RuntimeError("Runtime preflight failed: unexpected current_user.")

            cit = conn.execute(
                text(
                    "SELECT platform_role, is_active, display_name, preferred_language, taluka_name "
                    "FROM app.profiles WHERE id = :uid"
                ),
                {"uid": citizen_id},
            ).first()
            if cit is None:
                raise RuntimeError(
                    "Runtime preflight failed: citizen profile invisible to evidence runtime (RLS/grant issue)."
                )
            if cit[0] != "CITIZEN" or not bool(cit[1]) or not cit[2] or not cit[3] or not cit[4]:
                raise RuntimeError(
                    "Runtime preflight failed: citizen profile fixture is inactive or incomplete."
                )

            taluka_cnt = int(conn.execute(text("SELECT COUNT(*) FROM app.talukas")).scalar_one())
            cat_cnt = int(conn.execute(text("SELECT COUNT(*) FROM app.grievance_category_master")).scalar_one())
            dept_cnt = int(conn.execute(text("SELECT COUNT(*) FROM app.department_directory")).scalar_one())
            if taluka_cnt < 1 or cat_cnt < 1 or dept_cnt < 1:
                raise RuntimeError("Runtime preflight failed: reference tables invisible to evidence runtime.")

            mem_roles = {
                (r[0], r[1], bool(r[2]))
                for r in conn.execute(
                    text(
                        "SELECT user_id, department_role, is_active "
                        "FROM app.department_memberships WHERE user_id IN (:off_id, :sup_id)"
                    ),
                    {"off_id": officer_user_id, "sup_id": supervisor_user_id},
                ).all()
            }
            if (officer_user_id, "OFFICER", True) not in mem_roles:
                raise RuntimeError("Runtime preflight failed: officer membership invisible to evidence runtime.")
            if (supervisor_user_id, "SUPERVISOR", True) not in mem_roles:
                raise RuntimeError("Runtime preflight failed: supervisor membership invisible to evidence runtime.")

            return {
                "runtime_user": cur_user,
                "taluka_count": taluka_cnt,
                "category_count": cat_cnt,
                "department_count": dept_cnt,
                "citizen_visible": True,
                "memberships_visible": True,
            }
    finally:
        rt_engine.dispose()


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
    "verify_evidence_runtime_preflight",
]
