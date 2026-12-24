from __future__ import annotations

from pathlib import Path

from sqlalchemy import text
from sqlalchemy.engine import Engine

from backend.tests.grievance_db_support import (
    BootstrapGrievanceDatabase,
    IsolatedGrievanceDatabase,
    capture_grievance_db_fingerprint,
    cleanup_isolated_grievance_database,
    provision_isolated_grievance_database,
    validate_disposable_grievance_bootstrap,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
MIGRATION_007_PATH = (
    _REPO_ROOT / "scripts" / "sql" / "migrations" / "007_grievance_workflow.sql"
)
ROLLBACK_007_PATH = (
    _REPO_ROOT / "scripts" / "sql" / "rollback" / "007_grievance_workflow.sql"
)
VERIFICATION_5B_SQL_PATH = (
    _REPO_ROOT / "scripts" / "sql" / "verification" / "phase_5b_grievance_workflow.sql"
)


def apply_migration_007(engine: Engine) -> None:
    sql_text = MIGRATION_007_PATH.read_text(encoding="utf-8")
    with engine.connect().execution_options(
        isolation_level="AUTOCOMMIT",
        no_parameters=True,
    ) as conn:
        conn.exec_driver_sql(sql_text)


def provision_isolated_workflow_database(
    bootstrap: BootstrapGrievanceDatabase,
    *,
    apply_migration_007_flag: bool = True,
) -> IsolatedGrievanceDatabase:
    isolated = provision_isolated_grievance_database(
        bootstrap,
        apply_migration_006=True,
    )
    if apply_migration_007_flag:
        try:
            apply_migration_007(isolated.engine)
        except BaseException:
            cleanup_isolated_grievance_database(bootstrap, isolated)
            raise
    return isolated


def capture_workflow_db_fingerprint(engine: Engine) -> dict[str, object]:
    """Capture aggregate Phase 5A + 5B counts without exposing PII or sensitive content."""
    base = capture_grievance_db_fingerprint(engine)
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        extra = conn.execute(
            text(
                """
                SELECT
                    CASE WHEN to_regclass('app.grievance_assignments') IS NOT NULL
                         THEN (SELECT count(*) FROM app.grievance_assignments) ELSE -1 END AS grievance_assignments,
                    CASE WHEN to_regclass('app.grievance_resolutions') IS NOT NULL
                         THEN (SELECT count(*) FROM app.grievance_resolutions) ELSE -1 END AS grievance_resolutions,
                    CASE WHEN to_regclass('app.grievance_workflow_audit') IS NOT NULL
                         THEN (SELECT count(*) FROM app.grievance_workflow_audit) ELSE -1 END AS grievance_workflow_audit,
                    CASE WHEN to_regclass('app.grievance_workflow_requests') IS NOT NULL
                         THEN (SELECT count(*) FROM app.grievance_workflow_requests) ELSE -1 END AS grievance_workflow_requests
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
    "MIGRATION_007_PATH",
    "ROLLBACK_007_PATH",
    "VERIFICATION_5B_SQL_PATH",
    "apply_migration_007",
    "capture_grievance_db_fingerprint",
    "capture_workflow_db_fingerprint",
    "cleanup_isolated_grievance_database",
    "provision_isolated_workflow_database",
    "validate_disposable_grievance_bootstrap",
]
