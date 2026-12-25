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
    execute_migration_008_in_transaction,
    provision_isolated_feedback_database,
    validate_disposable_grievance_bootstrap,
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

        # Append-only UPDATE / DELETE / TRUNCATE blocked across all 3 tables (P0001)
        for sql_stmt, params in (
            ("UPDATE app.grievance_feedback SET decision = 'CONFIRM' WHERE id = :id", {"id": fb1}),
            ("DELETE FROM app.grievance_feedback WHERE id = :id", {"id": fb1}),
            ("TRUNCATE TABLE app.grievance_feedback", {}),
            ("UPDATE app.grievance_reopenings SET reopen_reason = 'Tampered reason text' WHERE id = :id", {"id": ro1}),
            ("DELETE FROM app.grievance_reopenings WHERE id = :id", {"id": ro1}),
            ("TRUNCATE TABLE app.grievance_reopenings", {}),
            ("UPDATE app.grievance_feedback_requests SET resulting_version = 99 WHERE id = :id", {"id": req1}),
            ("DELETE FROM app.grievance_feedback_requests WHERE id = :id", {"id": req1}),
            ("TRUNCATE TABLE app.grievance_feedback_requests", {}),
        ):
            with pytest.raises(DBAPIError, match="immutable") as exc_mut:
                with isolated.engine.begin() as tx:
                    tx.execute(text(sql_stmt), params)
            assert _sqlstate(exc_mut.value) == "P0001"
    finally:
        cleanup_isolated_grievance_database(bootstrap, isolated)
        after_parent = capture_feedback_db_fingerprint(bootstrap.engine)
        bootstrap.engine.dispose()
        assert before_parent == after_parent
