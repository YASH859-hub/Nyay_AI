from __future__ import annotations

import ipaddress
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, URL, make_url

EXPECTED_VECTOR_DATABASE = "nyay_vector_test"
EXPECTED_VECTOR_MARKER = "nyay_vector_test_v1"
EXPECTED_VECTOR_ROLE = "nyay_vector_test"
EXPECTED_VECTOR_PORT = 54330
ROOT = Path(__file__).resolve().parents[2]
VECTOR_MIGRATION_PATH = (
    ROOT / "scripts" / "sql" / "migrations" / "005_history_embeddings.sql"
)

_LIBPQ_OVERRIDE_VARS = (
    "PGHOST",
    "PGHOSTADDR",
    "PGPORT",
    "PGDATABASE",
    "PGUSER",
    "PGPASSWORD",
    "PGSERVICE",
    "PGSERVICEFILE",
    "PGOPTIONS",
)


def vector_verifier_output_is_healthy(output: str) -> bool:
    if not re.search(r"(?m)^FINAL RESULT\s+PASS\s*$", output):
        return False
    if not re.search(r"(?m)^Infrastructure readiness\s+PASS\s*$", output):
        return False
    return not re.search(r"(?m)^.+\s+(?:FAIL|SKIPPED)(?:\s+\(.*\))?\s*$", output)


def vector_verifier_output_failed_check(output: str, label: str) -> bool:
    line = re.compile(
        r"(?m)^" + re.escape(label) + r"\s+FAIL(?:\s+\(.*\))?\s*$"
    )
    final_failed = re.search(r"(?m)^FINAL RESULT\s+FAIL\s*$", output)
    return bool(line.search(output) and final_failed)


@dataclass(frozen=True)
class DisposableVectorDatabaseTarget:
    url: URL
    engine: Engine

    @property
    def verifier_database_url(self) -> str:
        return self.url.render_as_string(hide_password=False)


@dataclass(frozen=True)
class VectorSchemaState:
    status: str  # "fresh", "initialized", "partial"
    table_exists: bool
    function_exists: bool
    index_exists: bool


def require_disposable_vector_database(*, allow_skip: bool = True) -> URL:
    raw = os.getenv("TEST_VECTOR_DATABASE_URL")
    if not raw:
        if allow_skip:
            pytest.skip("TEST_VECTOR_DATABASE_URL is not configured.")
        raise RuntimeError("TEST_VECTOR_DATABASE_URL is required.")

    url = make_url(raw)
    if url.drivername != "postgresql+psycopg":
        raise RuntimeError("TEST_VECTOR_DATABASE_URL must use PostgreSQL Psycopg 3.")
    if url.query:
        raise RuntimeError(
            "TEST_VECTOR_DATABASE_URL must not use query or service overrides."
        )
    if url.host in {"localhost", "::1"}:
        raise RuntimeError("TEST_VECTOR_DATABASE_URL must use 127.0.0.1.")
    if url.host != "127.0.0.1":
        raise RuntimeError(
            "TEST_VECTOR_DATABASE_URL must use explicit loopback 127.0.0.1."
        )
    try:
        if not ipaddress.ip_address(url.host).is_loopback:
            raise RuntimeError("TEST_VECTOR_DATABASE_URL must use a loopback host.")
    except ValueError as exc:
        raise RuntimeError("TEST_VECTOR_DATABASE_URL must use a loopback host.") from exc

    if url.port != EXPECTED_VECTOR_PORT:
        raise RuntimeError(
            "TEST_VECTOR_DATABASE_URL must use the disposable vector port 54330."
        )
    if url.database != EXPECTED_VECTOR_DATABASE:
        raise RuntimeError(
            "TEST_VECTOR_DATABASE_URL uses an unexpected test database name."
        )
    if url.username != EXPECTED_VECTOR_ROLE:
        raise RuntimeError("TEST_VECTOR_DATABASE_URL uses an unexpected test user.")
    if os.getenv("TEST_VECTOR_DISPOSABLE_MUTATION", "").lower() != "true":
        raise RuntimeError("TEST_VECTOR_DISPOSABLE_MUTATION=true is required.")
    if os.getenv("TEST_VECTOR_DATABASE_MARKER") != EXPECTED_VECTOR_MARKER:
        raise RuntimeError(
            "TEST_VECTOR_DATABASE_MARKER=nyay_vector_test_v1 is required."
        )
    return url


def validate_disposable_vector_connection(
    engine: Engine,
    *,
    expected_database: str = EXPECTED_VECTOR_DATABASE,
    expected_role: str = EXPECTED_VECTOR_ROLE,
    expected_marker: str = EXPECTED_VECTOR_MARKER,
) -> None:
    with engine.connect() as guard:
        marker_rows = (
            guard.execute(text("SELECT marker FROM app.test_environment_marker"))
            .scalars()
            .all()
        )
        current_database = guard.execute(text("SELECT current_database()")).scalar_one()
        current_role = guard.execute(text("SELECT current_user")).scalar_one()
    if marker_rows != [expected_marker]:
        raise RuntimeError(
            "Server-side disposable vector marker is missing or mismatched."
        )
    if current_database != expected_database:
        raise RuntimeError(
            "Connected database does not match the disposable vector target."
        )
    if current_role != expected_role:
        raise RuntimeError("Unexpected disposable vector database role.")


