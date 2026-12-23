from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import text

from backend.tests.vector_db_support import (
    open_validated_disposable_vector_database,
    vector_verifier_output_failed_check,
    vector_verifier_output_is_healthy,
)

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
MIGRATION = ROOT / "scripts" / "sql" / "migrations" / "005_history_embeddings.sql"


@pytest.fixture
def fault_vector_database():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip(
            "Set RUN_DB_INTEGRATION_TESTS=true to run disposable vector fault-injection tests."
        )
    target = open_validated_disposable_vector_database()
    try:
        with target.engine.begin() as conn:
            conn.exec_driver_sql(
                MIGRATION.read_text(encoding="utf-8"),
                execution_options={"no_parameters": True},
            )
            conn.execute(text("DELETE FROM app.grievance_history_embeddings"))
        yield target.engine
    finally:
        target.engine.dispose()


def _run_vector_verifier(database_url: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["DATABASE_URL"] = database_url
    for name in (
        "PGHOST",
        "PGHOSTADDR",
        "PGPORT",
        "PGDATABASE",
        "PGUSER",
        "PGPASSWORD",
        "PGSERVICE",
        "PGSERVICEFILE",
        "PGOPTIONS",
    ):
        env.pop(name, None)
    env.pop("TEST_VECTOR_DATABASE_URL", None)
    env.pop("TEST_VECTOR_DATABASE_MARKER", None)
    env.pop("TEST_VECTOR_DISPOSABLE_MUTATION", None)
    env.pop("RUN_DB_INTEGRATION_TESTS", None)
    return subprocess.run(
        [sys.executable, "-m", "scripts.verify_embeddings"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def _assert_healthy(engine) -> subprocess.CompletedProcess[str]:
    result = _run_vector_verifier(engine.url.render_as_string(hide_password=False))
    assert result.returncode == 0, result.stdout + "\n" + result.stderr
    assert vector_verifier_output_is_healthy(result.stdout), result.stdout
    return result


def _assert_fault_detected(engine, expected_label: str) -> subprocess.CompletedProcess[str]:
    result = _run_vector_verifier(engine.url.render_as_string(hide_password=False))
    assert result.returncode != 0
    assert vector_verifier_output_failed_check(result.stdout, expected_label), result.stdout
    return result


def test_fi01_missing_embedding_table(fault_vector_database):
    _assert_healthy(fault_vector_database)
    try:
        with fault_vector_database.begin() as conn:
            conn.execute(text(
                "ALTER TABLE app.grievance_history_embeddings "
                "RENAME TO grievance_history_embeddings_bak"
            ))
        _assert_fault_detected(fault_vector_database, "Embedding table")
    finally:
        with fault_vector_database.begin() as conn:
            conn.execute(text(
                "ALTER TABLE app.grievance_history_embeddings_bak "
                "RENAME TO grievance_history_embeddings"
            ))
    _assert_healthy(fault_vector_database)


def test_fi02_wrong_vector_dimension(fault_vector_database):
    _assert_healthy(fault_vector_database)
    try:
        with fault_vector_database.begin() as conn:
            conn.execute(text(
                "ALTER TABLE app.grievance_history_embeddings "
                "DROP CONSTRAINT grievance_history_embeddings_vector_dims_check, "
                "DROP CONSTRAINT grievance_history_embeddings_vector_norm_check, "
                "ALTER COLUMN embedding TYPE extensions.vector(384)"
            ))
        _assert_fault_detected(fault_vector_database, "Embedding dimensions")
    finally:
        with fault_vector_database.begin() as conn:
            conn.execute(text(
                "ALTER TABLE app.grievance_history_embeddings "
                "ALTER COLUMN embedding TYPE extensions.vector(768), "
                "ADD CONSTRAINT grievance_history_embeddings_vector_dims_check "
                "CHECK (extensions.vector_dims(embedding) = embedding_dimension), "
                "ADD CONSTRAINT grievance_history_embeddings_vector_norm_check "
                "CHECK (extensions.vector_norm(embedding) > 0 "
                "AND extensions.vector_norm(embedding) BETWEEN 0.999 AND 1.001)"
            ))
    _assert_healthy(fault_vector_database)


def test_fi03_missing_foreign_key(fault_vector_database):
    _assert_healthy(fault_vector_database)
    try:
        with fault_vector_database.begin() as conn:
            conn.execute(text(
                "ALTER TABLE app.grievance_history_embeddings "
                "DROP CONSTRAINT grievance_history_embeddings_grievance_id_fkey"
            ))
        _assert_fault_detected(fault_vector_database, "Historical foreign key")
    finally:
        with fault_vector_database.begin() as conn:
            conn.execute(text(
                "ALTER TABLE app.grievance_history_embeddings "
                "ADD CONSTRAINT grievance_history_embeddings_grievance_id_fkey "
                "FOREIGN KEY (grievance_id) "
                "REFERENCES app.mock_grievance_history(grievance_id) "
                "ON DELETE RESTRICT"
            ))
    _assert_healthy(fault_vector_database)


def test_fi04_missing_uniqueness_constraint(fault_vector_database):
    _assert_healthy(fault_vector_database)
    try:
        with fault_vector_database.begin() as conn:
            conn.execute(text(
                "ALTER TABLE app.grievance_history_embeddings "
                "DROP CONSTRAINT grievance_history_embeddings_contract_key"
            ))
        _assert_fault_detected(fault_vector_database, "Composite uniqueness")
    finally:
        with fault_vector_database.begin() as conn:
            conn.execute(text(
                "ALTER TABLE app.grievance_history_embeddings "
                "ADD CONSTRAINT grievance_history_embeddings_contract_key "
                "UNIQUE (grievance_id, embedding_model, model_version, preprocessing_version)"
            ))
    _assert_healthy(fault_vector_database)


def test_fi05_incorrect_model_metadata_constraint(fault_vector_database):
    _assert_healthy(fault_vector_database)
    try:
        with fault_vector_database.begin() as conn:
            conn.execute(text(
                "ALTER TABLE app.grievance_history_embeddings "
                "DROP CONSTRAINT grievance_history_embeddings_model_check"
            ))
            conn.execute(text(
                "ALTER TABLE app.grievance_history_embeddings "
                "ADD CONSTRAINT grievance_history_embeddings_model_check "
                "CHECK (embedding_model IS NOT NULL)"
            ))
        _assert_fault_detected(fault_vector_database, "Model metadata")
    finally:
        with fault_vector_database.begin() as conn:
            conn.execute(text(
                "ALTER TABLE app.grievance_history_embeddings "
                "DROP CONSTRAINT grievance_history_embeddings_model_check"
            ))
            conn.execute(text(
                "ALTER TABLE app.grievance_history_embeddings "
                "ADD CONSTRAINT grievance_history_embeddings_model_check "
                "CHECK (btrim(embedding_model) <> '' AND embedding_model = btrim(embedding_model))"
            ))
    _assert_healthy(fault_vector_database)


def test_fi06_disabled_rls(fault_vector_database):
    _assert_healthy(fault_vector_database)
    try:
        with fault_vector_database.begin() as conn:
            conn.execute(text(
                "ALTER TABLE app.grievance_history_embeddings DISABLE ROW LEVEL SECURITY"
            ))
        _assert_fault_detected(fault_vector_database, "Row Level Security")
    finally:
        with fault_vector_database.begin() as conn:
            conn.execute(text(
                "ALTER TABLE app.grievance_history_embeddings ENABLE ROW LEVEL SECURITY"
            ))
    _assert_healthy(fault_vector_database)


def test_fi07_unexpected_anonymous_select_privilege(fault_vector_database):
    _assert_healthy(fault_vector_database)
    try:
        with fault_vector_database.begin() as conn:
            conn.execute(text(
                "GRANT SELECT ON app.grievance_history_embeddings TO anon"
            ))
        _assert_fault_detected(fault_vector_database, "Anonymous access restricted")
    finally:
        with fault_vector_database.begin() as conn:
            conn.execute(text(
                "REVOKE SELECT ON app.grievance_history_embeddings FROM anon"
            ))
    _assert_healthy(fault_vector_database)


def test_fi08_unexpected_authenticated_column_privilege(fault_vector_database):
    _assert_healthy(fault_vector_database)
    try:
        with fault_vector_database.begin() as conn:
            conn.execute(text(
                "GRANT SELECT(grievance_id) ON app.grievance_history_embeddings TO authenticated"
            ))
        _assert_fault_detected(fault_vector_database, "Effective column privileges")
    finally:
        with fault_vector_database.begin() as conn:
            conn.execute(text(
                "REVOKE SELECT(grievance_id) ON app.grievance_history_embeddings FROM authenticated"
            ))
    _assert_healthy(fault_vector_database)


def test_fi09_invalid_embedding_dimension_metadata(fault_vector_database):
    _assert_healthy(fault_vector_database)
    try:
        with fault_vector_database.begin() as conn:
            conn.execute(text(
                "ALTER TABLE app.grievance_history_embeddings "
                "DROP CONSTRAINT grievance_history_embeddings_dimension_check"
            ))
            conn.execute(text(
                "ALTER TABLE app.grievance_history_embeddings "
                "ADD CONSTRAINT grievance_history_embeddings_dimension_check "
                "CHECK (embedding_dimension > 0)"
            ))
        _assert_fault_detected(fault_vector_database, "Embedding dimensions")
    finally:
        with fault_vector_database.begin() as conn:
            conn.execute(text(
                "ALTER TABLE app.grievance_history_embeddings "
                "DROP CONSTRAINT grievance_history_embeddings_dimension_check"
            ))
            conn.execute(text(
                "ALTER TABLE app.grievance_history_embeddings "
                "ADD CONSTRAINT grievance_history_embeddings_dimension_check "
                "CHECK (embedding_dimension = 768)"
            ))
    _assert_healthy(fault_vector_database)


def test_fi10_missing_required_index(fault_vector_database):
    _assert_healthy(fault_vector_database)
    try:
        with fault_vector_database.begin() as conn:
            conn.execute(text(
                "DROP INDEX app.grievance_history_embeddings_contract_lookup_idx"
            ))
        _assert_fault_detected(fault_vector_database, "Required indexes")
    finally:
        with fault_vector_database.begin() as conn:
            conn.execute(text("""
                CREATE INDEX grievance_history_embeddings_contract_lookup_idx
                    ON app.grievance_history_embeddings (
                        embedding_model,
                        model_version,
                        preprocessing_version,
                        grievance_id
                    )
            """))
    _assert_healthy(fault_vector_database)


def test_fi11_unavailable_database_connection(fault_vector_database):
    _assert_healthy(fault_vector_database)
    result = _run_vector_verifier(
        "postgresql+psycopg://nyay_vector_test:unused@127.0.0.1:1/nyay_vector_test"
    )
    assert result.returncode != 0
    assert "Connection                          FAIL" in result.stdout
    assert "Read-only transaction               SKIPPED" in result.stdout
    assert "Mandatory checks passed             1/32" in result.stdout
    assert "Stage: physical_connection_acquired" in result.stdout
    assert "Reason: PostgreSQL connection unavailable" in result.stdout
    assert "unused" not in result.stdout
    _assert_healthy(fault_vector_database)


def test_fi12_missing_or_mismatched_disposable_marker(fault_vector_database, monkeypatch):
    _assert_healthy(fault_vector_database)
    with monkeypatch.context() as patch:
        patch.setenv("TEST_VECTOR_DATABASE_MARKER", "tampered_marker")
        with pytest.raises(RuntimeError, match="nyay_vector_test_v1"):
            open_validated_disposable_vector_database()
    _assert_healthy(fault_vector_database)


def test_fi13_query_failure_preserves_successful_checks(fault_vector_database):
    _assert_healthy(fault_vector_database)
    try:
        with fault_vector_database.begin() as conn:
            conn.execute(text(
                "ALTER TABLE app.mock_grievance_history "
                "RENAME TO mock_grievance_history_bak"
            ))
        result = _run_vector_verifier(
            fault_vector_database.url.render_as_string(hide_password=False)
        )
        assert result.returncode != 0
        assert "Connection                          PASS" in result.stdout
        assert "Read-only transaction               PASS" in result.stdout
        assert "PostgreSQL version                  PASS" in result.stdout
        assert "Embedding table                     PASS" in result.stdout
        assert "Historical grievance count          N/A" in result.stdout
        assert "SQLSTATE: 42P01" in result.stdout
        assert "Session cleanup                     PASS" in result.stdout
        assert "FINAL RESULT                        FAIL" in result.stdout
    finally:
        with fault_vector_database.begin() as conn:
            conn.execute(text(
                "ALTER TABLE app.mock_grievance_history_bak "
                "RENAME TO mock_grievance_history"
            ))
    _assert_healthy(fault_vector_database)


def test_fi14_empty_embeddings_are_healthy(fault_vector_database):
    result = _assert_healthy(fault_vector_database)
    assert "Embedding count                     0" in result.stdout
    assert "Embedding data readiness            EMPTY" in result.stdout
    assert "Mandatory checks passed             32/32" in result.stdout
