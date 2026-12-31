from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from backend.tests.grievance_feedback_db_support import (
    ROLLBACK_008_PATH,
    apply_migration_008,
    capture_feedback_db_fingerprint,
    cleanup_isolated_grievance_database,
    compare_active_child_ci_fingerprints,
    execute_migration_008_in_transaction,
    make_synthetic_tracking_number,
    provision_isolated_feedback_database,
    validate_disposable_grievance_bootstrap,
)
from scripts.ci.verify_phase_5c_postgres import (
    capture_feedback_ci_fingerprint,
    compare_feedback_ci_fingerprints,
)

pytestmark = pytest.mark.integration


def _require_integration():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip("Set RUN_DB_INTEGRATION_TESTS=true to run PostgreSQL 5C fault-injection tests.")


def _sqlstate(exc: BaseException) -> str | None:
    orig = getattr(exc, "orig", exc)
    return getattr(orig, "sqlstate", None)


def _constraint_name(exc: BaseException) -> str | None:
    orig = getattr(exc, "orig", exc)
    diag = getattr(orig, "diag", None)
    return getattr(diag, "constraint_name", None) if diag is not None else None


def _pg_error_message(exc: BaseException) -> str:
    orig = getattr(exc, "orig", exc)
    diag = getattr(orig, "diag", None)
    primary = getattr(diag, "message_primary", None) if diag is not None else None
    return str(primary or orig)


def _execute_failing_mutation(engine, sql_stmt: str, params: dict) -> DBAPIError:
    """Run one mutation inside an isolated transaction that always rolls back."""
    with engine.connect() as conn:
        trans = conn.begin()
        try:
            with pytest.raises(DBAPIError) as exc_info:
                conn.execute(text(sql_stmt), params)
        finally:
            trans.rollback()
    return exc_info.value


def _capture_feedback_rows_digest(engine) -> tuple[tuple, tuple, tuple]:
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        fb_rows = tuple(
            conn.execute(
                text(
                    "SELECT id, grievance_id, resolution_id, decision, resulting_version "
                    "FROM app.grievance_feedback ORDER BY id"
                )
            ).all()
        )
        ro_rows = tuple(
            conn.execute(
                text(
                    "SELECT id, grievance_id, resolution_id, related_feedback_id, reopening_source, resulting_version "
                    "FROM app.grievance_reopenings ORDER BY id"
                )
            ).all()
        )
        req_rows = tuple(
            conn.execute(
                text(
                    "SELECT id, actor_user_id, grievance_id, resolution_id, action_type, resulting_version, result_reference "
                    "FROM app.grievance_feedback_requests ORDER BY id"
                )
            ).all()
        )
        conn.rollback()
    return fb_rows, ro_rows, req_rows


