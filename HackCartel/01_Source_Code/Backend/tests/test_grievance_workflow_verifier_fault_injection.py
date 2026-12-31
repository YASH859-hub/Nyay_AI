from __future__ import annotations

import os

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from backend.tests.grievance_workflow_db_support import (
    VERIFICATION_5B_SQL_PATH,
    apply_migration_007,
    capture_workflow_db_fingerprint,
    cleanup_isolated_grievance_database,
    provision_isolated_workflow_database,
    validate_disposable_grievance_bootstrap,
)
from scripts.ci.verify_phase_5b_postgres import (
    evaluate_sql_verification_file,
    verify_phase_5b_sql,
)
from scripts.verify_grievance_workflow import _run_sql_verification_assertions

pytestmark = pytest.mark.integration


def _assert_all_verifiers_fail_then_restore(isolated, table: str, constraint_name: str, alter_drop_add: str, restore_add: str) -> None:
    with isolated.engine.begin() as tx:
        tx.execute(text(f"ALTER TABLE app.{table} DROP CONSTRAINT {constraint_name}; {alter_drop_add}"))

    try:
        # 1. Migration 007 reapplication MUST reject drift
        with pytest.raises(DBAPIError, match="Schema drift"):
            apply_migration_007(isolated.engine)

        # 2. Python verifier MUST fail
        with isolated.engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            s_ok, _, _, _, diag = _run_sql_verification_assertions(conn)
            assert s_ok is False, f"Expected Python verifier failure for {constraint_name}, got diag={diag}"

        # 3. Real SQL verification file execution & CI helper MUST fail
        sql_ok, summary, _ = evaluate_sql_verification_file(isolated.engine, VERIFICATION_5B_SQL_PATH)
        assert sql_ok is False
        assert summary["phase_5b_schema_and_security_ready"] is False
        ci_res = verify_phase_5b_sql(isolated.engine, VERIFICATION_5B_SQL_PATH)
        assert ci_res["schema_and_security_ready"] is False
    finally:
        with isolated.engine.begin() as tx:
            tx.execute(text(f"ALTER TABLE app.{table} DROP CONSTRAINT IF EXISTS {constraint_name}; {restore_add}"))

    # Confirmation after restore: all pass
    apply_migration_007(isolated.engine)
    sql_ok, summary, errs = evaluate_sql_verification_file(isolated.engine, VERIFICATION_5B_SQL_PATH)
    assert sql_ok is True and summary["phase_5b_schema_and_security_ready"] is True, errs


