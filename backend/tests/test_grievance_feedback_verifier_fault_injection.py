from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from backend.tests.grievance_feedback_db_support import (
    VERIFICATION_5C_SQL_PATH,
    apply_migration_008,
    capture_feedback_db_fingerprint,
    cleanup_isolated_grievance_database,
    execute_migration_008_in_transaction,
    make_synthetic_tracking_number,
    provision_isolated_feedback_database,
    validate_disposable_grievance_bootstrap,
)
from scripts.ci.verify_phase_5c_postgres import (
    evaluate_phase_5c_sql_file,
    verify_phase_5c_sql,
)
from scripts.verify_grievance_feedback import (
    _probe_feedback_immutability_trigger,
    _run_sql_verification_assertions,
)

pytestmark = pytest.mark.integration


def _require_integration():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip("Set RUN_DB_INTEGRATION_TESTS=true to run PostgreSQL 5C verifier fault-injection tests.")


def _assert_fault_rejected(
    isolated,
    setup_sql: list[str],
    cleanup_sql: list[str],
    label: str,
    *,
    expected_flags: tuple[bool, bool, bool, bool],
    expected_diag_token: str,
    also_check_migration: bool = False,
) -> None:
    try:
        with isolated.engine.begin() as tx:
            for stmt in setup_sql:
                tx.execute(text(stmt))

        # 1. Standalone SQL verification detects schema fault independently of Python verifier
        sql_overall, sql_sum, _ = evaluate_phase_5c_sql_file(isolated.engine, VERIFICATION_5C_SQL_PATH)
        assert sql_overall is False, f"Standalone SQL verifier failed to reject {label}"
        assert sql_sum["sql_execution_ok"] is True and sql_sum["sql_structure_ok"] is True
        assert sql_sum["schema_and_security_ready"] is False, f"Standalone SQL schema check passed unexpectedly for {label}"
        assert sql_sum["feedback_integrity_ready"] is True, f"Standalone SQL integrity check unexpectedly failed for {label}"

        # 2. Standalone Python verification detects fault in exact category with sanitized diagnostic
        with isolated.engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            s_ok, i_ok, p_ok, d_ok, diag = _run_sql_verification_assertions(conn)
            conn.rollback()
        assert (s_ok, i_ok, p_ok, d_ok) == expected_flags, (
            f"Unexpected category flags for {label}: got {(s_ok, i_ok, p_ok, d_ok)} diag={diag!r}"
        )
        assert diag is not None and expected_diag_token in diag, (
            f"Expected diagnostic '{expected_diag_token}' for {label}, got {diag!r}"
        )

        # 3. Combined verifier marks schema invalid, data intact, and overall False
        ci_res = verify_phase_5c_sql(isolated.engine, VERIFICATION_5C_SQL_PATH)
        assert ci_res["sql_execution_ok"] is True and ci_res["sql_structure_ok"] is True
        assert ci_res["schema_and_security_ready"] is False
        assert ci_res["feedback_integrity_ready"] is True
        assert ci_res["overall_ready"] is False

        if also_check_migration:
            with pytest.raises(DBAPIError) as exc_mig:
                with isolated.engine.begin() as tx:
                    execute_migration_008_in_transaction(tx)
            orig = getattr(exc_mig.value, "orig", exc_mig.value)
            assert getattr(orig, "sqlstate", None) == "P0001"
    finally:
        if cleanup_sql:
            with isolated.engine.begin() as tx:
                for stmt in cleanup_sql:
                    tx.execute(text(stmt))
            sql_restored, sql_sum_restored, _ = evaluate_phase_5c_sql_file(isolated.engine, VERIFICATION_5C_SQL_PATH)
            assert sql_restored is True and sql_sum_restored["overall_ready"] is True
            with isolated.engine.connect() as conn:
                conn.execute(text("SET TRANSACTION READ ONLY"))
                assert _run_sql_verification_assertions(conn)[:4] == (True, True, True, True)
                conn.rollback()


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

        # 1. Wrong column type / nullability & schema drift NULL-default traps (D4.3)
        _assert_fault_rejected(
            isolated,
            ["ALTER TABLE app.grievance_feedback ALTER COLUMN confirmation_comment SET NOT NULL"],
            ["ALTER TABLE app.grievance_feedback ALTER COLUMN confirmation_comment DROP NOT NULL"],
            "nullability",
            expected_flags=(False, True, True, True),
            expected_diag_token="bad_cols=['grievance_feedback.confirmation_comment']",
            also_check_migration=True,
        )
        _assert_fault_rejected(
            isolated,
            ["ALTER TABLE app.grievance_feedback ALTER COLUMN citizen_id SET DEFAULT pg_catalog.gen_random_uuid()"],
            ["ALTER TABLE app.grievance_feedback ALTER COLUMN citizen_id DROP DEFAULT"],
            "unexpected_uuid_default",
            expected_flags=(False, True, True, True),
            expected_diag_token="bad_cols=['grievance_feedback.citizen_id']",
            also_check_migration=True,
        )
        _assert_fault_rejected(
            isolated,
            ["ALTER TABLE app.grievance_feedback ALTER COLUMN confirmation_comment SET DEFAULT 'unexpected'"],
            ["ALTER TABLE app.grievance_feedback ALTER COLUMN confirmation_comment DROP DEFAULT"],
            "unexpected_text_default",
            expected_flags=(False, True, True, True),
            expected_diag_token="bad_cols=['grievance_feedback.confirmation_comment']",
            also_check_migration=True,
        )
        _assert_fault_rejected(
            isolated,
            ["ALTER TABLE app.grievance_feedback ALTER COLUMN id DROP DEFAULT"],
            ["ALTER TABLE app.grievance_feedback ALTER COLUMN id SET DEFAULT pg_catalog.gen_random_uuid()"],
            "missing_uuid_default",
            expected_flags=(False, True, True, True),
            expected_diag_token="bad_cols=['grievance_feedback.id']",
            also_check_migration=True,
        )
        _assert_fault_rejected(
            isolated,
            ["ALTER TABLE app.grievance_feedback ALTER COLUMN created_at DROP DEFAULT"],
            ["ALTER TABLE app.grievance_feedback ALTER COLUMN created_at SET DEFAULT pg_catalog.now()"],
            "missing_timestamp_default",
            expected_flags=(False, True, True, True),
            expected_diag_token="bad_cols=['grievance_feedback.created_at']",
            also_check_migration=True,
        )
        _assert_fault_rejected(
            isolated,
            ["ALTER TABLE app.grievance_reopenings ALTER COLUMN resulting_status SET DEFAULT 'CLOSED'"],
            ["ALTER TABLE app.grievance_reopenings ALTER COLUMN resulting_status SET DEFAULT 'REOPENED'"],
            "wrong_reopened_default",
            expected_flags=(False, True, True, True),
            expected_diag_token="bad_cols=['grievance_reopenings.resulting_status']",
            also_check_migration=True,
        )

        # 2. Foreign key schema, referenced column, composite order, ON DELETE, ON UPDATE, and validation drift (D4.3)
        _assert_fault_rejected(
            isolated,
            [
                "CREATE SCHEMA rogue_app",
                "CREATE TABLE rogue_app.profiles (id uuid PRIMARY KEY)",
                "ALTER TABLE app.grievance_feedback DROP CONSTRAINT grievance_feedback_citizen_id_fkey",
                "ALTER TABLE app.grievance_feedback ADD CONSTRAINT grievance_feedback_citizen_id_fkey FOREIGN KEY (citizen_id) REFERENCES rogue_app.profiles(id) ON DELETE RESTRICT ON UPDATE NO ACTION",
            ],
            [
                "ALTER TABLE app.grievance_feedback DROP CONSTRAINT grievance_feedback_citizen_id_fkey",
                "ALTER TABLE app.grievance_feedback ADD CONSTRAINT grievance_feedback_citizen_id_fkey FOREIGN KEY (citizen_id) REFERENCES app.profiles(id) ON DELETE RESTRICT ON UPDATE NO ACTION",
                "DROP SCHEMA rogue_app CASCADE",
            ],
            "fk_wrong_target_schema",
            expected_flags=(False, True, True, True),
            expected_diag_token="bad_fks=['grievance_feedback.grievance_feedback_citizen_id_fkey']",
            also_check_migration=True,
        )
        _assert_fault_rejected(
            isolated,
            [
                "ALTER TABLE app.grievance_feedback_requests DROP CONSTRAINT grievance_feedback_requests_resolution_id_fkey",
                "ALTER TABLE app.grievance_feedback_requests ADD CONSTRAINT grievance_feedback_requests_resolution_id_fkey FOREIGN KEY (resolution_id) REFERENCES app.grievance_feedback(resolution_id) ON DELETE RESTRICT ON UPDATE NO ACTION",
            ],
            [
                "ALTER TABLE app.grievance_feedback_requests DROP CONSTRAINT grievance_feedback_requests_resolution_id_fkey",
                "ALTER TABLE app.grievance_feedback_requests ADD CONSTRAINT grievance_feedback_requests_resolution_id_fkey FOREIGN KEY (resolution_id) REFERENCES app.grievance_resolutions(id) ON DELETE RESTRICT ON UPDATE NO ACTION",
            ],
            "fk_wrong_ref_table_col",
            expected_flags=(False, True, True, True),
            expected_diag_token="bad_fks=['grievance_feedback_requests.grievance_feedback_requests_resolution_id_fkey']",
            also_check_migration=True,
        )
        _assert_fault_rejected(
            isolated,
            [
                "ALTER TABLE app.grievance_reopenings DROP CONSTRAINT grievance_reopenings_feedback_scope_fkey",
                "ALTER TABLE app.grievance_feedback DROP CONSTRAINT grievance_feedback_identity_key",
                "ALTER TABLE app.grievance_feedback ADD CONSTRAINT grievance_feedback_identity_key UNIQUE (id, resolution_id, grievance_id, citizen_id)",
                "ALTER TABLE app.grievance_reopenings ADD CONSTRAINT grievance_reopenings_feedback_scope_fkey FOREIGN KEY (related_feedback_id, resolution_id, grievance_id, citizen_id) REFERENCES app.grievance_feedback(id, resolution_id, grievance_id, citizen_id) ON DELETE RESTRICT ON UPDATE NO ACTION",
            ],
            [
                "ALTER TABLE app.grievance_reopenings DROP CONSTRAINT grievance_reopenings_feedback_scope_fkey",
                "ALTER TABLE app.grievance_feedback DROP CONSTRAINT grievance_feedback_identity_key",
                "ALTER TABLE app.grievance_feedback ADD CONSTRAINT grievance_feedback_identity_key UNIQUE (id, grievance_id, resolution_id, citizen_id)",
                "ALTER TABLE app.grievance_reopenings ADD CONSTRAINT grievance_reopenings_feedback_scope_fkey FOREIGN KEY (related_feedback_id, grievance_id, resolution_id, citizen_id) REFERENCES app.grievance_feedback(id, grievance_id, resolution_id, citizen_id) ON DELETE RESTRICT ON UPDATE NO ACTION",
            ],
            "fk_wrong_composite_col_order",
            expected_flags=(False, False, True, True),
            expected_diag_token="bad_fks=['grievance_reopenings.grievance_reopenings_feedback_scope_fkey']",
            also_check_migration=True,
        )
        _assert_fault_rejected(
            isolated,
            [
                "ALTER TABLE app.grievance_feedback_requests DROP CONSTRAINT grievance_feedback_requests_resolution_id_fkey",
                "ALTER TABLE app.grievance_feedback_requests ADD CONSTRAINT grievance_feedback_requests_resolution_id_fkey FOREIGN KEY (resolution_id) REFERENCES app.grievance_resolutions(id) ON DELETE CASCADE ON UPDATE NO ACTION",
            ],
            [
                "ALTER TABLE app.grievance_feedback_requests DROP CONSTRAINT grievance_feedback_requests_resolution_id_fkey",
                "ALTER TABLE app.grievance_feedback_requests ADD CONSTRAINT grievance_feedback_requests_resolution_id_fkey FOREIGN KEY (resolution_id) REFERENCES app.grievance_resolutions(id) ON DELETE RESTRICT ON UPDATE NO ACTION",
            ],
            "fk_delete_cascade",
            expected_flags=(False, True, True, True),
            expected_diag_token="bad_fks=['grievance_feedback_requests.grievance_feedback_requests_resolution_id_fkey']",
            also_check_migration=True,
        )
        _assert_fault_rejected(
            isolated,
            [
                "ALTER TABLE app.grievance_feedback_requests DROP CONSTRAINT grievance_feedback_requests_resolution_id_fkey",
                "ALTER TABLE app.grievance_feedback_requests ADD CONSTRAINT grievance_feedback_requests_resolution_id_fkey FOREIGN KEY (resolution_id) REFERENCES app.grievance_resolutions(id) ON DELETE RESTRICT ON UPDATE CASCADE",
            ],
            [
                "ALTER TABLE app.grievance_feedback_requests DROP CONSTRAINT grievance_feedback_requests_resolution_id_fkey",
                "ALTER TABLE app.grievance_feedback_requests ADD CONSTRAINT grievance_feedback_requests_resolution_id_fkey FOREIGN KEY (resolution_id) REFERENCES app.grievance_resolutions(id) ON DELETE RESTRICT ON UPDATE NO ACTION",
            ],
            "fk_update_cascade",
            expected_flags=(False, True, True, True),
            expected_diag_token="bad_fks=['grievance_feedback_requests.grievance_feedback_requests_resolution_id_fkey']",
            also_check_migration=True,
        )
        _assert_fault_rejected(
            isolated,
            [
                "ALTER TABLE app.grievance_feedback_requests DROP CONSTRAINT grievance_feedback_requests_resolution_id_fkey",
                "ALTER TABLE app.grievance_feedback_requests ADD CONSTRAINT grievance_feedback_requests_resolution_id_fkey FOREIGN KEY (resolution_id) REFERENCES app.grievance_resolutions(id) ON DELETE RESTRICT ON UPDATE NO ACTION NOT VALID",
            ],
            [
                "ALTER TABLE app.grievance_feedback_requests DROP CONSTRAINT grievance_feedback_requests_resolution_id_fkey",
                "ALTER TABLE app.grievance_feedback_requests ADD CONSTRAINT grievance_feedback_requests_resolution_id_fkey FOREIGN KEY (resolution_id) REFERENCES app.grievance_resolutions(id) ON DELETE RESTRICT ON UPDATE NO ACTION",
            ],
            "fk_not_valid",
            expected_flags=(False, True, True, True),
            expected_diag_token="bad_fks=['grievance_feedback_requests.grievance_feedback_requests_resolution_id_fkey']",
            also_check_migration=True,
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
            expected_flags=(False, True, True, True),
            expected_diag_token="bad_checks=['grievance_feedback_requests.grievance_feedback_requests_action_type_check']",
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
            expected_flags=(False, True, True, True),
            expected_diag_token="bad_checks=['grievance_feedback.grievance_feedback_rating_check']",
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
            expected_flags=(True, False, True, True),
            expected_diag_token="bad_indexes=['grievance_feedback.grievance_feedback_citizen_created_idx']",
        )

        # 5. Disabled trigger (catalog AND behavioral trigger probe FIX-05)
        _assert_fault_rejected(
            isolated,
            ["ALTER TABLE app.grievance_feedback DISABLE TRIGGER grievance_feedback_append_only_row"],
            ["ALTER TABLE app.grievance_feedback ENABLE TRIGGER grievance_feedback_append_only_row"],
            "disabled_trigger",
            expected_flags=(True, False, True, True),
            expected_diag_token="bad_triggers=['grievance_feedback.grievance_feedback_append_only_row']",
        )

        # 6. Unsafe function search_path
        _assert_fault_rejected(
            isolated,
            ["ALTER FUNCTION app.prevent_grievance_feedback_history_mutation() RESET search_path"],
            ["ALTER FUNCTION app.prevent_grievance_feedback_history_mutation() SET search_path = ''"],
            "unsafe_search_path",
            expected_flags=(True, False, True, True),
            expected_diag_token="bad_fns=['prevent_grievance_feedback_history_mutation']",
        )

        # 7. Disabled RLS & client privileges & function execute grant
        _assert_fault_rejected(
            isolated,
            ["ALTER TABLE app.grievance_feedback DISABLE ROW LEVEL SECURITY"],
            ["ALTER TABLE app.grievance_feedback ENABLE ROW LEVEL SECURITY"],
            "disabled_rls",
            expected_flags=(True, True, False, True),
            expected_diag_token="rls_disabled",
        )
        _assert_fault_rejected(
            isolated,
            ["GRANT SELECT ON app.grievance_feedback TO anon"],
            ["REVOKE ALL ON TABLE app.grievance_feedback FROM anon"],
            "anon_table_grant",
            expected_flags=(True, True, False, True),
            expected_diag_token="exposed_table_privileges",
        )
        _assert_fault_rejected(
            isolated,
            ["GRANT SELECT (dispute_reason) ON app.grievance_feedback TO authenticated"],
            ["REVOKE ALL ON TABLE app.grievance_feedback FROM authenticated"],
            "authenticated_column_grant",
            expected_flags=(True, True, False, True),
            expected_diag_token="exposed_column_privileges",
        )
        _assert_fault_rejected(
            isolated,
            ["GRANT EXECUTE ON FUNCTION app.enforce_grievance_feedback_integrity() TO authenticated"],
            ["REVOKE EXECUTE ON FUNCTION app.enforce_grievance_feedback_integrity() FROM authenticated"],
            "function_execute_grant",
            expected_flags=(True, False, True, True),
            expected_diag_token="bad_fns=['enforce_grievance_feedback_integrity']",
        )

        # 8. Missing table detected cleanly by both SQL and Python verifiers (destructive -> verified last)
        with isolated.engine.begin() as tx:
            tx.execute(text("DROP TABLE app.grievance_feedback_requests"))
        sql_drop_ok, sql_drop_sum, _ = evaluate_phase_5c_sql_file(isolated.engine, VERIFICATION_5C_SQL_PATH)
        assert sql_drop_ok is False and sql_drop_sum["schema_and_security_ready"] is False and sql_drop_sum["feedback_integrity_ready"] is False
        with isolated.engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            res_drop = _run_sql_verification_assertions(conn)
            conn.rollback()
        assert res_drop[:4] == (False, False, False, False) and "missing" in str(res_drop[4]).lower()
    finally:
        cleanup_isolated_grievance_database(bootstrap, isolated)
        after_parent = capture_feedback_db_fingerprint(bootstrap.engine)
        bootstrap.engine.dispose()
        assert before_parent == after_parent