def open_validated_disposable_vector_database() -> DisposableVectorDatabaseTarget:
    url = require_disposable_vector_database(allow_skip=False)
    engine = create_engine(url, pool_pre_ping=True)
    try:
        validate_disposable_vector_connection(engine)
        return DisposableVectorDatabaseTarget(url=url, engine=engine)
    except BaseException:
        engine.dispose()
        raise


def inspect_vector_schema_state(engine: Engine) -> VectorSchemaState:
    with engine.connect() as conn:
        row = conn.execute(
            text("""
                SELECT
                    pg_catalog.to_regclass('app.grievance_history_embeddings') IS NOT NULL AS table_exists,
                    pg_catalog.to_regprocedure('app.set_history_embeddings_updated_at()') IS NOT NULL AS function_exists,
                    pg_catalog.to_regclass('app.grievance_history_embeddings_contract_lookup_idx') IS NOT NULL AS index_exists
            """)
        ).one()
    table_exists = bool(row.table_exists)
    function_exists = bool(row.function_exists)
    index_exists = bool(row.index_exists)
    flags = (table_exists, function_exists, index_exists)
    if all(flags):
        status = "initialized"
    elif not any(flags):
        status = "fresh"
    else:
        status = "partial"
    return VectorSchemaState(
        status=status,
        table_exists=table_exists,
        function_exists=function_exists,
        index_exists=index_exists,
    )


def _verify_required_prerequisites(engine: Engine) -> None:
    with engine.connect() as conn:
        pg_version = conn.execute(
            text("SELECT current_setting('server_version_num')::integer")
        ).scalar_one()
        if int(pg_version) < 170000:
            raise RuntimeError("PostgreSQL 17 or newer is required for vector tests.")
        has_vector = conn.execute(
            text("SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_extension WHERE extname = 'vector')")
        ).scalar_one()
        if not has_vector:
            raise RuntimeError("pgvector extension is not installed in the vector database.")
        missing_tables = conn.execute(
            text("""
                SELECT t.table_name
                FROM (VALUES
                    ('app.department_directory'),
                    ('app.grievance_category_master'),
                    ('app.mock_grievance_history'),
                    ('app.talukas')
                ) AS t(table_name)
                WHERE pg_catalog.to_regclass(t.table_name) IS NULL
            """)
        ).scalars().all()
        if missing_tables:
            raise RuntimeError(
                "Required reference fixture tables are missing: "
                + ", ".join(missing_tables)
            )


def run_vector_migration_script(engine: Engine, migration_sql: str) -> None:
    """Execute parameter-free migration SQL containing explicit BEGIN/COMMIT safely."""
    autocommit_engine = engine.execution_options(isolation_level="AUTOCOMMIT")
    with autocommit_engine.connect() as conn:
        try:
            conn.exec_driver_sql(
                migration_sql,
                execution_options={"no_parameters": True},
            )
        except BaseException:
            # Ensure connection is never left in an aborted transaction block.
            try:
                conn.exec_driver_sql("ROLLBACK")
            except Exception:
                pass
            raise


def run_vector_verifier_subprocess(
    database_url: str,
    *extra_args: str,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["DATABASE_URL"] = database_url
    for name in _LIBPQ_OVERRIDE_VARS:
        env.pop(name, None)
    env.pop("TEST_VECTOR_DATABASE_URL", None)
    env.pop("TEST_VECTOR_DATABASE_MARKER", None)
    env.pop("TEST_VECTOR_DISPOSABLE_MUTATION", None)
    env.pop("RUN_DB_INTEGRATION_TESTS", None)
    return subprocess.run(
        [sys.executable, "-m", "scripts.verify_embeddings", *extra_args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def verify_disposable_vector_infrastructure(engine: Engine) -> None:
    database_url = engine.url.render_as_string(hide_password=False)
    result = run_vector_verifier_subprocess(database_url)
    if result.returncode != 0 or not vector_verifier_output_is_healthy(result.stdout):
        raise RuntimeError(
            "Existing vector infrastructure failed verification:\n"
            + result.stdout.strip()
        )


def ensure_disposable_vector_infrastructure(
    engine: Engine,
    migration_sql: str | None = None,
) -> VectorSchemaState:
    """Inspect disposable DB state and safely initialize or reuse compatible schema."""
    _verify_required_prerequisites(engine)
    state = inspect_vector_schema_state(engine)

    if state.status == "partial":
        raise RuntimeError(
            "Partially initialized vector schema detected "
            f"(table={state.table_exists}, function={state.function_exists}, "
            f"index={state.index_exists}). Manual inspection required."
        )

    if state.status == "fresh":
        sql = (
            migration_sql
            if migration_sql is not None
            else VECTOR_MIGRATION_PATH.read_text(encoding="utf-8")
        )
        run_vector_migration_script(engine, sql)

    verify_disposable_vector_infrastructure(engine)
    return state
