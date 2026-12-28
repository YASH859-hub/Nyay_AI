"""Disposable PostgreSQL 17 isolation, role, migration 012, and fingerprinting helpers for Phase 6.5."""

from __future__ import annotations

from pathlib import Path
import uuid

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from backend.tests.ai_checkpoint_db_support import (
    LEAST_PRIVILEGED_RUNTIME_PASSWORD,
    build_role_database_url,
    provision_isolated_phase6_database,
)
from backend.tests.grievance_db_support import (
    BootstrapGrievanceDatabase,
    IsolatedGrievanceDatabase,
    _quote_ident,
    cleanup_isolated_grievance_database,
)
from backend.tests.grievance_feedback_db_support import compute_canonical_rows_digest
from backend.tests.grievance_workflow_db_support import strip_outer_transaction_wrapper

_REPO_ROOT = Path(__file__).resolve().parents[2]
MIGRATION_010_PATH = (
    _REPO_ROOT / "scripts" / "sql" / "migrations" / "010_notification_outbox.sql"
)
MIGRATION_011_PATH = (
    _REPO_ROOT / "scripts" / "sql" / "migrations" / "011_grievance_evidence.sql"
)
MIGRATION_012_PATH = (
    _REPO_ROOT / "scripts" / "sql" / "migrations" / "012_ai_system_audit.sql"
)
ROLLBACK_012_PATH = (
    _REPO_ROOT / "scripts" / "sql" / "rollback" / "012_ai_system_audit.sql"
)
VERIFICATION_6_5_SQL_PATH = (
    _REPO_ROOT / "scripts" / "sql" / "verification" / "phase_6_5_ai_audit.sql"
)

AI_AUDIT_RUNTIME_ROLE = "nyay_ai_audit_runtime"
AI_AUDIT_RUNTIME_PASSWORD = LEAST_PRIVILEGED_RUNTIME_PASSWORD


def _apply_sql_file(engine: Engine, sql_path: Path) -> None:
    sql_text = sql_path.read_text(encoding="utf-8")
    with engine.connect().execution_options(
        isolation_level="AUTOCOMMIT",
        no_parameters=True,
    ) as conn:
        conn.exec_driver_sql(sql_text)


def apply_migration_010(engine: Engine) -> None:
    _apply_sql_file(engine, MIGRATION_010_PATH)


def apply_migration_011(engine: Engine) -> None:
    _apply_sql_file(engine, MIGRATION_011_PATH)


def apply_migration_012(engine: Engine) -> None:
    _apply_sql_file(engine, MIGRATION_012_PATH)


def apply_rollback_012(
    engine: Engine,
    *,
    allow_rollback: bool = False,
) -> None:
    raw_sql = ROLLBACK_012_PATH.read_text(encoding="utf-8")
    body = strip_outer_transaction_wrapper(raw_sql)
    with engine.begin() as conn:
        if allow_rollback:
            conn.exec_driver_sql("SET LOCAL app.allow_ai_audit_rollback = 'true'")
        conn.exec_driver_sql(body, execution_options={"no_parameters": True})


def ensure_ai_audit_runtime_role(
    engine: Engine,
    *,
    role_name: str = AI_AUDIT_RUNTIME_ROLE,
    password: str = AI_AUDIT_RUNTIME_PASSWORD,
) -> None:
    """Create non-superuser runtime role with SELECT+INSERT ONLY on AI audit tables (never UPDATE/DELETE/TRUNCATE)."""
    role_ident = _quote_ident(role_name)
    pwd_literal = "'" + password.replace("'", "''") + "'"
    with engine.begin() as conn:
        exists = conn.execute(
            text("SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = :rol"),
            {"rol": role_name},
        ).scalar_one_or_none()
        if exists is None:
            conn.exec_driver_sql(
                f"CREATE ROLE {role_ident} WITH LOGIN PASSWORD {pwd_literal} "
                "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOINHERIT BYPASSRLS"
            )
        else:
            conn.exec_driver_sql(
                f"ALTER ROLE {role_ident} WITH LOGIN PASSWORD {pwd_literal} "
                "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOINHERIT BYPASSRLS"
            )

        conn.exec_driver_sql(f"REVOKE CREATE ON SCHEMA public FROM {role_ident}")
        conn.exec_driver_sql(f"REVOKE CREATE ON SCHEMA app FROM {role_ident}")
        conn.exec_driver_sql(f"GRANT USAGE ON SCHEMA app TO {role_ident}")

        # Checkpoint R/W + checkpoint_migrations read-only
        conn.exec_driver_sql(
            f"REVOKE ALL ON TABLE app.checkpoint_migrations FROM {role_ident}"
        )
        conn.exec_driver_sql(
            f"GRANT SELECT ON TABLE app.checkpoint_migrations TO {role_ident}"
        )
        conn.exec_driver_sql(
            "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE "
            f"app.checkpoints, app.checkpoint_blobs, app.checkpoint_writes TO {role_ident}"
        )

        # AI audit tables: STRICTLY SELECT + INSERT only (never UPDATE, DELETE, TRUNCATE!)
        for audit_tbl in ("app.ai_execution_runs", "app.ai_execution_events"):
            conn.exec_driver_sql(f"REVOKE ALL ON TABLE {audit_tbl} FROM {role_ident}")
            conn.exec_driver_sql(f"GRANT SELECT, INSERT ON TABLE {audit_tbl} TO {role_ident}")

        # Read-only access to reference and grievance tables
        for ro_table in (
            "app.talukas",
            "app.department_directory",
            "app.grievance_category_master",
            "app.mock_grievance_history",
            "app.profiles",
            "app.department_memberships",
            "app.grievances",
            "app.grievance_resolutions",
            "app.grievance_feedback",
            "app.grievance_reopenings",
            "app.grievance_assignments",
            "app.grievance_history_embeddings",
        ):
            present = conn.execute(
                text("SELECT pg_catalog.to_regclass(:rel) IS NOT NULL"),
                {"rel": ro_table},
            ).scalar_one()
            if present:
                conn.exec_driver_sql(f"REVOKE ALL ON TABLE {ro_table} FROM {role_ident}")
                conn.exec_driver_sql(f"GRANT SELECT ON TABLE {ro_table} TO {role_ident}")