def test_migration_008_reapplication_atomicity_and_guarded_rollback():
    _require_integration()
    bootstrap = validate_disposable_grievance_bootstrap()
    before_parent = capture_feedback_db_fingerprint(bootstrap.engine)
    isolated = provision_isolated_feedback_database(bootstrap, apply_migration_008_flag=True)
    try:
        rollback_sql = ROLLBACK_008_PATH.read_text(encoding="utf-8")

        # 1. Missing and explicit-false rollback authorization both fail (P0001)
        for stmt in (rollback_sql, "SET app.allow_feedback_rollback = 'false';\n" + rollback_sql, "SET app.allow_feedback_rollback = 'yes';\n" + rollback_sql):
            with pytest.raises(DBAPIError, match="Rollback blocked") as exc_rb:
                with isolated.engine.connect().execution_options(isolation_level="AUTOCOMMIT", no_parameters=True) as conn:
                    conn.exec_driver_sql(stmt)
            assert _sqlstate(exc_rb.value) == "P0001"

        # 2. Security drift preflight fails before touching tables
        with isolated.engine.begin() as tx:
            tx.execute(text("ALTER TABLE app.grievance_feedback DISABLE ROW LEVEL SECURITY"))
        with pytest.raises(DBAPIError, match="Security drift") as exc_sec:
            apply_migration_008(isolated.engine)
        assert _sqlstate(exc_sec.value) == "P0001"
        with isolated.engine.begin() as tx:
            tx.execute(text("ALTER TABLE app.grievance_feedback ENABLE ROW LEVEL SECURITY"))

        # 3. Empty DB allows confirmed guarded rollback and re-migration cleanly
        with isolated.engine.connect().execution_options(isolation_level="AUTOCOMMIT", no_parameters=True) as conn:
            conn.exec_driver_sql("SET app.allow_feedback_rollback = 'true';\n" + rollback_sql)
            assert conn.execute(text("SELECT to_regclass('app.grievance_feedback')")).scalar_one() is None
        apply_migration_008(isolated.engine)

        # 4. Semantic schema drift inside an explicit TX rolls back atomically via raw driver SQL (P0001)
        with pytest.raises(DBAPIError, match="Schema drift") as exc_drift:
            with isolated.engine.begin() as tx:
                tx.execute(text("ALTER TABLE app.grievance_feedback DROP CONSTRAINT grievance_feedback_cycle_check"))
                tx.execute(text("ALTER TABLE app.grievance_feedback ADD CONSTRAINT grievance_feedback_cycle_check CHECK (resolution_cycle >= 0)"))
                execute_migration_008_in_transaction(tx)
        assert _sqlstate(exc_drift.value) == "P0001"
        with isolated.engine.connect() as conn:
            expr = conn.execute(
                text(
                    "SELECT pg_catalog.pg_get_expr(conbin, conrelid) FROM pg_catalog.pg_constraint "
                    "WHERE conrelid = 'app.grievance_feedback'::regclass AND conname = 'grievance_feedback_cycle_check'"
                )
            ).scalar_one()
            assert ">= 1" in expr

        # 5. Populated Phase 5C tables preserved on reapplication & rollback REFUSED when populated
        cit_id, sup_id, off_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        gid, aid, rid, fb_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        with isolated.engine.begin() as tx:
            for uid in (cit_id, sup_id, off_id):
                tx.execute(text("INSERT INTO auth.users(id) VALUES (:id)"), {"id": uid})
            for uid, name, role, tal in (
                (cit_id, "Pop 5C Cit", "CITIZEN", "Nanded"),
                (sup_id, "Pop 5C Sup", "STAFF", None),
                (off_id, "Pop 5C Off", "STAFF", None),
            ):
                tx.execute(
                    text("UPDATE app.profiles SET display_name = :n, platform_role = :r, taluka_name = :t, is_active = true WHERE id = :id"),
                    {"id": uid, "n": name, "r": role, "t": tal},
                )
            sm = tx.execute(text("INSERT INTO app.department_memberships(id, user_id, department_id, department_role, is_active) VALUES (:m, :u, 'D001', 'SUPERVISOR', true) RETURNING id"), {"m": uuid.uuid4(), "u": sup_id}).scalar_one()
            om = tx.execute(text("INSERT INTO app.department_memberships(id, user_id, department_id, department_role, is_active) VALUES (:m, :u, 'D001', 'OFFICER', true) RETURNING id"), {"m": uuid.uuid4(), "u": off_id}).scalar_one()
            tx.execute(
                text("WITH ts AS (SELECT now() AS t) INSERT INTO app.grievances(id, tracking_number, citizen_id, title, description, original_language, category_id, department_id, taluka_name, status, priority, sla_days, sla_due_at, is_sensitive, identity_hiding, auto_resolution_allowed, submitted_at) SELECT :g, 'NYAY-2026-POP5CTEST001', :c, 'Pop 5C Title', 'Populated 5C Description', 'en', 'C001', 'D001', 'Nanded', 'IN_PROGRESS', 'HIGH', 5, ts.t + interval '120 hours', false, false, true, ts.t FROM ts"),
                {"g": gid, "c": cit_id},
            )
            tx.execute(text("INSERT INTO app.grievance_assignments(id, grievance_id, department_id, officer_membership_id, assigned_by_membership_id) VALUES (:a, :g, 'D001', :o, :s)"), {"a": aid, "g": gid, "o": om, "s": sm})
            tx.execute(text("INSERT INTO app.grievance_resolutions(id, grievance_id, assignment_id, resolved_by_membership_id, department_id, resolution_cycle, public_resolution_summary) VALUES (:r, :g, :a, :o, 'D001', 1, 'Populated 5C resolution summary check.')"), {"r": rid, "g": gid, "a": aid, "o": om})
            tx.execute(text("UPDATE app.grievance_assignments SET is_active = false, ended_at = now(), ended_by_membership_id = :o, end_reason = 'Resolved' WHERE id = :a"), {"a": aid, "o": om})
            tx.execute(text("UPDATE app.grievances SET status = 'RESOLVED', version = 4 WHERE id = :g"), {"g": gid})
            tx.execute(text("INSERT INTO app.grievance_feedback(id, grievance_id, resolution_id, resolution_cycle, citizen_id, decision, satisfaction_rating, previous_status, resulting_status, resulting_version) VALUES (:f, :g, :r, 1, :c, 'CONFIRM', 5, 'RESOLVED', 'CLOSED', 5)"), {"f": fb_id, "g": gid, "r": rid, "c": cit_id})
            tx.execute(text("UPDATE app.grievances SET status = 'CLOSED', version = 5 WHERE id = :g"), {"g": gid})

        apply_migration_008(isolated.engine)
        with isolated.engine.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM app.grievance_feedback WHERE id = :f"), {"f": fb_id}).scalar_one() == 1
        with pytest.raises(DBAPIError, match="Rollback blocked") as exc_pop_rb:
            with isolated.engine.connect().execution_options(isolation_level="AUTOCOMMIT", no_parameters=True) as conn:
                conn.exec_driver_sql("SET app.allow_feedback_rollback = 'true';\n" + rollback_sql)
        assert _sqlstate(exc_pop_rb.value) == "P0001"
    finally:
        cleanup_isolated_grievance_database(bootstrap, isolated)
        after_parent = capture_feedback_db_fingerprint(bootstrap.engine)
        bootstrap.engine.dispose()
        assert before_parent == after_parent