def test_feedback_verifier_detects_disabled_trigger_and_corrupted_outcomes():
    _require_integration()
    bootstrap = validate_disposable_grievance_bootstrap()
    before_parent = capture_feedback_db_fingerprint(bootstrap.engine)
    isolated = provision_isolated_feedback_database(bootstrap, apply_migration_008_flag=True)
    try:
        cit, sup, off = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        gid, aid, rid, fb_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        req_id = uuid.uuid4()
        with isolated.engine.begin() as tx:
            for uid in (cit, sup, off):
                tx.execute(text("INSERT INTO auth.users(id) VALUES (:id)"), {"id": uid})
            for uid, name, role, tal in (
                (cit, "Probe Cit", "CITIZEN", "Nanded"),
                (sup, "Probe Sup", "STAFF", None),
                (off, "Probe Off", "STAFF", None),
            ):
                tx.execute(text("UPDATE app.profiles SET display_name = :n, platform_role = :r, taluka_name = :t, is_active = true WHERE id = :id"), {"id": uid, "n": name, "r": role, "t": tal})
            sm = tx.execute(text("INSERT INTO app.department_memberships(id, user_id, department_id, department_role, is_active) VALUES (:m, :u, 'D001', 'SUPERVISOR', true) RETURNING id"), {"m": uuid.uuid4(), "u": sup}).scalar_one()
            om = tx.execute(text("INSERT INTO app.department_memberships(id, user_id, department_id, department_role, is_active) VALUES (:m, :u, 'D001', 'OFFICER', true) RETURNING id"), {"m": uuid.uuid4(), "u": off}).scalar_one()
            tx.execute(text("WITH ts AS (SELECT now() AS t) INSERT INTO app.grievances(id, tracking_number, citizen_id, title, description, original_language, category_id, department_id, taluka_name, status, priority, sla_days, sla_due_at, is_sensitive, identity_hiding, auto_resolution_allowed, submitted_at) SELECT :g, :trk, :c, 'Probe Title', 'Probe grievance body.', 'en', 'C001', 'D001', 'Nanded', 'IN_PROGRESS', 'HIGH', 5, ts.t + interval '120 hours', false, false, true, ts.t FROM ts"), {"g": gid, "trk": make_synthetic_tracking_number("VFIPROBE", 1), "c": cit})
            tx.execute(text("INSERT INTO app.grievance_assignments(id, grievance_id, department_id, officer_membership_id, assigned_by_membership_id) VALUES (:a, :g, 'D001', :o, :s)"), {"a": aid, "g": gid, "o": om, "s": sm})
            tx.execute(text("INSERT INTO app.grievance_resolutions(id, grievance_id, assignment_id, resolved_by_membership_id, department_id, resolution_cycle, public_resolution_summary) VALUES (:r, :g, :a, :o, 'D001', 1, 'Probe resolution summary.')"), {"r": rid, "g": gid, "a": aid, "o": om})
            tx.execute(text("UPDATE app.grievance_assignments SET is_active = false, ended_at = now(), ended_by_membership_id = :o, end_reason = 'Resolved' WHERE id = :a"), {"a": aid, "o": om})
            tx.execute(text("UPDATE app.grievances SET status = 'RESOLVED', version = 4 WHERE id = :g"), {"g": gid})
            tx.execute(text("INSERT INTO app.grievance_feedback(id, grievance_id, resolution_id, resolution_cycle, citizen_id, decision, previous_status, resulting_status, resulting_version) VALUES (:f, :g, :r, 1, :c, 'CONFIRM', 'RESOLVED', 'CLOSED', 5)"), {"f": fb_id, "g": gid, "r": rid, "c": cit})
            tx.execute(text("UPDATE app.grievances SET status = 'CLOSED', version = 5 WHERE id = :g"), {"g": gid})
            tx.execute(text("INSERT INTO app.grievance_feedback_requests(id, actor_user_id, grievance_id, resolution_id, action_type, idempotency_key, request_fingerprint, previous_status, resulting_status, resulting_version, result_reference) VALUES (:rq, :c, :g, :r, 'CONFIRM_RESOLUTION', :k, :fp, 'RESOLVED', 'CLOSED', 5, :f)"), {"rq": req_id, "c": cit, "g": gid, "r": rid, "k": uuid.uuid4(), "fp": "a" * 64, "f": fb_id})

        # Behavioral trigger verification: enabled -> PASS, disabled -> FAIL (trigger did not block update), restored -> PASS
        assert _probe_feedback_immutability_trigger(isolated.engine, fb_id) == (True, None)
        with isolated.engine.begin() as tx:
            tx.execute(text("ALTER TABLE app.grievance_feedback DISABLE TRIGGER grievance_feedback_append_only_row"))
        ok_dis, diag_dis = _probe_feedback_immutability_trigger(isolated.engine, fb_id)
        assert ok_dis is False and diag_dis == "immutability_trigger_did_not_block_update"
        with isolated.engine.begin() as tx:
            tx.execute(text("ALTER TABLE app.grievance_feedback ENABLE TRIGGER grievance_feedback_append_only_row"))
        assert _probe_feedback_immutability_trigger(isolated.engine, fb_id) == (True, None)

        # Persisted outcome corruption (E3.6): inject broken request outcome inside isolated disposable DB
        with isolated.engine.begin() as tx:
            tx.execute(text("SET LOCAL app.allow_feedback_maintenance = 'true'"))
            tx.execute(text("UPDATE app.grievance_feedback_requests SET result_reference = :bad_ref WHERE id = :rq"), {"bad_ref": uuid.uuid4(), "rq": req_id})

        sql_ok_corrupt, sql_sum_corrupt, sql_errs_corrupt = evaluate_phase_5c_sql_file(isolated.engine, VERIFICATION_5C_SQL_PATH)
        assert sql_ok_corrupt is False
        assert sql_sum_corrupt["sql_execution_ok"] is True and sql_sum_corrupt["sql_structure_ok"] is True
        assert sql_sum_corrupt["schema_and_security_ready"] is True
        assert sql_sum_corrupt["feedback_integrity_ready"] is False
        assert any("missing_feedback_request_outcomes" in e for e in sql_errs_corrupt)

        with isolated.engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            s_ok, i_ok, p_ok, d_ok, diag_d = _run_sql_verification_assertions(conn)
            conn.rollback()
        assert (s_ok, i_ok, p_ok, d_ok) == (True, True, True, False)
        assert diag_d is not None and "missing_feedback_request_outcomes" in diag_d

        ci_corrupt = verify_phase_5c_sql(isolated.engine, VERIFICATION_5C_SQL_PATH)
        assert ci_corrupt["sql_execution_ok"] is True
        assert ci_corrupt["sql_schema_and_security_ready"] is True
        assert ci_corrupt["python_schema_and_security_ready"] is True
        assert ci_corrupt["schema_and_security_ready"] is True
        assert ci_corrupt["sql_feedback_integrity_ready"] is False
        assert ci_corrupt["python_feedback_integrity_ready"] is False
        assert ci_corrupt["feedback_integrity_ready"] is False
        assert ci_corrupt["overall_ready"] is False
        assert ci_corrupt["diagnostic"] is not None and "missing_feedback_request_outcomes" in ci_corrupt["diagnostic"]
    finally:
        cleanup_isolated_grievance_database(bootstrap, isolated)
        after_parent = capture_feedback_db_fingerprint(bootstrap.engine)
        bootstrap.engine.dispose()
        assert before_parent == after_parent
