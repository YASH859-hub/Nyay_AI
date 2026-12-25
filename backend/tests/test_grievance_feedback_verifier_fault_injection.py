from __future__ import annotations

import os

import pytest
from sqlalchemy import text

from backend.tests.grievance_feedback_db_support import (
    capture_feedback_db_fingerprint,
    cleanup_isolated_grievance_database,
    provision_isolated_feedback_database,
    validate_disposable_grievance_bootstrap,
)
from scripts.verify_grievance_feedback import _run_sql_verification_assertions

pytestmark = pytest.mark.integration


def _require_integration():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip("Set RUN_DB_INTEGRATION_TESTS=true to run PostgreSQL 5C verifier fault-injection tests.")


def _assert_fault_rejected(isolated, setup_sql: list[str], cleanup_sql: list[str], label: str) -> None:
    try:
        with isolated.engine.begin() as tx:
            for stmt in setup_sql:
                tx.execute(text(stmt))
        with isolated.engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            s_ok, i_ok, p_ok, d_ok, _ = _run_sql_verification_assertions(conn)
            conn.rollback()
        assert not (s_ok and i_ok and p_ok and d_ok), f"Verifier failed to detect tamper: {label}"
    finally:
        if cleanup_sql:
            with isolated.engine.begin() as tx:
                for stmt in cleanup_sql:
                    tx.execute(text(stmt))