def provision_isolated_phase65_database(
    bootstrap: BootstrapGrievanceDatabase,
    *,
    apply_migration_012_flag: bool = True,
    create_runtime_role: bool = True,
) -> IsolatedGrievanceDatabase:
    """Create an isolated PostgreSQL 17 database with migrations 004 through 011 (+ optional 012)."""
    isolated = provision_isolated_phase6_database(
        bootstrap,
        apply_migration_005_flag=True,
        apply_migration_009_flag=True,
        create_runtime_role=False,
    )
    try:
        apply_migration_010(isolated.engine)
        apply_migration_011(isolated.engine)
        if apply_migration_012_flag:
            apply_migration_012(isolated.engine)
            if create_runtime_role:
                ensure_ai_audit_runtime_role(isolated.engine)
    except BaseException:
        cleanup_isolated_grievance_database(bootstrap, isolated)
        raise
    return isolated


PHASE_6_5_FINGERPRINT_TABLES: dict[str, tuple[str, str]] = {
    "ai_execution_runs": (
        "SELECT id, trace_id, logical_run_key, actor_type, initiating_role, "
        "workflow_track, grievance_id, orchestration_version, policy_version, started_at "
        "FROM app.ai_execution_runs ORDER BY id",
        "id,trace_id,logical_run_key,actor_type,initiating_role,workflow_track,grievance_id,orchestration_version,policy_version,started_at",
    ),
    "ai_execution_events": (
        "SELECT id, run_id, event_key, sequence_number, actor_type, agent_id, "
        "event_type, action, outcome, reason_code, policy_rule_codes, evidence_count, "
        "evidence_summary_codes, confidence, fallback_used, human_review_required, "
        "abstained, duration_ms, model_name, model_version, input_token_count, "
        "output_token_count, created_at "
        "FROM app.ai_execution_events ORDER BY run_id, sequence_number, id",
        "id,run_id,event_key,sequence_number,actor_type,agent_id,event_type,action,outcome,reason_code,policy_rule_codes,evidence_count,evidence_summary_codes,confidence,fallback_used,human_review_required,abstained,duration_ms,model_name,model_version,input_token_count,output_token_count,created_at",
    ),
}


def collect_phase65_table_fingerprints(
    conn: Connection,
) -> tuple[dict[str, int], dict[str, str]]:
    """Collect canonical counts and SHA-256 digests for Migration 012 audit tables."""
    counts: dict[str, int] = {}
    digests: dict[str, str] = {}
    for table_name, (query_sql, col_csv) in PHASE_6_5_FINGERPRINT_TABLES.items():
        present = (
            conn.execute(
                text("SELECT pg_catalog.to_regclass(:rel)"),
                {"rel": f"app.{table_name}"},
            ).scalar_one()
            is not None
        )
        if not present:
            continue
        rows = conn.execute(text(query_sql)).all()
        counts[table_name] = len(rows)
        digests[table_name] = compute_canonical_rows_digest(
            table_name=f"app.{table_name}",
            column_csv=col_csv,
            rows=rows,
        )
    return counts, digests


__all__ = [
    "AI_AUDIT_RUNTIME_PASSWORD",
    "AI_AUDIT_RUNTIME_ROLE",
    "MIGRATION_012_PATH",
    "PHASE_6_5_FINGERPRINT_TABLES",
    "ROLLBACK_012_PATH",
    "VERIFICATION_6_5_SQL_PATH",
    "apply_migration_010",
    "apply_migration_011",
    "apply_migration_012",
    "apply_rollback_012",
    "build_role_database_url",
    "collect_phase65_table_fingerprints",
    "ensure_ai_audit_runtime_role",
    "provision_isolated_phase65_database",
]