def test_feedback_trigger_and_constraint_guards_block_bypass_mutations():
    _require_integration()
    bootstrap = validate_disposable_grievance_bootstrap()
    before_parent = capture_feedback_db_fingerprint(bootstrap.engine)
    isolated = provision_isolated_feedback_database(bootstrap, apply_migration_008_flag=True)
    try:
        cit1, cit2, sup, off = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        g1, g2, a1, a2, r1, r2 = [uuid.uuid4() for _ in range(6)]
        fb1, ro1, req1 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        with isolated.engine.begin() as tx:
            for uid in (cit1, cit2, sup, off):
                tx.execute(text("INSERT INTO auth.users(id) VALUES (:id)"), {"id": uid})
            for uid, name, role, tal in (
                (cit1, "FI5C C1", "CITIZEN", "Nanded"),
                (cit2, "FI5C C2", "CITIZEN", "Nanded"),
                (sup, "FI5C Sup", "STAFF", None),
                (off, "FI5C Off", "STAFF", None),
            ):
                tx.execute(text("UPDATE app.profiles SET display_name = :n, platform_role = :r, taluka_name = :t, is_active = true WHERE id = :id"), {"id": uid, "n": name, "r": role, "t": tal})
            sm = tx.execute(text("INSERT INTO app.department_memberships(id, user_id, department_id, department_role, is_active) VALUES (:m, :u, 'D001', 'SUPERVISOR', true) RETURNING id"), {"m": uuid.uuid4(), "u": sup}).scalar_one()
            om = tx.execute(text("INSERT INTO app.department_memberships(id, user_id, department_id, department_role, is_active) VALUES (:m, :u, 'D001', 'OFFICER', true) RETURNING id"), {"m": uuid.uuid4(), "u": off}).scalar_one()
            for g, trk, cid in ((g1, "NYAY-2026-FI5CTEST0001", cit1), (g2, "NYAY-2026-FI5CTEST0002", cit2)):
                tx.execute(text("WITH ts AS (SELECT now() AS t) INSERT INTO app.grievances(id, tracking_number, citizen_id, title, description, original_language, category_id, department_id, taluka_name, status, priority, sla_days, sla_due_at, is_sensitive, identity_hiding, auto_resolution_allowed, submitted_at) SELECT :g, :trk, :c, 'FI5C Title', 'FI5C Description body.', 'en', 'C001', 'D001', 'Nanded', 'IN_PROGRESS', 'HIGH', 5, ts.t + interval '120 hours', false, false, true, ts.t FROM ts"), {"g": g, "trk": trk, "c": cid})
            tx.execute(text("INSERT INTO app.grievance_assignments(id, grievance_id, department_id, officer_membership_id, assigned_by_membership_id) VALUES (:a1, :g1, 'D001', :o, :s), (:a2, :g2, 'D001', :o, :s)"), {"a1": a1, "g1": g1, "a2": a2, "g2": g2, "o": om, "s": sm})
            tx.execute(text("INSERT INTO app.grievance_resolutions(id, grievance_id, assignment_id, resolved_by_membership_id, department_id, resolution_cycle, public_resolution_summary) VALUES (:r1, :g1, :a1, :o, 'D001', 1, 'FI5C grievance 1 resolution summary text.'), (:r2, :g2, :a2, :o, 'D001', 1, 'FI5C grievance 2 resolution summary text.')"), {"r1": r1, "g1": g1, "a1": a1, "r2": r2, "g2": g2, "a2": a2, "o": om})
            tx.execute(text("UPDATE app.grievance_assignments SET is_active = false, ended_at = now(), ended_by_membership_id = :o, end_reason = 'Resolved' WHERE id IN (:a1, :a2)"), {"a1": a1, "a2": a2, "o": om})
            tx.execute(text("UPDATE app.grievances SET status = 'RESOLVED', version = 4 WHERE id IN (:g1, :g2)"), {"g1": g1, "g2": g2})

        # Cross-grievance resolution reference rejected by trigger (P0001)
        with pytest.raises(DBAPIError) as exc_cg:
            with isolated.engine.begin() as tx:
                tx.execute(text("INSERT INTO app.grievance_feedback(grievance_id, resolution_id, resolution_cycle, citizen_id, decision, previous_status, resulting_status, resulting_version) VALUES (:g1, :r2, 1, :c1, 'CONFIRM', 'RESOLVED', 'CLOSED', 5)"), {"g1": g1, "r2": r2, "c1": cit1})
        assert _sqlstate(exc_cg.value) == "P0001"

        # Invalid citizen ownership rejected by trigger (P0001)
        with pytest.raises(DBAPIError) as exc_co:
            with isolated.engine.begin() as tx:
                tx.execute(text("INSERT INTO app.grievance_feedback(grievance_id, resolution_id, resolution_cycle, citizen_id, decision, previous_status, resulting_status, resulting_version) VALUES (:g1, :r1, 1, :c2, 'CONFIRM', 'RESOLVED', 'CLOSED', 5)"), {"g1": g1, "r1": r1, "c2": cit2})
        assert _sqlstate(exc_co.value) == "P0001"

        # Valid dispute + reopening + request succeed, then duplicates & mutations blocked
        with isolated.engine.begin() as tx:
            tx.execute(text("INSERT INTO app.grievance_feedback(id, grievance_id, resolution_id, resolution_cycle, citizen_id, decision, dispute_reason, previous_status, resulting_status, resulting_version) VALUES (:fb, :g1, :r1, 1, :c1, 'DISPUTE', 'Valid dispute reason for fault test.', 'RESOLVED', 'REOPENED', 5)"), {"fb": fb1, "g1": g1, "r1": r1, "c1": cit1})
            tx.execute(text("INSERT INTO app.grievance_reopenings(id, grievance_id, resolution_id, resolution_cycle, citizen_id, related_feedback_id, reopening_source, previous_status, resulting_status, resulting_version) VALUES (:ro, :g1, :r1, 1, :c1, :fb, 'RESOLUTION_DISPUTE', 'RESOLVED', 'REOPENED', 5)"), {"ro": ro1, "g1": g1, "r1": r1, "c1": cit1, "fb": fb1})
            tx.execute(text("INSERT INTO app.grievance_feedback_requests(id, actor_user_id, grievance_id, resolution_id, action_type, idempotency_key, request_fingerprint, previous_status, resulting_status, resulting_version, result_reference) VALUES (:rq, :c1, :g1, :r1, 'DISPUTE_RESOLUTION', :ik, :fp, 'RESOLVED', 'REOPENED', 5, :fb)"), {"rq": req1, "c1": cit1, "g1": g1, "r1": r1, "ik": uuid.uuid4(), "fp": "b" * 64, "fb": fb1})

        # Duplicate decision blocked by unique constraint (23505)
        with isolated.engine.begin() as tx:
            tx.execute(text("UPDATE app.grievance_category_master SET sensitive = sensitive WHERE category_id = 'C001'"))
        with pytest.raises(IntegrityError) as exc_dup:
            with isolated.engine.begin() as tx:
                tx.execute(text("INSERT INTO app.grievance_feedback(grievance_id, resolution_id, resolution_cycle, citizen_id, decision, previous_status, resulting_status, resulting_version) VALUES (:g1, :r1, 1, :c1, 'CONFIRM', 'RESOLVED', 'CLOSED', 5)"), {"g1": g1, "r1": r1, "c1": cit1})
        assert _sqlstate(exc_dup.value) == "23505"
        assert _constraint_name(exc_dup.value) == "grievance_feedback_resolution_id_key"

        baseline_rows = _capture_feedback_rows_digest(isolated.engine)

        # 1. Independent UPDATE and DELETE immutability trigger guards (P0001) across all 3 tables
        for tbl_name, sql_stmt, params in (
            ("app.grievance_feedback", "UPDATE app.grievance_feedback SET decision = 'CONFIRM' WHERE id = :id", {"id": fb1}),
            ("app.grievance_feedback", "DELETE FROM app.grievance_feedback WHERE id = :id", {"id": fb1}),
            ("app.grievance_reopenings", "UPDATE app.grievance_reopenings SET reopen_reason = 'Tampered reason text' WHERE id = :id", {"id": ro1}),
            ("app.grievance_reopenings", "DELETE FROM app.grievance_reopenings WHERE id = :id", {"id": ro1}),
            ("app.grievance_feedback_requests", "UPDATE app.grievance_feedback_requests SET resulting_version = 99 WHERE id = :id", {"id": req1}),
            ("app.grievance_feedback_requests", "DELETE FROM app.grievance_feedback_requests WHERE id = :id", {"id": req1}),
        ):
            exc_mut = _execute_failing_mutation(isolated.engine, sql_stmt, params)
            assert _sqlstate(exc_mut) == "P0001"
            msg = _pg_error_message(exc_mut)
            assert tbl_name in msg and "immutable" in msg

        # 2. Standalone TRUNCATE on referenced parent table is blocked by PostgreSQL FK restriction (0A000)
        exc_fk_trunc = _execute_failing_mutation(
            isolated.engine,
            "TRUNCATE TABLE app.grievance_feedback",
            {},
        )
        assert _sqlstate(exc_fk_trunc) == "0A000"
        fk_trunc_msg = _pg_error_message(exc_fk_trunc).lower()
        assert "cannot truncate a table referenced in a foreign key constraint" in fk_trunc_msg

        # 3. Parent + child TRUNCATE exercises app.grievance_feedback's BEFORE TRUNCATE immutability trigger (P0001)
        exc_parent_trig = _execute_failing_mutation(
            isolated.engine,
            "TRUNCATE TABLE app.grievance_feedback, app.grievance_reopenings",
            {},
        )
        assert _sqlstate(exc_parent_trig) == "P0001"
        parent_trig_msg = _pg_error_message(exc_parent_trig)
        assert "immutable" in parent_trig_msg and "grievance_feedback" in parent_trig_msg

        # 4. Independent TRUNCATE immutability triggers on referencing/leaf tables (P0001)
        for tbl_name, sql_stmt in (
            ("app.grievance_reopenings", "TRUNCATE TABLE app.grievance_reopenings"),
            ("app.grievance_feedback_requests", "TRUNCATE TABLE app.grievance_feedback_requests"),
        ):
            exc_leaf_trunc = _execute_failing_mutation(isolated.engine, sql_stmt, {})
            assert _sqlstate(exc_leaf_trunc) == "P0001"
            msg = _pg_error_message(exc_leaf_trunc)
            assert tbl_name in msg and "immutable" in msg

        assert _capture_feedback_rows_digest(isolated.engine) == baseline_rows
    finally:
        cleanup_isolated_grievance_database(bootstrap, isolated)
        after_parent = capture_feedback_db_fingerprint(bootstrap.engine)
        bootstrap.engine.dispose()
        assert before_parent == after_parent