def test_feedback_verifier_rejects_every_semantic_constraint_and_security_tamper():
    _require_integration()
    bootstrap = validate_disposable_grievance_bootstrap()
    before_parent = capture_feedback_db_fingerprint(bootstrap.engine)
    isolated = provision_isolated_feedback_database(bootstrap, apply_migration_008_flag=True)
    try:
        # Baseline clean DB passes all 4 SQL verifier categories
        with isolated.engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            assert _run_sql_verification_assertions(conn)[:4] == (True, True, True, True)
            conn.rollback()

        # 1. Wrong column type / nullability
        _assert_fault_rejected(
            isolated,
            ["ALTER TABLE app.grievance_feedback ALTER COLUMN confirmation_comment SET NOT NULL"],
            ["ALTER TABLE app.grievance_feedback ALTER COLUMN confirmation_comment DROP NOT NULL"],
            "nullability",
        )
        # 2. Wrong foreign key DELETE behavior (CASCADE)
        _assert_fault_rejected(
            isolated,
            [
                "ALTER TABLE app.grievance_feedback_requests DROP CONSTRAINT grievance_feedback_requests_resolution_id_fkey",
                "ALTER TABLE app.grievance_feedback_requests ADD CONSTRAINT grievance_feedback_requests_resolution_id_fkey FOREIGN KEY (resolution_id) REFERENCES app.grievance_resolutions(id) ON DELETE CASCADE",
            ],
            [
                "ALTER TABLE app.grievance_feedback_requests DROP CONSTRAINT grievance_feedback_requests_resolution_id_fkey",
                "ALTER TABLE app.grievance_feedback_requests ADD CONSTRAINT grievance_feedback_requests_resolution_id_fkey FOREIGN KEY (resolution_id) REFERENCES app.grievance_resolutions(id) ON DELETE RESTRICT",
            ],
            "fk_delete_cascade",
        )
        # 3. Weakened CHECK constraint (extra action_type / tautology)
        _assert_fault_rejected(
            isolated,
            [
                "ALTER TABLE app.grievance_feedback_requests DROP CONSTRAINT grievance_feedback_requests_action_type_check",
                "ALTER TABLE app.grievance_feedback_requests ADD CONSTRAINT grievance_feedback_requests_action_type_check CHECK (action_type IN ('CONFIRM_RESOLUTION', 'DISPUTE_RESOLUTION', 'REOPEN_CLOSED_GRIEVANCE', 'AUTO_CLOSE'))",
            ],
            [
                "ALTER TABLE app.grievance_feedback_requests DROP CONSTRAINT grievance_feedback_requests_action_type_check",
                "ALTER TABLE app.grievance_feedback_requests ADD CONSTRAINT grievance_feedback_requests_action_type_check CHECK (action_type IN ('CONFIRM_RESOLUTION', 'DISPUTE_RESOLUTION', 'REOPEN_CLOSED_GRIEVANCE'))",
            ],
            "extra_action_type",
        )
        _assert_fault_rejected(
            isolated,
            [
                "ALTER TABLE app.grievance_feedback DROP CONSTRAINT grievance_feedback_rating_check",
                "ALTER TABLE app.grievance_feedback ADD CONSTRAINT grievance_feedback_rating_check CHECK (true)",
            ],
            [
                "ALTER TABLE app.grievance_feedback DROP CONSTRAINT grievance_feedback_rating_check",
                "ALTER TABLE app.grievance_feedback ADD CONSTRAINT grievance_feedback_rating_check CHECK (satisfaction_rating IS NULL OR (satisfaction_rating >= 1 AND satisfaction_rating <= 5))",
            ],
            "tautology_check",
        )
        # 4. Removed uniqueness / wrong sort index direction
        _assert_fault_rejected(
            isolated,
            [
                "DROP INDEX app.grievance_feedback_citizen_created_idx",
                "CREATE INDEX grievance_feedback_citizen_created_idx ON app.grievance_feedback (citizen_id, created_at ASC, id ASC)",
            ],
            [
                "DROP INDEX app.grievance_feedback_citizen_created_idx",
                "CREATE INDEX grievance_feedback_citizen_created_idx ON app.grievance_feedback (citizen_id, created_at DESC, id DESC)",
            ],
            "wrong_index_direction",
        )
        # 5. Disabled trigger
        _assert_fault_rejected(
            isolated,
            ["ALTER TABLE app.grievance_feedback DISABLE TRIGGER grievance_feedback_append_only_row"],
            ["ALTER TABLE app.grievance_feedback ENABLE TRIGGER grievance_feedback_append_only_row"],
            "disabled_trigger",
        )
        # 6. Unsafe function search_path
        _assert_fault_rejected(
            isolated,
            ["ALTER FUNCTION app.prevent_grievance_feedback_history_mutation() RESET search_path"],
            ["ALTER FUNCTION app.prevent_grievance_feedback_history_mutation() SET search_path = ''"],
            "unsafe_search_path",
        )
        # 7. Disabled RLS & client privileges & function execute grant
        _assert_fault_rejected(
            isolated,
            ["ALTER TABLE app.grievance_feedback DISABLE ROW LEVEL SECURITY"],
            ["ALTER TABLE app.grievance_feedback ENABLE ROW LEVEL SECURITY"],
            "disabled_rls",
        )
        _assert_fault_rejected(
            isolated,
            ["GRANT SELECT ON app.grievance_feedback TO anon"],
            ["REVOKE ALL ON TABLE app.grievance_feedback FROM anon"],
            "anon_table_grant",
        )
        _assert_fault_rejected(
            isolated,
            ["GRANT SELECT (dispute_reason) ON app.grievance_feedback TO authenticated"],
            ["REVOKE ALL ON TABLE app.grievance_feedback FROM authenticated"],
            "authenticated_column_grant",
        )
        _assert_fault_rejected(
            isolated,
            ["GRANT EXECUTE ON FUNCTION app.enforce_grievance_feedback_integrity() TO authenticated"],
            ["REVOKE EXECUTE ON FUNCTION app.enforce_grievance_feedback_integrity() FROM authenticated"],
            "function_execute_grant",
        )
        # 8. Missing table detected cleanly
        _assert_fault_rejected(
            isolated,
            ["DROP TABLE app.grievance_feedback_requests"],
            [],
            "missing_table",
        )
    finally:
        cleanup_isolated_grievance_database(bootstrap, isolated)
        after_parent = capture_feedback_db_fingerprint(bootstrap.engine)
        bootstrap.engine.dispose()
        assert before_parent == after_parent
