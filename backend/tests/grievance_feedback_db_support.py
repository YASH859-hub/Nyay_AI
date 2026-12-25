from __future__ import annotations

from pathlib import Path

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from backend.tests.grievance_workflow_db_support import (
    BootstrapGrievanceDatabase,
    IsolatedGrievanceDatabase,
    apply_migration_007,
    capture_workflow_db_fingerprint,
    cleanup_isolated_grievance_database,
    provision_isolated_workflow_database,
    strip_outer_transaction_wrapper,
    validate_disposable_grievance_bootstrap,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
MIGRATION_008_PATH = (
    _REPO_ROOT / "scripts" / "sql" / "migrations" / "008_grievance_feedback.sql"
)
ROLLBACK_008_PATH = (
    _REPO_ROOT / "scripts" / "sql" / "rollback" / "008_grievance_feedback.sql"
)
VERIFICATION_5C_SQL_PATH = (
    _REPO_ROOT / "scripts" / "sql" / "verification" / "phase_5c_grievance_feedback.sql"
)


def apply_migration_008(engine: Engine) -> None:
    sql_text = MIGRATION_008_PATH.read_text(encoding="utf-8")
    with engine.connect().execution_options(
        isolation_level="AUTOCOMMIT",
        no_parameters=True,
    ) as conn:
        conn.exec_driver_sql(sql_text)


def execute_migration_008_in_transaction(conn: Connection) -> None:
    """Execute static migration 008 body inside caller's active transaction using raw driver SQL."""
    raw_sql = MIGRATION_008_PATH.read_text(encoding="utf-8")
    migration_body = strip_outer_transaction_wrapper(raw_sql)
    conn.exec_driver_sql(
        migration_body,
        execution_options={"no_parameters": True},
    )


def provision_isolated_feedback_database(
    bootstrap: BootstrapGrievanceDatabase,
    *,
    apply_migration_008_flag: bool = True,
) -> IsolatedGrievanceDatabase:
    isolated = provision_isolated_workflow_database(
        bootstrap,
        apply_migration_007_flag=True,
    )
    if apply_migration_008_flag:
        try:
            apply_migration_008(isolated.engine)
        except BaseException:
            cleanup_isolated_grievance_database(bootstrap, isolated)
            raise
    return isolated


def capture_feedback_db_fingerprint(engine: Engine) -> dict[str, object]:
    """Capture aggregate Phase 5A + 5B + 5C counts without exposing PII or sensitive text."""
    base = capture_workflow_db_fingerprint(engine)
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        extra = conn.execute(
            text(
                """
                SELECT
                    CASE WHEN to_regclass('app.grievance_feedback') IS NOT NULL
                         THEN (SELECT count(*) FROM app.grievance_feedback) ELSE -1 END AS grievance_feedback,
                    CASE WHEN to_regclass('app.grievance_reopenings') IS NOT NULL
                         THEN (SELECT count(*) FROM app.grievance_reopenings) ELSE -1 END AS grievance_reopenings,
                    CASE WHEN to_regclass('app.grievance_feedback_requests') IS NOT NULL
                         THEN (SELECT count(*) FROM app.grievance_feedback_requests) ELSE -1 END AS grievance_feedback_requests
                """
            )
        ).mappings().one()
    counts = dict(base["counts"])  # type: ignore[arg-type]
    counts.update({key: int(val) for key, val in extra.items()})
    return {
        "database": base["database"],
        "counts": counts,
    }


__all__ = [
    "BootstrapGrievanceDatabase",
    "IsolatedGrievanceDatabase",
    "MIGRATION_008_PATH",
    "ROLLBACK_008_PATH",
    "VERIFICATION_5C_SQL_PATH",
    "apply_migration_007",
    "apply_migration_008",
    "capture_feedback_db_fingerprint",
    "capture_workflow_db_fingerprint",
    "cleanup_isolated_grievance_database",
    "execute_migration_008_in_transaction",
    "provision_isolated_feedback_database",
    "strip_outer_transaction_wrapper",
    "validate_disposable_grievance_bootstrap",
]