def test_feedback_request_outcome_integrity_guards():
    _require_integration()
    bootstrap = validate_disposable_grievance_bootstrap()
    before_parent = capture_feedback_db_fingerprint(bootstrap.engine)
    isolated = provision_isolated_feedback_database(bootstrap, apply_migration_008_flag=True)
    try:
        cit1, cit2, sup, off = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        g1, g1_alt, g2 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        a1, a1_b, a1_alt, a2 = [uuid.uuid4() for _ in range(4)]
        r1_c1, r1_c2, r1_alt, r2_c1 = [uuid.uuid4() for _ in range(4)]
        fb_conf1, ro_conf1, fb_disp2, ro_disp2, fb_g1_alt, fb_g2 = [uuid.uuid4() for _ in range(6)]

        trk_g1 = make_synthetic_tracking_number("RQINT5C", 1)
        trk_g1_alt = make_synthetic_tracking_number("RQINT5C", 3)
        trk_g2 = make_synthetic_tracking_number("RQINT5C", 2)

        with isolated.engine.begin() as tx:
            for uid in (cit1, cit2, sup, off):
                tx.execute(text("INSERT INTO auth.users(id) VALUES (:id)"), {"id": uid})
            for uid, name, role, tal in (
                (cit1, "ReqInt C1", "CITIZEN", "Nanded"),
                (cit2, "ReqInt C2", "CITIZEN", "Nanded"),
                (sup, "ReqInt Sup", "STAFF", None),
                (off, "ReqInt Off", "STAFF", None),
            ):
                tx.execute(
                    text("UPDATE app.profiles SET display_name = :n, platform_role = :r, taluka_name = :t, is_active = true WHERE id = :id"),
                    {"id": uid, "n": name, "r": role, "t": tal},
                )
            sm = tx.execute(text("INSERT INTO app.department_memberships(id, user_id, department_id, department_role, is_active) VALUES (:m, :u, 'D001', 'SUPERVISOR', true) RETURNING id"), {"m": uuid.uuid4(), "u": sup}).scalar_one()
            om = tx.execute(text("INSERT INTO app.department_memberships(id, user_id, department_id, department_role, is_active) VALUES (:m, :u, 'D001', 'OFFICER', true) RETURNING id"), {"m": uuid.uuid4(), "u": off}).scalar_one()

            # Step 1: Valid synthetic grievances (12-char tracking suffixes)
            for g, trk, cid in ((g1, trk_g1, cit1), (g1_alt, trk_g1_alt, cit1), (g2, trk_g2, cit2)):
                tx.execute(text("WITH ts AS (SELECT now() AS t) INSERT INTO app.grievances(id, tracking_number, citizen_id, title, description, original_language, category_id, department_id, taluka_name, status, priority, sla_days, sla_due_at, is_sensitive, identity_hiding, auto_resolution_allowed, submitted_at) SELECT :g, :trk, :c, 'ReqInt Title', 'Request integrity body.', 'en', 'C001', 'D001', 'Nanded', 'IN_PROGRESS', 'HIGH', 5, ts.t + interval '120 hours', false, false, true, ts.t FROM ts"), {"g": g, "trk": trk, "c": cid})

            # Step 2-3: Cycle 1 assignment + resolution -> RESOLVED v4
            tx.execute(text("INSERT INTO app.grievance_assignments(id, grievance_id, department_id, officer_membership_id, assigned_by_membership_id) VALUES (:a1, :g1, 'D001', :o, :s), (:aa, :ga, 'D001', :o, :s), (:a2, :g2, 'D001', :o, :s)"), {"a1": a1, "g1": g1, "aa": a1_alt, "ga": g1_alt, "a2": a2, "g2": g2, "o": om, "s": sm})
            tx.execute(text("INSERT INTO app.grievance_resolutions(id, grievance_id, assignment_id, resolved_by_membership_id, department_id, resolution_cycle, public_resolution_summary) VALUES (:r1, :g1, :a1, :o, 'D001', 1, 'Cycle 1 summary for req checks.'), (:ra, :ga, :aa, :o, 'D001', 1, 'Alt cycle 1 summary for req checks.'), (:r2, :g2, :a2, :o, 'D001', 1, 'G2 cycle 1 summary for req checks.')"), {"r1": r1_c1, "g1": g1, "a1": a1, "ra": r1_alt, "ga": g1_alt, "aa": a1_alt, "r2": r2_c1, "g2": g2, "a2": a2, "o": om})
            tx.execute(text("UPDATE app.grievance_assignments SET is_active = false, ended_at = now(), ended_by_membership_id = :o, end_reason = 'Resolved' WHERE id IN (:a1, :aa, :a2)"), {"a1": a1, "aa": a1_alt, "a2": a2, "o": om})
            tx.execute(text("UPDATE app.grievances SET status = 'RESOLVED', version = 4 WHERE id IN (:g1, :ga, :g2)"), {"g1": g1, "ga": g1_alt, "g2": g2})

            # Step 4-5: Confirm Cycle 1 -> CLOSED v5
            tx.execute(text("INSERT INTO app.grievance_feedback(id, grievance_id, resolution_id, resolution_cycle, citizen_id, decision, previous_status, resulting_status, resulting_version) VALUES (:fb, :g1, :r1, 1, :c1, 'CONFIRM', 'RESOLVED', 'CLOSED', 5)"), {"fb": fb_conf1, "g1": g1, "r1": r1_c1, "c1": cit1})
            tx.execute(text("INSERT INTO app.grievance_feedback(id, grievance_id, resolution_id, resolution_cycle, citizen_id, decision, previous_status, resulting_status, resulting_version) VALUES (:fb, :ga, :ra, 1, :c1, 'CONFIRM', 'RESOLVED', 'CLOSED', 5)"), {"fb": fb_g1_alt, "ga": g1_alt, "ra": r1_alt, "c1": cit1})
            tx.execute(text("INSERT INTO app.grievance_feedback(id, grievance_id, resolution_id, resolution_cycle, citizen_id, decision, previous_status, resulting_status, resulting_version) VALUES (:fb, :g2, :r2, 1, :c2, 'CONFIRM', 'RESOLVED', 'CLOSED', 5)"), {"fb": fb_g2, "g2": g2, "r2": r2_c1, "c2": cit2})
            tx.execute(text("UPDATE app.grievances SET status = 'CLOSED', version = 5 WHERE id IN (:g1, :ga, :g2)"), {"g1": g1, "ga": g1_alt, "g2": g2})

            # Step 6-7: Closed Reopen Cycle 1 -> REOPENED v6
            tx.execute(text("INSERT INTO app.grievance_reopenings(id, grievance_id, resolution_id, resolution_cycle, citizen_id, related_feedback_id, reopening_source, reopen_reason, previous_status, resulting_status, resulting_version) VALUES (:ro, :g1, :r1, 1, :c1, :fb, 'CLOSED_GRIEVANCE_REOPEN', 'Recurring drainage leak in ward.', 'CLOSED', 'REOPENED', 6)"), {"ro": ro_conf1, "g1": g1, "r1": r1_c1, "c1": cit1, "fb": fb_conf1})
            tx.execute(text("UPDATE app.grievances SET status = 'REOPENED', version = 6 WHERE id = :g1"), {"g1": g1})

            # Step 8-10: Cycle 2 assignment (ASSIGNED v7 -> IN_PROGRESS v8) & resolution -> RESOLVED v9
            tx.execute(text("INSERT INTO app.grievance_assignments(id, grievance_id, department_id, officer_membership_id, assigned_by_membership_id) VALUES (:ab, :g1, 'D001', :o, :s)"), {"ab": a1_b, "g1": g1, "o": om, "s": sm})
            tx.execute(text("UPDATE app.grievances SET status = 'ASSIGNED', version = 7 WHERE id = :g1"), {"g1": g1})
            tx.execute(text("UPDATE app.grievances SET status = 'IN_PROGRESS', version = 8 WHERE id = :g1"), {"g1": g1})
            tx.execute(text("INSERT INTO app.grievance_resolutions(id, grievance_id, assignment_id, resolved_by_membership_id, department_id, resolution_cycle, public_resolution_summary) VALUES (:rc2, :g1, :ab, :o, 'D001', 2, 'Cycle 2 summary for req checks.')"), {"rc2": r1_c2, "g1": g1, "ab": a1_b, "o": om})
            tx.execute(text("UPDATE app.grievance_assignments SET is_active = false, ended_at = now(), ended_by_membership_id = :o, end_reason = 'Resolved' WHERE id = :ab"), {"ab": a1_b, "o": om})
            tx.execute(text("UPDATE app.grievances SET status = 'RESOLVED', version = 9 WHERE id = :g1"), {"g1": g1})

            # Step 11: Insert DISPUTE feedback (keeping g1 in RESOLVED v9 until Step 13 reopening succeeds!)
            tx.execute(text("INSERT INTO app.grievance_feedback(id, grievance_id, resolution_id, resolution_cycle, citizen_id, decision, dispute_reason, previous_status, resulting_status, resulting_version) VALUES (:fb, :g1, :rc2, 2, :c1, 'DISPUTE', 'Disputing cycle 2 unresolved pipe.', 'RESOLVED', 'REOPENED', 10)"), {"fb": fb_disp2, "g1": g1, "rc2": r1_c2, "c1": cit1})

        # Step 12: Dispute request WITHOUT linked reopening MUST fail with P0001 + missing reopening message
        exc_no_ro = _execute_failing_mutation(
            isolated.engine,
            "INSERT INTO app.grievance_feedback_requests(actor_user_id, grievance_id, resolution_id, action_type, idempotency_key, request_fingerprint, previous_status, resulting_status, resulting_version, result_reference) "
            "VALUES (:c, :g, :r, 'DISPUTE_RESOLUTION', :k, :fp, 'RESOLVED', 'REOPENED', 10, :ref)",
            {"c": cit1, "g": g1, "r": r1_c2, "k": uuid.uuid4(), "fp": "c" * 64, "ref": fb_disp2},
        )
        assert _sqlstate(exc_no_ro) == "P0001"
        assert "dispute_resolution request requires valid linked resolution_dispute reopening" in _pg_error_message(exc_no_ro).lower()

        # Step 13-15: Insert RESOLUTION_DISPUTE reopening while g1 is RESOLVED, transition g1 -> REOPENED v10, then insert ALL 3 valid historical requests!
        with isolated.engine.begin() as tx:
            tx.execute(text("INSERT INTO app.grievance_reopenings(id, grievance_id, resolution_id, resolution_cycle, citizen_id, related_feedback_id, reopening_source, previous_status, resulting_status, resulting_version) VALUES (:ro, :g1, :rc2, 2, :c1, :fb, 'RESOLUTION_DISPUTE', 'RESOLVED', 'REOPENED', 10)"), {"ro": ro_disp2, "g1": g1, "rc2": r1_c2, "c1": cit1, "fb": fb_disp2})
            tx.execute(text("UPDATE app.grievances SET status = 'REOPENED', version = 10 WHERE id = :g1"), {"g1": g1})
            tx.execute(text("INSERT INTO app.grievance_feedback_requests(actor_user_id, grievance_id, resolution_id, action_type, idempotency_key, request_fingerprint, previous_status, resulting_status, resulting_version, result_reference) VALUES (:c, :g, :r1, 'CONFIRM_RESOLUTION', :k1, :fp1, 'RESOLVED', 'CLOSED', 5, :fb1), (:c, :g, :r1, 'REOPEN_CLOSED_GRIEVANCE', :k2, :fp2, 'CLOSED', 'REOPENED', 6, :ro1), (:c, :g, :r2, 'DISPUTE_RESOLUTION', :k3, :fp3, 'RESOLVED', 'REOPENED', 10, :fb2)"), {"c": cit1, "g": g1, "r1": r1_c1, "k1": uuid.uuid4(), "fp1": "1" * 64, "fb1": fb_conf1, "k2": uuid.uuid4(), "fp2": "2" * 64, "ro1": ro_conf1, "r2": r1_c2, "k3": uuid.uuid4(), "fp3": "3" * 64, "fb2": fb_disp2})

        # Step 16: Full negative outcome matrix asserting SQLSTATE P0001 AND exact expected trigger diagnostic
        bad_request_cases = (
            # 1. Missing feedback result_reference
            ({"c": cit1, "g": g1, "r": r1_c1, "act": "CONFIRM_RESOLUTION", "ps": "RESOLVED", "rs": "CLOSED", "v": 5, "ref": uuid.uuid4()}, "confirm_resolution request result_reference failed feedback integrity check"),
            # 2. Missing reopening result_reference
            ({"c": cit1, "g": g1, "r": r1_c1, "act": "REOPEN_CLOSED_GRIEVANCE", "ps": "CLOSED", "rs": "REOPENED", "v": 6, "ref": uuid.uuid4()}, "reopen_closed_grievance request result_reference failed reopening integrity check"),
            # 3. Same-citizen feedback belonging to another grievance
            ({"c": cit1, "g": g1, "r": r1_c1, "act": "CONFIRM_RESOLUTION", "ps": "RESOLVED", "rs": "CLOSED", "v": 5, "ref": fb_g1_alt}, "confirm_resolution request result_reference failed feedback integrity check"),
            # 4. Feedback belonging to another citizen
            ({"c": cit1, "g": g1, "r": r1_c1, "act": "CONFIRM_RESOLUTION", "ps": "RESOLVED", "rs": "CLOSED", "v": 5, "ref": fb_g2}, "confirm_resolution request result_reference failed feedback integrity check"),
            # 5. Resolution cycle mismatch (cycle 2 dispute feedback paired with cycle 1 resolution_id)
            ({"c": cit1, "g": g1, "r": r1_c1, "act": "DISPUTE_RESOLUTION", "ps": "RESOLVED", "rs": "REOPENED", "v": 10, "ref": fb_disp2}, "dispute_resolution request result_reference failed feedback integrity check"),
            # 6. CONFIRM_RESOLUTION referencing DISPUTE feedback
            ({"c": cit1, "g": g1, "r": r1_c2, "act": "CONFIRM_RESOLUTION", "ps": "RESOLVED", "rs": "CLOSED", "v": 10, "ref": fb_disp2}, "confirm_resolution request result_reference failed feedback integrity check"),
            # 7. DISPUTE_RESOLUTION referencing CONFIRM feedback
            ({"c": cit1, "g": g1, "r": r1_c1, "act": "DISPUTE_RESOLUTION", "ps": "RESOLVED", "rs": "REOPENED", "v": 5, "ref": fb_conf1}, "dispute_resolution request result_reference failed feedback integrity check"),
            # 8 & 12. REOPEN_CLOSED_GRIEVANCE referencing RESOLUTION_DISPUTE reopening / wrong reopening source
            ({"c": cit1, "g": g1, "r": r1_c2, "act": "REOPEN_CLOSED_GRIEVANCE", "ps": "CLOSED", "rs": "REOPENED", "v": 10, "ref": ro_disp2}, "reopen_closed_grievance request result_reference failed reopening integrity check"),
            # 9. Incorrect resulting_version
            ({"c": cit1, "g": g1, "r": r1_c1, "act": "CONFIRM_RESOLUTION", "ps": "RESOLVED", "rs": "CLOSED", "v": 99, "ref": fb_conf1}, "confirm_resolution request result_reference failed feedback integrity check"),
            # 10. Incorrect status transition
            ({"c": cit1, "g": g1, "r": r1_c1, "act": "CONFIRM_RESOLUTION", "ps": "CLOSED", "rs": "CLOSED", "v": 5, "ref": fb_conf1}, "confirm_resolution request transition does not match contract"),
        )
        for case, expected_diag in bad_request_cases:
            exc_bad = _execute_failing_mutation(
                isolated.engine,
                "INSERT INTO app.grievance_feedback_requests(actor_user_id, grievance_id, resolution_id, action_type, idempotency_key, request_fingerprint, previous_status, resulting_status, resulting_version, result_reference) "
                "VALUES (:c, :g, :r, :act, :k, :fp, :ps, :rs, :v, :ref)",
                case | {"k": uuid.uuid4(), "fp": "f" * 64},
            )
            assert _sqlstate(exc_bad) == "P0001"
            assert expected_diag in _pg_error_message(exc_bad).lower()

        # 13. Invalid related feedback version (>= reopening resulting_version) tested cleanly inside rolled-back TX
        with isolated.engine.connect() as conn:
            trans = conn.begin()
            try:
                conn.execute(text("SET LOCAL app.allow_feedback_maintenance = 'true'"))
                conn.execute(text("UPDATE app.grievance_feedback SET resulting_version = 6 WHERE id = :fb"), {"fb": fb_conf1})
                conn.execute(text("SET LOCAL app.allow_feedback_maintenance = 'false'"))
                with pytest.raises(DBAPIError) as exc_rel:
                    conn.execute(
                        text(
                            "INSERT INTO app.grievance_feedback_requests(actor_user_id, grievance_id, resolution_id, action_type, idempotency_key, request_fingerprint, previous_status, resulting_status, resulting_version, result_reference) "
                            "VALUES (:c, :g, :r, 'REOPEN_CLOSED_GRIEVANCE', :k, :fp, 'CLOSED', 'REOPENED', 6, :ref)"
                        ),
                        {"c": cit1, "g": g1, "r": r1_c1, "k": uuid.uuid4(), "fp": "9" * 64, "ref": ro_conf1},
                    )
                assert _sqlstate(exc_rel.value) == "P0001"
                assert "reopen_closed_grievance request requires valid earlier confirm feedback" in _pg_error_message(exc_rel.value).lower()
            finally:
                trans.rollback()
    finally:
        cleanup_isolated_grievance_database(bootstrap, isolated)
        after_parent = capture_feedback_db_fingerprint(bootstrap.engine)
        bootstrap.engine.dispose()
        assert before_parent == after_parent


