from __future__ import annotations

import os

import pytest
from sqlalchemy import text

from backend.tests.grievance_workflow_db_support import (
    capture_workflow_db_fingerprint,
    cleanup_isolated_grievance_database,
    provision_isolated_workflow_database,
    validate_disposable_grievance_bootstrap,
)
from scripts.verify_grievance_workflow import _run_sql_verification_assertions

pytestmark = pytest.mark.integration


def test_workflow_verifier_detects_rls_privilege_index_and_constraint_tampering():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip("Set RUN_DB_INTEGRATION_TESTS=true to run PostgreSQL verifier fault-injection tests.")

    bootstrap = validate_disposable_grievance_bootstrap()
    before_parent = capture_workflow_db_fingerprint(bootstrap.engine)
    isolated = provision_isolated_workflow_database(bootstrap, apply_migration_007_flag=True)
    try:
        # Baseline clean DB passes all 4 SQL categories
        with isolated.engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            s_ok, i_ok, p_ok, d_ok, _ = _run_sql_verification_assertions(conn)
            assert (s_ok, i_ok, p_ok, d_ok) == (True, True, True, True)

        # 1. Disable RLS -> priv check fails
        with isolated.engine.begin() as tx:
            tx.execute(text("ALTER TABLE app.grievance_resolutions DISABLE ROW LEVEL SECURITY"))
        with isolated.engine.connect() as conn:
            _, _, p_ok, _, _ = _run_sql_verification_assertions(conn)
            assert p_ok is False
        with isolated.engine.begin() as tx:
            tx.execute(text("ALTER TABLE app.grievance_resolutions ENABLE ROW LEVEL SECURITY"))

        # 2. Grant SELECT to anon -> priv check fails
        with isolated.engine.begin() as tx:
            tx.execute(text("GRANT USAGE ON SCHEMA app TO anon; GRANT SELECT ON app.grievance_assignments TO anon"))
        with isolated.engine.connect() as conn:
            _, _, p_ok, _, _ = _run_sql_verification_assertions(conn)
            assert p_ok is False
        with isolated.engine.begin() as tx:
            tx.execute(text("REVOKE ALL ON app.grievance_assignments FROM anon; REVOKE USAGE ON SCHEMA app FROM anon"))

        # 3. Drop partial unique index -> idx check fails
        with isolated.engine.begin() as tx:
            tx.execute(text("DROP INDEX app.grievance_assignments_one_active_per_grievance_idx"))
        with isolated.engine.connect() as conn:
            _, i_ok, _, _, _ = _run_sql_verification_assertions(conn)
            assert i_ok is False
        with isolated.engine.begin() as tx:
            tx.execute(
                text(
                    "CREATE UNIQUE INDEX grievance_assignments_one_active_per_grievance_idx "
                    "ON app.grievance_assignments (grievance_id) WHERE is_active IS TRUE"
                )
            )

        # 4. Replace CHECK constraint with OR true tautology -> schema check fails
        with isolated.engine.begin() as tx:
            tx.execute(
                text(
                    "ALTER TABLE app.grievance_resolutions DROP CONSTRAINT grievance_resolutions_cycle_check; "
                    "ALTER TABLE app.grievance_resolutions ADD CONSTRAINT grievance_resolutions_cycle_check "
                    "CHECK (resolution_cycle >= 1 OR true)"
                )
            )
        with isolated.engine.connect() as conn:
            s_ok, _, _, _, _ = _run_sql_verification_assertions(conn)
            assert s_ok is False
    finally:
        cleanup_isolated_grievance_database(bootstrap, isolated)
        after_parent = capture_workflow_db_fingerprint(bootstrap.engine)
        bootstrap.engine.dispose()
        assert before_parent == after_parent
