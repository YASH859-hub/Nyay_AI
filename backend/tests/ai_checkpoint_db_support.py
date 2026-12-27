"""Disposable PostgreSQL 17 isolation, role, migration, and fingerprinting helpers for Phase 6."""

from __future__ import annotations

from datetime import UTC, datetime
import hashlib
import json
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus
import uuid

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine, make_url

from backend.tests.grievance_db_support import (
    BootstrapGrievanceDatabase,
    IsolatedGrievanceDatabase,
    _quote_ident,
    cleanup_isolated_grievance_database,
    provision_isolated_grievance_database,
    validate_disposable_grievance_bootstrap,
)
from backend.tests.grievance_feedback_db_support import (
    apply_migration_008,
    compute_canonical_rows_digest,
)
from backend.tests.grievance_workflow_db_support import (
    apply_migration_007,
    strip_outer_transaction_wrapper,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
INIT_PHASE_6_SQL_PATH = (
    _REPO_ROOT / "scripts" / "sql" / "test" / "init_phase_6_test.sql"
)
MIGRATION_005_PATH = (
    _REPO_ROOT / "scripts" / "sql" / "migrations" / "005_history_embeddings.sql"
)
MIGRATION_009_PATH = (
    _REPO_ROOT / "scripts" / "sql" / "migrations" / "009_ai_checkpoints.sql"
)
ROLLBACK_009_PATH = (
    _REPO_ROOT / "scripts" / "sql" / "rollback" / "009_ai_checkpoints.sql"
)
VERIFICATION_6_SQL_PATH = (
    _REPO_ROOT / "scripts" / "sql" / "verification" / "phase_6_ai_checkpoints.sql"
)

LEAST_PRIVILEGED_RUNTIME_ROLE = "nyay_ai_runtime"
LEAST_PRIVILEGED_RUNTIME_PASSWORD = "nyay_ci_ai_runtime_only"


def apply_init_phase_6_sql(engine: Engine) -> None:
    sql_text = INIT_PHASE_6_SQL_PATH.read_text(encoding="utf-8")
    with engine.connect().execution_options(
        isolation_level="AUTOCOMMIT",
        no_parameters=True,
    ) as conn:
        conn.exec_driver_sql(sql_text)


def apply_migration_005(engine: Engine) -> None:
    sql_text = MIGRATION_005_PATH.read_text(encoding="utf-8")
    with engine.connect().execution_options(
        isolation_level="AUTOCOMMIT",
        no_parameters=True,
    ) as conn:
        conn.exec_driver_sql(sql_text)


def apply_migration_009(engine: Engine) -> None:
    sql_text = MIGRATION_009_PATH.read_text(encoding="utf-8")
    with engine.connect().execution_options(
        isolation_level="AUTOCOMMIT",
        no_parameters=True,
    ) as conn:
        conn.exec_driver_sql(sql_text)


def execute_migration_009_in_transaction(conn: Connection) -> None:
    """Execute static Migration 009 body inside caller's active transaction."""
    raw_sql = MIGRATION_009_PATH.read_text(encoding="utf-8")
    migration_body = strip_outer_transaction_wrapper(raw_sql)
    conn.exec_driver_sql(
        migration_body,
        execution_options={"no_parameters": True},
    )


def build_role_database_url(
    base_url: str,
    *,
    username: str,
    password: str,
) -> str:
    parsed = make_url(base_url)
    return parsed.set(
        drivername="postgresql+psycopg",
        username=username,
        password=password,
    ).render_as_string(hide_password=False)


def ensure_least_privileged_runtime_role(
    engine: Engine,
    *,
    role_name: str = LEAST_PRIVILEGED_RUNTIME_ROLE,
    password: str = LEAST_PRIVILEGED_RUNTIME_PASSWORD,
    grant_bypassrls: bool = True,
) -> None:
    """Create non-superuser runtime role with checkpoint R/W and read-only reference/grievance access."""
    role_ident = _quote_ident(role_name)
    pwd_literal = "'" + password.replace("'", "''") + "'"
    rls_attr = "BYPASSRLS" if grant_bypassrls else "NOBYPASSRLS"
    with engine.begin() as conn:
        exists = conn.execute(
            text("SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = :rol"),
            {"rol": role_name},
        ).scalar_one_or_none()
        if exists is None:
            conn.exec_driver_sql(
                f"CREATE ROLE {role_ident} WITH LOGIN PASSWORD {pwd_literal} "
                f"NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOINHERIT {rls_attr}"
            )
        else:
            conn.exec_driver_sql(
                f"ALTER ROLE {role_ident} WITH LOGIN PASSWORD {pwd_literal} "
                f"NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOINHERIT {rls_attr}"
            )

        # Grant USAGE (never CREATE) on app & extensions; revoke CREATE on public.
        conn.exec_driver_sql(f"REVOKE CREATE ON SCHEMA public FROM {role_ident}")
        conn.exec_driver_sql(f"REVOKE CREATE ON SCHEMA app FROM {role_ident}")
        conn.exec_driver_sql(f"GRANT USAGE ON SCHEMA app TO {role_ident}")
        if conn.execute(
            text("SELECT 1 FROM pg_catalog.pg_namespace WHERE nspname = 'extensions'")
        ).scalar_one_or_none():
            conn.exec_driver_sql(f"REVOKE CREATE ON SCHEMA extensions FROM {role_ident}")
            conn.exec_driver_sql(f"GRANT USAGE ON SCHEMA extensions TO {role_ident}")

        # Checkpoint operational rights ONLY on checkpoints/blobs/writes + SELECT on checkpoint_migrations.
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

        # Read-only reference / history / operational tables used during Phase 6 AI execution.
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


def provision_isolated_phase6_database(
    bootstrap: BootstrapGrievanceDatabase,
    *,
    apply_migration_005_flag: bool = True,
    apply_migration_009_flag: bool = True,
    create_runtime_role: bool = True,
) -> IsolatedGrievanceDatabase:
    """Create an isolated PostgreSQL 17 database with 004+(005)+006+007+008+(009)."""
    isolated = provision_isolated_grievance_database(
        bootstrap,
        apply_migration_006=True,
    )
    try:
        apply_init_phase_6_sql(isolated.engine)
        if apply_migration_005_flag:
            apply_migration_005(isolated.engine)
        apply_migration_007(isolated.engine)
        apply_migration_008(isolated.engine)
        if apply_migration_009_flag:
            apply_migration_009(isolated.engine)
            if create_runtime_role:
                ensure_least_privileged_runtime_role(isolated.engine)
    except BaseException:
        cleanup_isolated_grievance_database(bootstrap, isolated)
        raise
    return isolated


PHASE_6_FINGERPRINT_TABLES: dict[str, tuple[str, str]] = {
    "checkpoint_migrations": (
        "SELECT v FROM app.checkpoint_migrations ORDER BY v",
        "v",
    ),
    "checkpoints": (
        "SELECT thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id, type, "
        "pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(checkpoint::text, 'UTF8')), 'hex'), "
        "pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(metadata::text, 'UTF8')), 'hex') "
        "FROM app.checkpoints ORDER BY thread_id, checkpoint_ns, checkpoint_id",
        "thread_id,checkpoint_ns,checkpoint_id,parent_checkpoint_id,type,checkpoint_sha256,metadata_sha256",
    ),
    "checkpoint_blobs": (
        "SELECT thread_id, checkpoint_ns, channel, version, type, "
        "CASE WHEN blob IS NULL THEN 'NULL' ELSE pg_catalog.encode(pg_catalog.sha256(blob), 'hex') END "
        "FROM app.checkpoint_blobs ORDER BY thread_id, checkpoint_ns, channel, version",
        "thread_id,checkpoint_ns,channel,version,type,blob_sha256",
    ),
    "checkpoint_writes": (
        "SELECT thread_id, checkpoint_ns, checkpoint_id, task_id, idx, channel, type, task_path, "
        "pg_catalog.encode(pg_catalog.sha256(blob), 'hex') "
        "FROM app.checkpoint_writes ORDER BY thread_id, checkpoint_ns, checkpoint_id, task_id, idx",
        "thread_id,checkpoint_ns,checkpoint_id,task_id,idx,channel,type,task_path,blob_sha256",
    ),
    "grievance_history_embeddings": (
        "SELECT id, grievance_id, embedding_model, model_version, preprocessing_version, "
        "embedding_dimension, content_hash, created_at, updated_at, "
        "pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(embedding::text, 'UTF8')), 'hex') "
        "FROM app.grievance_history_embeddings ORDER BY id",
        "id,grievance_id,embedding_model,model_version,preprocessing_version,embedding_dimension,content_hash,created_at,updated_at,embedding_sha256",
    ),
}


def collect_phase6_table_fingerprints(
    conn: Connection,
) -> tuple[dict[str, int], dict[str, str]]:
    """Collect canonical counts and SHA-256 digests without returning raw blobs, vectors, or PII."""
    counts: dict[str, int] = {}
    digests: dict[str, str] = {}
    for table_name, (query_sql, col_csv) in PHASE_6_FINGERPRINT_TABLES.items():
        present = (
            conn.execute(
                text("SELECT pg_catalog.to_regclass(:rel)"),
                {"rel": f"app.{table_name}"},
            ).scalar_one_or_none()
            is not None
        )
        cols = col_csv.split(",")
        if not present:
            counts[table_name] = -1
            digests[table_name] = hashlib.sha256(
                json.dumps(
                    {"table": table_name, "columns": cols, "present": False},
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest()
            continue
        rows = conn.execute(text(query_sql)).all()
        cnt, digest = compute_canonical_rows_digest(table_name, cols, rows)
        counts[table_name] = cnt
        digests[table_name] = digest
    return counts, digests


__all__ = [
    "BootstrapGrievanceDatabase",
    "INIT_PHASE_6_SQL_PATH",
    "IsolatedGrievanceDatabase",
    "LEAST_PRIVILEGED_RUNTIME_PASSWORD",
    "LEAST_PRIVILEGED_RUNTIME_ROLE",
    "MIGRATION_005_PATH",
    "MIGRATION_009_PATH",
    "ROLLBACK_009_PATH",
    "VERIFICATION_6_SQL_PATH",
    "apply_init_phase_6_sql",
    "apply_migration_005",
    "apply_migration_009",
    "build_role_database_url",
    "cleanup_isolated_grievance_database",
    "collect_phase6_table_fingerprints",
    "ensure_least_privileged_runtime_role",
    "execute_migration_009_in_transaction",
    "provision_isolated_phase6_database",
    "validate_disposable_grievance_bootstrap",
]
