from __future__ import annotations

import hashlib
import ipaddress
import os
import re
import subprocess
import sys
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, URL, make_url

EXPECTED_VECTOR_DATABASE = "nyay_vector_test"
EXPECTED_VECTOR_MARKER = "nyay_vector_test_v1"
EXPECTED_VECTOR_ROLE = "nyay_vector_test"
EXPECTED_VECTOR_PORT = 54330
ROOT = Path(__file__).resolve().parents[2]
VECTOR_INIT_SQL_PATH = ROOT / "scripts" / "sql" / "test" / "init_vector_test.sql"
VECTOR_MIGRATION_PATH = (
    ROOT / "scripts" / "sql" / "migrations" / "005_history_embeddings.sql"
)

_DB_IDENTIFIER_RE = re.compile(r"^[a-z][a-z0-9_]{1,62}$")
_PURPOSE_PREFIXES = {
    "session": "nyay_vec_session_",
    "lifecycle": "nyay_vec_lifecycle_",
    "parent": "nyay_vec_parent_",
}
_PROTECTED_DATABASE_NAMES = frozenset({
    "nyay_vector_test",
    "nyay_identity_test",
    "postgres",
    "template0",
    "template1",
})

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

    def __repr__(self) -> str:
        return (
            "DisposableVectorDatabaseTarget("
            f"database={self.url.database!r}, "
            f"host={self.url.host!r}, "
            f"port={self.url.port!r})"
        )


@dataclass(frozen=True)
class VectorSchemaState:
    status: str  # "fresh", "initialized", "partial"
    table_exists: bool
    function_exists: bool
    index_exists: bool


@dataclass
class IsolatedVectorDatabase:
    """Session-owned isolated PostgreSQL database created from a validated bootstrap server."""

    database_name: str
    bootstrap_target: DisposableVectorDatabaseTarget
    ownership_token: str = field(repr=False)
    ownership_marker: str = field(repr=False)
    database_oid: int
    engine: Engine = field(repr=False)
    created: bool = True
    initialized_ownership: bool = False
    cleaned_up: bool = False

    @property
    def url(self) -> URL:
        return self.engine.url

    @property
    def verifier_database_url(self) -> str:
        return self.engine.url.render_as_string(hide_password=False)

    def as_bootstrap_target(self) -> DisposableVectorDatabaseTarget:
        return DisposableVectorDatabaseTarget(url=self.url, engine=self.engine)

    def __repr__(self) -> str:
        return (
            "IsolatedVectorDatabase("
            f"database_name={self.database_name!r}, "
            f"database_oid={self.database_oid!r}, "
            f"created={self.created!r}, "
            f"cleaned_up={self.cleaned_up!r})"
        )


def _validate_safe_database_name(database_name: str) -> str:
    if not isinstance(database_name, str) or not _DB_IDENTIFIER_RE.fullmatch(database_name):
        raise RuntimeError("Generated database identifier is invalid.")
    if database_name in _PROTECTED_DATABASE_NAMES:
        raise RuntimeError("Refusing to use a protected database name.")
    if not any(database_name.startswith(prefix) for prefix in _PURPOSE_PREFIXES.values()):
        raise RuntimeError("Database identifier lacks an approved isolated prefix.")
    return database_name


def require_disposable_vector_database(*, allow_skip: bool = True) -> URL:
    raw = os.getenv("TEST_VECTOR_DATABASE_URL")
    if not raw:
        if allow_skip:
            pytest.skip("TEST_VECTOR_DATABASE_URL is not configured.")
        raise RuntimeError("TEST_VECTOR_DATABASE_URL is required.")

    try:
        url = make_url(raw)
    except Exception as exc:
        raise RuntimeError("TEST_VECTOR_DATABASE_URL is malformed.") from exc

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


def _generate_unique_database_name(
    bootstrap_engine: Engine,
    purpose: str,
    name_generator: Callable[[], str] | None = None,
    *,
    max_attempts: int = 5,
) -> str:
    if purpose not in _PURPOSE_PREFIXES:
        raise RuntimeError(f"Unsupported isolated database purpose: {purpose!r}.")
    prefix = _PURPOSE_PREFIXES[purpose]
    for _ in range(max_attempts):
        candidate = (
            name_generator()
            if name_generator is not None
            else f"{prefix}{uuid.uuid4().hex[:16]}"
        )
        _validate_safe_database_name(candidate)
        with bootstrap_engine.connect() as conn:
            exists = conn.execute(
                text("SELECT 1 FROM pg_catalog.pg_database WHERE datname = :name"),
                {"name": candidate},
            ).scalar_one_or_none()
        if exists is None:
            return candidate
    raise RuntimeError(
        "Unable to allocate a collision-free session-owned database name."
    )


