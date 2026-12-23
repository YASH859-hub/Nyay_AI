from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from backend.tests.vector_db_support import (
    EXPECTED_VECTOR_MARKER,
    ensure_disposable_vector_infrastructure,
    inspect_vector_schema_state,
    open_validated_disposable_vector_database,
    require_disposable_vector_database,
    run_vector_migration_script,
)

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
INIT_SQL = ROOT / "scripts" / "sql" / "test" / "init_vector_test.sql"
MIGRATION_SQL = ROOT / "scripts" / "sql" / "migrations" / "005_history_embeddings.sql"
LIFECYCLE_DB_NAME = "nyay_vector_lifecycle_test"


@contextmanager
def _isolated_lifecycle_database():
    """Provision a clean temporary database on the validated disposable Docker server."""
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip(
            "Set RUN_DB_INTEGRATION_TESTS=true to run disposable migration lifecycle tests."
        )
    admin_target = open_validated_disposable_vector_database()
    admin_engine = admin_target.engine.execution_options(isolation_level="AUTOCOMMIT")
    lifecycle_url = admin_target.url.set(database=LIFECYCLE_DB_NAME)
    lifecycle_engine = create_engine(lifecycle_url, pool_pre_ping=True)

    try:
        with admin_engine.connect() as conn:
            conn.exec_driver_sql(
                f"DROP DATABASE IF EXISTS {LIFECYCLE_DB_NAME} WITH (FORCE)"
            )
            conn.exec_driver_sql(f"CREATE DATABASE {LIFECYCLE_DB_NAME}")

        init_sql = INIT_SQL.read_text(encoding="utf-8")
        with lifecycle_engine.execution_options(isolation_level="AUTOCOMMIT").connect() as conn:
            conn.exec_driver_sql(
                init_sql,
                execution_options={"no_parameters": True},
            )
        yield lifecycle_engine
    finally:
        lifecycle_engine.dispose()
        try:
            with admin_engine.connect() as conn:
                conn.exec_driver_sql(
                    f"DROP DATABASE IF EXISTS {LIFECYCLE_DB_NAME} WITH (FORCE)"
                )
        finally:
            admin_target.engine.dispose()


def test_mig01_to_mig04_fresh_reuse_refusal_and_data_preservation():
    migration_sql = MIGRATION_SQL.read_text(encoding="utf-8")
    with _isolated_lifecycle_database() as engine:
        # MIG-01: Fresh installation succeeds via shared lifecycle helper.
        assert inspect_vector_schema_state(engine).status == "fresh"
        state_fresh = ensure_disposable_vector_infrastructure(engine, migration_sql)
        assert state_fresh.status == "fresh"
        assert inspect_vector_schema_state(engine).status == "initialized"

        # MIG-02: Compatible infrastructure is safely reused without re-running migration.
        state_reused = ensure_disposable_vector_infrastructure(engine, migration_sql)
        assert state_reused.status == "initialized"

        # Seed a synthetic embedding row before testing explicit reapplication refusal.
        vector_literal = "[" + ",".join(["1"] + ["0"] * 767) + "]"
        with engine.begin() as conn:
            conn.execute(
                text("""
                    INSERT INTO app.grievance_history_embeddings (
                        grievance_id, embedding, embedding_model, model_version,
                        preprocessing_version, embedding_dimension, content_hash
                    ) VALUES (
                        'H0001',
                        CAST(:vec AS extensions.vector(768)),
                        'intfloat/multilingual-e5-base',
                        'mig-test-rev',
                        'v1',
                        768,
                        :digest
                    )
                """),
                {"vec": vector_literal, "digest": "a" * 64},
            )

        # MIG-03: Explicit reapplication of migration 005 is rejected cleanly.
        with pytest.raises(
            DBAPIError,
            match="Embedding table already exists. Verify existing schema before proceeding.",
        ):
            run_vector_migration_script(engine, migration_sql)

        # MIG-04: Refusal preserves existing data, constraints, indexes, RLS, and functions.
        with engine.connect() as conn:
            count = conn.execute(
                text("SELECT COUNT(*) FROM app.grievance_history_embeddings")
            ).scalar_one()
            rls = conn.execute(
                text("""
                    SELECT relrowsecurity
                    FROM pg_catalog.pg_class
                    WHERE oid = 'app.grievance_history_embeddings'::regclass
                """)
            ).scalar_one()
        assert count == 1
        assert rls is True
        assert ensure_disposable_vector_infrastructure(engine, migration_sql).status == "initialized"


def test_mig05_partial_initialization_is_rejected():
    migration_sql = MIGRATION_SQL.read_text(encoding="utf-8")
    with _isolated_lifecycle_database() as engine:
        with engine.begin() as conn:
            conn.execute(
                text("""
                    CREATE FUNCTION app.set_history_embeddings_updated_at()
                    RETURNS trigger
                    LANGUAGE plpgsql
                    AS $$ BEGIN RETURN NEW; END; $$
                """)
            )
        state = inspect_vector_schema_state(engine)
        assert state.status == "partial"
        with pytest.raises(RuntimeError, match="Partially initialized vector schema"):
            ensure_disposable_vector_infrastructure(engine, migration_sql)


def test_mig06_incompatible_vector_dimensions_rejected():
    migration_sql = MIGRATION_SQL.read_text(encoding="utf-8")
    with _isolated_lifecycle_database() as engine:
        ensure_disposable_vector_infrastructure(engine, migration_sql)
        with engine.begin() as conn:
            conn.execute(
                text(
                    "ALTER TABLE app.grievance_history_embeddings "
                    "DROP CONSTRAINT grievance_history_embeddings_vector_dims_check, "
                    "DROP CONSTRAINT grievance_history_embeddings_vector_norm_check, "
                    "ALTER COLUMN embedding TYPE extensions.vector(384)"
                )
            )
        with pytest.raises(RuntimeError, match="Existing vector infrastructure failed verification"):
            ensure_disposable_vector_infrastructure(engine, migration_sql)


def test_mig07_and_mig08_guard_rejects_missing_opt_in_and_wrong_marker(monkeypatch):
    monkeypatch.setenv(
        "TEST_VECTOR_DATABASE_URL",
        "postgresql+psycopg://nyay_vector_test:pw@127.0.0.1:54330/nyay_vector_test",
    )
    monkeypatch.setenv("TEST_VECTOR_DATABASE_MARKER", EXPECTED_VECTOR_MARKER)
    monkeypatch.delenv("TEST_VECTOR_DISPOSABLE_MUTATION", raising=False)
    with pytest.raises(RuntimeError, match="TEST_VECTOR_DISPOSABLE_MUTATION=true"):
        require_disposable_vector_database(allow_skip=False)

    monkeypatch.setenv("TEST_VECTOR_DISPOSABLE_MUTATION", "true")
    monkeypatch.setenv("TEST_VECTOR_DATABASE_MARKER", "wrong_marker")
    with pytest.raises(RuntimeError, match=EXPECTED_VECTOR_MARKER):
        require_disposable_vector_database(allow_skip=False)