def test_phase5c_full_row_fingerprint_detects_content_mutation():
    _require_integration()
    bootstrap = validate_disposable_grievance_bootstrap()
    before_parent_db = capture_feedback_db_fingerprint(bootstrap.engine)
    before_parent_ci = capture_feedback_ci_fingerprint(bootstrap.engine)
    isolated = provision_isolated_feedback_database(bootstrap, apply_migration_008_flag=True)
    try:
        cit, sup, off = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        gid, aid, rid = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        fb_id, ro_id, req_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        with isolated.engine.begin() as tx:
            for uid in (cit, sup, off):
                tx.execute(text("INSERT INTO auth.users(id) VALUES (:id)"), {"id": uid})
            for uid, name, role, tal in (
                (cit, "FP Cit", "CITIZEN", "Nanded"),
                (sup, "FP Sup", "STAFF", None),
                (off, "FP Off", "STAFF", None),
            ):
                tx.execute(text("UPDATE app.profiles SET display_name = :n, platform_role = :r, taluka_name = :t, is_active = true WHERE id = :id"), {"id": uid, "n": name, "r": role, "t": tal})
            sm = tx.execute(text("INSERT INTO app.department_memberships(id, user_id, department_id, department_role, is_active) VALUES (:m, :u, 'D001', 'SUPERVISOR', true) RETURNING id"), {"m": uuid.uuid4(), "u": sup}).scalar_one()
            om = tx.execute(text("INSERT INTO app.department_memberships(id, user_id, department_id, department_role, is_active) VALUES (:m, :u, 'D001', 'OFFICER', true) RETURNING id"), {"m": uuid.uuid4(), "u": off}).scalar_one()
            tx.execute(text("WITH ts AS (SELECT now() AS t) INSERT INTO app.grievances(id, tracking_number, citizen_id, title, description, original_language, category_id, department_id, taluka_name, status, priority, sla_days, sla_due_at, is_sensitive, identity_hiding, auto_resolution_allowed, submitted_at) SELECT :g, :trk, :c, 'Fingerprint Title', 'Fingerprint full-row body text.', 'en', 'C001', 'D001', 'Nanded', 'IN_PROGRESS', 'HIGH', 5, ts.t + interval '120 hours', false, false, true, ts.t FROM ts"), {"g": gid, "trk": make_synthetic_tracking_number("FP5CTST", 1), "c": cit})
            tx.execute(text("INSERT INTO app.grievance_assignments(id, grievance_id, department_id, officer_membership_id, assigned_by_membership_id) VALUES (:a, :g, 'D001', :o, :s)"), {"a": aid, "g": gid, "o": om, "s": sm})
            tx.execute(text("INSERT INTO app.grievance_resolutions(id, grievance_id, assignment_id, resolved_by_membership_id, department_id, resolution_cycle, public_resolution_summary) VALUES (:r, :g, :a, :o, 'D001', 1, 'Fingerprint resolution summary.')"), {"r": rid, "g": gid, "a": aid, "o": om})
            tx.execute(text("UPDATE app.grievance_assignments SET is_active = false, ended_at = now(), ended_by_membership_id = :o, end_reason = 'Resolved' WHERE id = :a"), {"a": aid, "o": om})
            tx.execute(text("UPDATE app.grievances SET status = 'RESOLVED', version = 4 WHERE id = :g"), {"g": gid})
            tx.execute(text("INSERT INTO app.grievance_feedback(id, grievance_id, resolution_id, resolution_cycle, citizen_id, decision, satisfaction_rating, confirmation_comment, previous_status, resulting_status, resulting_version) VALUES (:f, :g, :r, 1, :c, 'CONFIRM', 5, 'Clean repair.', 'RESOLVED', 'CLOSED', 5)"), {"f": fb_id, "g": gid, "r": rid, "c": cit})
            tx.execute(text("UPDATE app.grievances SET status = 'CLOSED', version = 5 WHERE id = :g"), {"g": gid})
            tx.execute(text("INSERT INTO app.grievance_reopenings(id, grievance_id, resolution_id, resolution_cycle, citizen_id, related_feedback_id, reopening_source, reopen_reason, previous_status, resulting_status, resulting_version) VALUES (:ro, :g, :r, 1, :c, :f, 'CLOSED_GRIEVANCE_REOPEN', 'Issue recurred after rain.', 'CLOSED', 'REOPENED', 6)"), {"ro": ro_id, "g": gid, "r": rid, "c": cit, "f": fb_id})
            tx.execute(text("INSERT INTO app.grievance_feedback_requests(id, actor_user_id, grievance_id, resolution_id, action_type, idempotency_key, request_fingerprint, previous_status, resulting_status, resulting_version, result_reference) VALUES (:rq, :c, :g, :r, 'REOPEN_CLOSED_GRIEVANCE', :k, :fp, 'CLOSED', 'REOPENED', 6, :ro)"), {"rq": req_id, "c": cit, "g": gid, "r": rid, "k": uuid.uuid4(), "fp": "e" * 64, "ro": ro_id})

        fp_1 = capture_feedback_db_fingerprint(isolated.engine)
        fp_2 = capture_feedback_db_fingerprint(isolated.engine)
        assert fp_1 == fp_2
        ci_1 = capture_feedback_ci_fingerprint(isolated.engine)
        ci_2 = capture_feedback_ci_fingerprint(isolated.engine)
        assert compare_active_child_ci_fingerprints(ci_1, ci_2, isolated, scope="full") == []

        # Content-only mutation keeping identical row counts, id, grievance_id, and resolution_id
        with isolated.engine.begin() as tx:
            tx.execute(text("SET LOCAL app.allow_feedback_maintenance = 'true'"))
            tx.execute(text("UPDATE app.grievance_feedback SET satisfaction_rating = 1, confirmation_comment = 'SECRET_TAMPERED_VALUE' WHERE id = :f"), {"f": fb_id})
        fp_mut = capture_feedback_db_fingerprint(isolated.engine)
        ci_mut = capture_feedback_ci_fingerprint(isolated.engine)
        assert fp_mut["counts"] == fp_1["counts"]
        assert fp_mut["phase5c_digests"] != fp_1["phase5c_digests"]
        diffs = compare_active_child_ci_fingerprints(ci_1, ci_mut, isolated, scope="full")
        assert diffs == ["content digest mismatch for 'grievance_feedback'"]
        assert "SECRET_TAMPERED_VALUE" not in " ".join(diffs)

        # Restore original values and verify identical fingerprint returns
        with isolated.engine.begin() as tx:
            tx.execute(text("SET LOCAL app.allow_feedback_maintenance = 'true'"))
            tx.execute(text("UPDATE app.grievance_feedback SET satisfaction_rating = 5, confirmation_comment = 'Clean repair.' WHERE id = :f"), {"f": fb_id})
        assert capture_feedback_db_fingerprint(isolated.engine) == fp_1
        assert (
            compare_active_child_ci_fingerprints(
                ci_1,
                capture_feedback_ci_fingerprint(isolated.engine),
                isolated,
                scope="full",
            )
            == []
        )
    finally:
        cleanup_isolated_grievance_database(bootstrap, isolated)
        assert capture_feedback_db_fingerprint(bootstrap.engine) == before_parent_db
        assert compare_feedback_ci_fingerprints(before_parent_ci, capture_feedback_ci_fingerprint(bootstrap.engine), scope="full") == []
        bootstrap.engine.dispose()