def _validate_bootstrap_target_for_provisioning(
    bootstrap_target: DisposableVectorDatabaseTarget,
) -> None:
    url = bootstrap_target.url
    if url.drivername != "postgresql+psycopg":
        raise RuntimeError("Bootstrap target must use postgresql+psycopg.")
    if url.host != "127.0.0.1" or url.port != EXPECTED_VECTOR_PORT:
        raise RuntimeError("Bootstrap target must point to 127.0.0.1:54330.")
    if url.username != EXPECTED_VECTOR_ROLE:
        raise RuntimeError("Bootstrap target role mismatch.")
    if url.database in _PROTECTED_DATABASE_NAMES - {EXPECTED_VECTOR_DATABASE}:
        raise RuntimeError("Bootstrap target database is not permitted.")
    validate_disposable_vector_connection(
        bootstrap_target.engine,
        expected_database=str(url.database),
        expected_role=EXPECTED_VECTOR_ROLE,
        expected_marker=EXPECTED_VECTOR_MARKER,
    )


def provision_isolated_vector_database(
    bootstrap_target: DisposableVectorDatabaseTarget,
    *,
    purpose: str = "session",
    apply_migration: bool = True,
    verify_infrastructure: bool = True,
    init_sql: str | None = None,
    migration_sql: str | None = None,
    name_generator: Callable[[], str] | None = None,
) -> IsolatedVectorDatabase:
    """Create and initialize a unique, ownership-tracked PostgreSQL test database."""
    _validate_bootstrap_target_for_provisioning(bootstrap_target)
    autocommit_boot = bootstrap_target.engine.execution_options(
        isolation_level="AUTOCOMMIT"
    )
    db_name = _generate_unique_database_name(
        bootstrap_target.engine,
        purpose,
        name_generator=name_generator,
    )
    ownership_token = uuid.uuid4().hex
    ownership_marker = f"nyay_vector_owned_v1:{ownership_token}"

    with autocommit_boot.connect() as conn:
        conn.exec_driver_sql(
            f'CREATE DATABASE "{db_name}" TEMPLATE template0 ENCODING \'UTF8\''
        )
        database_oid = int(
            conn.execute(
                text("SELECT oid FROM pg_catalog.pg_database WHERE datname = :name"),
                {"name": db_name},
            ).scalar_one()
        )

    child_url = bootstrap_target.url.set(database=db_name)
    child_engine = create_engine(child_url, pool_pre_ping=True)
    isolated = IsolatedVectorDatabase(
        database_name=db_name,
        bootstrap_target=bootstrap_target,
        ownership_token=ownership_token,
        ownership_marker=ownership_marker,
        database_oid=database_oid,
        engine=child_engine,
        created=True,
        initialized_ownership=False,
        cleaned_up=False,
    )

    try:
        with child_engine.connect() as conn:
            actual_db = conn.execute(text("SELECT current_database()")).scalar_one()
            actual_role = conn.execute(text("SELECT current_user")).scalar_one()
            actual_oid = int(
                conn.execute(
                    text("SELECT oid FROM pg_catalog.pg_database WHERE datname = current_database()")
                ).scalar_one()
            )
        if actual_db != db_name or actual_role != EXPECTED_VECTOR_ROLE or actual_oid != database_oid:
            raise RuntimeError("Provisioned child database identity verification failed.")

        resolved_init = (
            init_sql
            if init_sql is not None
            else VECTOR_INIT_SQL_PATH.read_text(encoding="utf-8")
        )
        with child_engine.execution_options(isolation_level="AUTOCOMMIT").connect() as conn:
            conn.exec_driver_sql(
                resolved_init,
                execution_options={"no_parameters": True},
            )

        with child_engine.begin() as conn:
            conn.execute(
                text("""
                    CREATE TABLE app.test_session_ownership (
                        ownership_marker text PRIMARY KEY,
                        database_oid oid NOT NULL
                    )
                """)
            )
            conn.execute(
                text("""
                    INSERT INTO app.test_session_ownership (ownership_marker, database_oid)
                    VALUES (:marker, :oid)
                """),
                {"marker": ownership_marker, "oid": database_oid},
            )
        isolated.initialized_ownership = True

        if apply_migration:
            ensure_disposable_vector_infrastructure(
                child_engine,
                migration_sql=migration_sql,
            )
        elif verify_infrastructure:
            _verify_required_prerequisites(child_engine)

        return isolated
    except BaseException:
        try:
            cleanup_isolated_vector_database(isolated)
        except Exception:
            child_engine.dispose()
        raise