def test_workflow_verifier_rejects_every_semantic_constraint_and_security_tamper():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip("Set RUN_DB_INTEGRATION_TESTS=true to run PostgreSQL verifier fault-injection tests.")

    bootstrap = validate_disposable_grievance_bootstrap()
    before_parent = capture_workflow_db_fingerprint(bootstrap.engine)
    isolated = provision_isolated_workflow_database(bootstrap, apply_migration_007_flag=True)
    try:
        # Baseline clean DB passes all checks including full SQL file
        sql_ok, summary, errs = evaluate_sql_verification_file(isolated.engine, VERIFICATION_5B_SQL_PATH)
        assert sql_ok is True and summary["phase_5b_schema_and_security_ready"] is True and summary["phase_5b_workflow_integrity_ready"] is True, errs

        # Scenario E & Section 8.4 invalid cycle constraints
        restore_cycle = "ALTER TABLE app.grievance_resolutions ADD CONSTRAINT grievance_resolutions_cycle_check CHECK (resolution_cycle >= 1)"
        for bad_expr in (
            "CHECK (resolution_cycle >= 0)",
            "CHECK (resolution_cycle >= -10)",
            "CHECK (resolution_cycle <= 1)",
            "CHECK (resolution_cycle IS NOT NULL)",
            "CHECK (true)",
            "CHECK (resolution_cycle >= 1 OR TRUE)",
        ):
            _assert_all_verifiers_fail_then_restore(
                isolated,
                "grievance_resolutions",
                "grievance_resolutions_cycle_check",
                f"ALTER TABLE app.grievance_resolutions ADD CONSTRAINT grievance_resolutions_cycle_check {bad_expr}",
                restore_cycle,
            )

        # Reduced min length + missing trim check on public_resolution_summary
        _assert_all_verifiers_fail_then_restore(
            isolated,
            "grievance_resolutions",
            "grievance_resolutions_public_summary_check",
            "ALTER TABLE app.grievance_resolutions ADD CONSTRAINT grievance_resolutions_public_summary_check CHECK (char_length(public_resolution_summary) BETWEEN 5 AND 5000)",
            "ALTER TABLE app.grievance_resolutions ADD CONSTRAINT grievance_resolutions_public_summary_check CHECK (char_length(btrim(public_resolution_summary)) BETWEEN 20 AND 2000 AND public_resolution_summary = btrim(public_resolution_summary))",
        )

        # Extra unauthorized enum value in audit action_type
        _assert_all_verifiers_fail_then_restore(
            isolated,
            "grievance_workflow_audit",
            "grievance_workflow_audit_action_type_check",
            "ALTER TABLE app.grievance_workflow_audit ADD CONSTRAINT grievance_workflow_audit_action_type_check CHECK (action_type IN ('ASSIGN', 'REASSIGN', 'START_WORK', 'RESOLVE', 'FORCE_CLOSE'))",
            "ALTER TABLE app.grievance_workflow_audit ADD CONSTRAINT grievance_workflow_audit_action_type_check CHECK (action_type IN ('ASSIGN', 'REASSIGN', 'START_WORK', 'RESOLVE'))",
        )

        # Unvalidated NOT VALID constraint rejected
        _assert_all_verifiers_fail_then_restore(
            isolated,
            "grievance_resolutions",
            "grievance_resolutions_cycle_check",
            "ALTER TABLE app.grievance_resolutions ADD CONSTRAINT grievance_resolutions_cycle_check CHECK (resolution_cycle >= 1) NOT VALID",
            restore_cycle,
        )

        # Non-unique replacement of partial unique index rejected
        with isolated.engine.begin() as tx:
            tx.execute(text("DROP INDEX app.grievance_assignments_one_active_per_grievance_idx"))
            tx.execute(text("CREATE INDEX grievance_assignments_one_active_per_grievance_idx ON app.grievance_assignments (grievance_id)"))
        with isolated.engine.connect() as conn:
            _, i_ok, _, _, _ = _run_sql_verification_assertions(conn)
            assert i_ok is False
        sql_ok, _, _ = evaluate_sql_verification_file(isolated.engine, VERIFICATION_5B_SQL_PATH)
        assert sql_ok is False
        with isolated.engine.begin() as tx:
            tx.execute(text("DROP INDEX app.grievance_assignments_one_active_per_grievance_idx"))
            tx.execute(text("CREATE UNIQUE INDEX grievance_assignments_one_active_per_grievance_idx ON app.grievance_assignments (grievance_id) WHERE is_active IS TRUE"))

        # RLS disable & anon table grant rejected
        with isolated.engine.begin() as tx:
            tx.execute(text("ALTER TABLE app.grievance_resolutions DISABLE ROW LEVEL SECURITY"))
        sql_ok, _, _ = evaluate_sql_verification_file(isolated.engine, VERIFICATION_5B_SQL_PATH)
        assert sql_ok is False
        with isolated.engine.begin() as tx:
            tx.execute(text("ALTER TABLE app.grievance_resolutions ENABLE ROW LEVEL SECURITY"))
            tx.execute(text("GRANT USAGE ON SCHEMA app TO anon; GRANT SELECT ON app.grievance_assignments TO anon"))
        sql_ok, _, _ = evaluate_sql_verification_file(isolated.engine, VERIFICATION_5B_SQL_PATH)
        assert sql_ok is False
        with isolated.engine.begin() as tx:
            tx.execute(text("REVOKE ALL ON app.grievance_assignments FROM anon; REVOKE USAGE ON SCHEMA app FROM anon"))
    finally:
        cleanup_isolated_grievance_database(bootstrap, isolated)
        after_parent = capture_workflow_db_fingerprint(bootstrap.engine)
        bootstrap.engine.dispose()
        assert before_parent == after_parent