def _verify_isolated_ownership(isolated: IsolatedVectorDatabase) -> None:
    if not isolated.created:
        raise RuntimeError("Refusing cleanup: database was not created by this session.")
    if isolated.cleaned_up:
        return
    if isolated.database_name in _PROTECTED_DATABASE_NAMES:
        raise RuntimeError("Refusing cleanup of a protected database.")
    _validate_safe_database_name(isolated.database_name)

    with isolated.bootstrap_target.engine.connect() as conn:
        actual_oid = conn.execute(
            text("SELECT oid FROM pg_catalog.pg_database WHERE datname = :name"),
            {"name": isolated.database_name},
        ).scalar_one_or_none()
        current_role = conn.execute(text("SELECT current_user")).scalar_one()

    if current_role != EXPECTED_VECTOR_ROLE:
        raise RuntimeError("Refusing cleanup: unexpected PostgreSQL role.")
    if actual_oid is None or int(actual_oid) != int(isolated.database_oid):
        raise RuntimeError("Refusing cleanup: database OID mismatch.")

    if isolated.initialized_ownership:
        with isolated.engine.connect() as conn:
            has_ownership_table = conn.execute(
                text("SELECT pg_catalog.to_regclass('app.test_session_ownership') IS NOT NULL")
            ).scalar_one()
            if not has_ownership_table:
                raise RuntimeError("Refusing cleanup: ownership table missing in child database.")
            rows = conn.execute(
                text("SELECT ownership_marker, database_oid::bigint FROM app.test_session_ownership")
            ).all()
        if [(str(r[0]), int(r[1])) for r in rows] != [
            (isolated.ownership_marker, int(isolated.database_oid))
        ]:
            raise RuntimeError("Refusing cleanup: ownership marker mismatch.")


def cleanup_isolated_vector_database(isolated: IsolatedVectorDatabase) -> None:
    """Verify session ownership and OID, dispose connections, and drop owned database."""
    if not isolated.created or isolated.cleaned_up:
        isolated.engine.dispose()
        return

    _verify_isolated_ownership(isolated)
    isolated.engine.dispose()

    autocommit_boot = isolated.bootstrap_target.engine.execution_options(
        isolation_level="AUTOCOMMIT"
    )
    with autocommit_boot.connect() as conn:
        conn.exec_driver_sql(f'DROP DATABASE "{isolated.database_name}"')
    isolated.cleaned_up = True


def clear_isolated_embeddings(isolated: IsolatedVectorDatabase) -> None:
    """Delete rows only inside a positively validated session-owned child database."""
    _verify_isolated_ownership(isolated)
    with isolated.engine.begin() as conn:
        conn.execute(text("DELETE FROM app.grievance_history_embeddings"))


@contextmanager
def isolated_vector_database_context(
    bootstrap_target: DisposableVectorDatabaseTarget,
    *,
    purpose: str = "lifecycle",
    apply_migration: bool = False,
    verify_infrastructure: bool = True,
) -> Iterator[IsolatedVectorDatabase]:
    isolated = provision_isolated_vector_database(
        bootstrap_target,
        purpose=purpose,
        apply_migration=apply_migration,
        verify_infrastructure=verify_infrastructure,
    )
    try:
        yield isolated
    finally:
        cleanup_isolated_vector_database(isolated)


def capture_vector_database_snapshot(engine: Engine) -> dict[str, object]:
    """Read-only fingerprint of embeddings and policy flags without exposing vectors."""
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        has_embeddings_table = bool(
            conn.execute(
                text("SELECT pg_catalog.to_regclass('app.grievance_history_embeddings') IS NOT NULL")
            ).scalar_one()
        )
        if has_embeddings_table:
            rows = conn.execute(
                text("""
                    SELECT id::text,
                           grievance_id,
                           embedding_model,
                           model_version,
                           preprocessing_version,
                           embedding_dimension,
                           content_hash,
                           created_at::text,
                           updated_at::text,
                           embedding::text
                    FROM app.grievance_history_embeddings
                    ORDER BY grievance_id ASC,
                             embedding_model ASC,
                             model_version ASC,
                             preprocessing_version ASC,
                             id ASC
                """)
            ).all()
        else:
            rows = []

        emb_hasher = hashlib.sha256()
        record_ids: list[str] = []
        for row in rows:
            record_ids.append(row[0])
            canonical = "|".join(str(part) for part in row)
            emb_hasher.update(canonical.encode("utf-8"))
            emb_hasher.update(b"\n")

        cat_rows = conn.execute(
            text("""
                SELECT category_id, sensitive, identity_hiding, auto_resolution_allowed
                FROM app.grievance_category_master
                ORDER BY category_id ASC
            """)
        ).all()
        hist_rows = conn.execute(
            text("""
                SELECT grievance_id, category_id, sensitive, identity_hiding
                FROM app.mock_grievance_history
                ORDER BY grievance_id ASC
            """)
        ).all()
        policy_hasher = hashlib.sha256()
        for row in cat_rows:
            policy_hasher.update(f"C|{row[0]}|{row[1]}|{row[2]}|{row[3]}\n".encode("utf-8"))
        for row in hist_rows:
            policy_hasher.update(f"H|{row[0]}|{row[1]}|{row[2]}|{row[3]}\n".encode("utf-8"))

        return {
            "has_embeddings_table": has_embeddings_table,
            "embedding_count": len(rows),
            "record_ids": tuple(record_ids),
            "embedding_fingerprint": emb_hasher.hexdigest(),
            "policy_fingerprint": policy_hasher.hexdigest(),
            "history_count": len(hist_rows),
            "category_count": len(cat_rows),
        }
