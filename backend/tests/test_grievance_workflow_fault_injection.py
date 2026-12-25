from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from backend.tests.grievance_workflow_db_support import (
    MIGRATION_007_PATH,
    ROLLBACK_007_PATH,
    apply_migration_007,
    capture_workflow_db_fingerprint,
    cleanup_isolated_grievance_database,
    execute_migration_007_in_transaction,
    provision_isolated_workflow_database,
    validate_disposable_grievance_bootstrap,
)

pytestmark = pytest.mark.integration


def _require_integration():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip("Set RUN_DB_INTEGRATION_TESTS=true to run PostgreSQL fault-injection tests.")


def _sqlstate(exc: BaseException) -> str | None:
    orig = getattr(exc, "orig", exc)
    return getattr(orig, "sqlstate", None)


def _constraint_name(exc: BaseException) -> str | None:
    orig = getattr(exc, "orig", exc)
    diag = getattr(orig, "diag", None)
    return getattr(diag, "constraint_name", None) if diag is not None else None


def test_migration_007_reapplication_preservation_atomicity_and_guarded_rollback():
    _require_integration()
    bootstrap = validate_disposable_grievance_bootstrap()
    before_parent = capture_workflow_db_fingerprint(bootstrap.engine)
    isolated = provision_isolated_workflow_database(bootstrap, apply_migration_007_flag=True)
    try:
        rollback_sql = ROLLBACK_007_PATH.read_text(encoding="utf-8")

        # 1. Missing and explicit-false rollback authorization both fail with P0001
        with pytest.raises(DBAPIError) as exc_missing:
            with isolated.engine.connect().execution_options(
                isolation_level="AUTOCOMMIT",
                no_parameters=True,
            ) as conn:
                conn.exec_driver_sql(rollback_sql)
        assert _sqlstate(exc_missing.value) == "P0001"

        with pytest.raises(DBAPIError) as exc_false:
            with isolated.engine.connect().execution_options(
                isolation_level="AUTOCOMMIT",
                no_parameters=True,
            ) as conn:
                conn.exec_driver_sql(
                    "SET app.allow_workflow_rollback = 'false';\n" + rollback_sql
                )
        assert _sqlstate(exc_false.value) == "P0001"

        # 2. Preflight rejects security drift BEFORE any DDL touches tables
        with isolated.engine.begin() as tx:
            tx.execute(text("ALTER TABLE app.grievance_assignments DISABLE ROW LEVEL SECURITY"))
        with pytest.raises(DBAPIError, match="Security drift") as exc_sec:
            apply_migration_007(isolated.engine)
        assert _sqlstate(exc_sec.value) == "P0001"
        with isolated.engine.begin() as tx:
            tx.execute(text("ALTER TABLE app.grievance_assignments ENABLE ROW LEVEL SECURITY"))

        # 3. Clean DB allows confirmed guarded rollback and clean re-migration
        with isolated.engine.connect().execution_options(
            isolation_level="AUTOCOMMIT",
            no_parameters=True,
        ) as conn:
            conn.exec_driver_sql(
                "SET app.allow_workflow_rollback = 'true';\n" + rollback_sql
            )
            assert (
                conn.execute(text("SELECT to_regclass('app.grievance_assignments')")).scalar_one()
                is None
            )
        apply_migration_007(isolated.engine)

        # 4. Failed migration inside an explicit TX rolls back atomically with zero partial DDL
        with pytest.raises(DBAPIError, match="Schema drift") as exc_drift:
            with isolated.engine.begin() as tx:
                tx.execute(text("ALTER TABLE app.grievance_resolutions DROP CONSTRAINT grievance_resolutions_cycle_check"))
                tx.execute(text("ALTER TABLE app.grievance_resolutions ADD CONSTRAINT grievance_resolutions_cycle_check CHECK (resolution_cycle >= 0)"))
                execute_migration_007_in_transaction(tx)
        assert _sqlstate(exc_drift.value) == "P0001"
        with isolated.engine.connect() as conn:
            # Because transaction rolled back, original check expression remains valid!
            expr = conn.execute(
                text(
                    "SELECT pg_catalog.pg_get_expr(conbin, conrelid) FROM pg_catalog.pg_constraint "
                    "WHERE conrelid = 'app.grievance_resolutions'::regclass AND conname = 'grievance_resolutions_cycle_check'"
                )
            ).scalar_one()
            assert ">= 1" in expr

        # 5. Populate workflow data, reapply 007 -> preserves rows; populated rollback -> REFUSED
        cit_id, sup_id, off_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        gid, aid = uuid.uuid4(), uuid.uuid4()
        with isolated.engine.begin() as tx:
            for uid in (cit_id, sup_id, off_id):
                tx.execute(text("INSERT INTO auth.users(id) VALUES (:id)"), {"id": uid})
            for uid, name, role, taluka in (
                (cit_id, "Pop Cit", "CITIZEN", "Nanded"),
                (sup_id, "Pop Sup", "STAFF", None),
                (off_id, "Pop Off", "STAFF", None),
            ):
                tx.execute(
                    text("UPDATE app.profiles SET display_name = :n, platform_role = :r, taluka_name = :t, is_active = true WHERE id = :id"),
                    {"id": uid, "n": name, "r": role, "t": taluka},
                )
            sm = tx.execute(text("INSERT INTO app.department_memberships(id, user_id, department_id, department_role, is_active) VALUES (:m, :u, 'D001', 'SUPERVISOR', true) RETURNING id"), {"m": uuid.uuid4(), "u": sup_id}).scalar_one()
            om = tx.execute(text("INSERT INTO app.department_memberships(id, user_id, department_id, department_role, is_active) VALUES (:m, :u, 'D001', 'OFFICER', true) RETURNING id"), {"m": uuid.uuid4(), "u": off_id}).scalar_one()
            tx.execute(
                text("WITH ts AS (SELECT now() AS t) INSERT INTO app.grievances(id, tracking_number, citizen_id, title, description, original_language, category_id, department_id, taluka_name, status, priority, sla_days, sla_due_at, is_sensitive, identity_hiding, auto_resolution_allowed, submitted_at) SELECT :g, 'NYAY-2026-POP000000001', :c, 'Populated Title', 'Populated Description', 'en', 'C001', 'D001', 'Nanded', 'ASSIGNED', 'HIGH', 5, ts.t + interval '120 hours', false, false, true, ts.t FROM ts"),
                {"g": gid, "c": cit_id},
            )
            tx.execute(
                text("INSERT INTO app.grievance_assignments(id, grievance_id, department_id, officer_membership_id, assigned_by_membership_id) VALUES (:a, :g, 'D001', :o, :s)"),
                {"a": aid, "g": gid, "o": om, "s": sm},
            )

        apply_migration_007(isolated.engine)
        with isolated.engine.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM app.grievance_assignments WHERE id = :a"), {"a": aid}).scalar_one() == 1

        with pytest.raises(DBAPIError) as exc_pop_rb:
            with isolated.engine.connect().execution_options(isolation_level="AUTOCOMMIT", no_parameters=True) as conn:
                conn.exec_driver_sql("SET app.allow_workflow_rollback = 'true';\n" + rollback_sql)
        assert _sqlstate(exc_pop_rb.value) == "P0001"
    finally:
        cleanup_isolated_grievance_database(bootstrap, isolated)
        after_parent = capture_workflow_db_fingerprint(bootstrap.engine)
        bootstrap.engine.dispose()
        assert before_parent == after_parent


def test_database_trigger_and_constraint_guards_block_bypass_mutations():
    _require_integration()
    bootstrap = validate_disposable_grievance_bootstrap()
    before_parent = capture_workflow_db_fingerprint(bootstrap.engine)
    isolated = provision_isolated_workflow_database(bootstrap, apply_migration_007_flag=True)
    try:
        cit_id = uuid.uuid4()
        sup_id = uuid.uuid4()
        off_id = uuid.uuid4()
        other_dept_off_id = uuid.uuid4()
        sup_mem = uuid.uuid4()
        off_mem = uuid.uuid4()
        other_dept_mem = uuid.uuid4()
        gid = uuid.uuid4()
        sgid = uuid.uuid4()
        aid = uuid.uuid4()

        with isolated.engine.begin() as tx:
            sens_cat, sens_dept = tx.execute(
                text(
                    "SELECT category_id, responsible_department_id "
                    "FROM app.grievance_category_master "
                    "WHERE sensitive IS TRUE ORDER BY category_id LIMIT 1"
                )
            ).one()

            for uid in (cit_id, sup_id, off_id, other_dept_off_id):
                tx.execute(text("INSERT INTO auth.users(id) VALUES (:id)"), {"id": uid})

            for uid, name, role, taluka in (
                (cit_id, "FI Cit", "CITIZEN", "Nanded"),
                (sup_id, "FI Sup", "STAFF", None),
                (off_id, "FI Off", "STAFF", None),
                (other_dept_off_id, "FI Other Off", "STAFF", None),
            ):
                tx.execute(
                    text(
                        "UPDATE app.profiles "
                        "SET display_name = :name, platform_role = :role, "
                        "preferred_language = 'en', taluka_name = :taluka, is_active = true "
                        "WHERE id = :uid"
                    ),
                    {"uid": uid, "name": name, "role": role, "taluka": taluka},
                )

            tx.execute(
                text(
                    "INSERT INTO app.department_memberships(id, user_id, department_id, department_role, is_active) "
                    "VALUES (:sm, :sup, 'D001', 'SUPERVISOR', true), "
                    "(:om, :off, 'D001', 'OFFICER', true), "
                    "(:oom, :ood, 'D002', 'OFFICER', true)"
                ),
                {"sm": sup_mem, "sup": sup_id, "om": off_mem, "off": off_id, "oom": other_dept_mem, "ood": other_dept_off_id},
            )
            sens_sup_mem = tx.execute(
                text(
                    "INSERT INTO app.department_memberships(id, user_id, department_id, department_role, is_active) "
                    "VALUES (:mid, :uid, :dept, 'SUPERVISOR', true) "
                    "ON CONFLICT (user_id, department_id) DO UPDATE "
                    "SET department_role = 'SUPERVISOR', is_active = true "
                    "RETURNING id"
                ),
                {"mid": uuid.uuid4(), "uid": sup_id, "dept": sens_dept},
            ).scalar_one()
            sens_off_mem = tx.execute(
                text(
                    "INSERT INTO app.department_memberships(id, user_id, department_id, department_role, is_active) "
                    "VALUES (:mid, :uid, :dept, 'OFFICER', true) "
                    "ON CONFLICT (user_id, department_id) DO UPDATE "
                    "SET department_role = 'OFFICER', is_active = true "
                    "RETURNING id"
                ),
                {"mid": uuid.uuid4(), "uid": off_id, "dept": sens_dept},
            ).scalar_one()

            tx.execute(
                text(
                    "WITH ts AS (SELECT now() AS t) "
                    "INSERT INTO app.grievances(id, tracking_number, citizen_id, title, description, original_language, category_id, department_id, taluka_name, status, priority, sla_days, sla_due_at, is_sensitive, identity_hiding, auto_resolution_allowed, submitted_at) "
                    "SELECT :gid, 'NYAY-2026-FI5BTEST0001', :cit, 'FI Grievance Title', 'FI Grievance Description', 'en', 'C001', 'D001', 'Nanded', 'SUBMITTED', 'HIGH', 5, ts.t + interval '120 hours', false, false, true, ts.t FROM ts"
                ),
                {"gid": gid, "cit": cit_id},
            )
            tx.execute(
                text(
                    "WITH ts AS (SELECT now() AS t) "
                    "INSERT INTO app.grievances(id, tracking_number, citizen_id, title, description, original_language, category_id, department_id, taluka_name, status, priority, sla_days, sla_due_at, is_sensitive, identity_hiding, auto_resolution_allowed, submitted_at) "
                    "SELECT :sgid, 'NYAY-2026-FI5BTEST0002', :cit, 'FI Sens Title', 'FI Sens Description', 'en', :cat, :dept, 'Nanded', 'IN_PROGRESS', 'CRITICAL', 1, ts.t + interval '24 hours', true, true, false, ts.t FROM ts"
                ),
                {"sgid": sgid, "cit": cit_id, "cat": sens_cat, "dept": sens_dept},
            )
            tx.execute(
                text(
                    "INSERT INTO app.grievance_assignments(id, grievance_id, department_id, officer_membership_id, assigned_by_membership_id) "
                    "VALUES (:aid, :gid, 'D001', :om, :sm)"
                ),
                {"aid": aid, "gid": gid, "om": off_mem, "sm": sup_mem},
            )

        # Cross-department officer assignment rejected by trigger (SQLSTATE P0001)
        with pytest.raises(DBAPIError, match="Assignment department_id does not match grievance department") as exc_dept:
            with isolated.engine.begin() as tx:
                tx.execute(
                    text(
                        "INSERT INTO app.grievance_assignments(grievance_id, department_id, officer_membership_id, assigned_by_membership_id) "
                        "VALUES (:gid, 'D002', :oom, :sm)"
                    ),
                    {"gid": gid, "oom": other_dept_mem, "sm": sup_mem},
                )
        assert _sqlstate(exc_dept.value) == "P0001"

        # Second active assignment for same grievance blocked by exact partial unique index (SQLSTATE 23505)
        with pytest.raises(IntegrityError) as exc_dup:
            with isolated.engine.begin() as tx:
                tx.execute(
                    text(
                        "INSERT INTO app.grievance_assignments(grievance_id, department_id, officer_membership_id, assigned_by_membership_id) "
                        "VALUES (:gid, 'D001', :om, :sm)"
                    ),
                    {"gid": gid, "om": off_mem, "sm": sup_mem},
                )
        assert _sqlstate(exc_dup.value) == "23505"
        assert _constraint_name(exc_dup.value) == "grievance_assignments_one_active_per_grievance_idx"

        # Assignment DELETE rejected by immutability trigger (SQLSTATE P0001)
        with pytest.raises(DBAPIError, match="immutable") as exc_del:
            with isolated.engine.begin() as tx:
                tx.execute(text("DELETE FROM app.grievance_assignments WHERE id = :aid"), {"aid": aid})
        assert _sqlstate(exc_del.value) == "P0001"

        # Audit row INSERT succeeds, then UPDATE/DELETE blocked by immutability trigger
        audit_id = uuid.uuid4()
        with isolated.engine.begin() as tx:
            tx.execute(
                text(
                    "INSERT INTO app.grievance_workflow_audit(id, grievance_id, assignment_id, action_type, previous_status, new_status, actor_membership_id, actor_role_snapshot, department_id, target_officer_membership_id, grievance_version) "
                    "VALUES (:auid, :gid, :aid, 'ASSIGN', 'SUBMITTED', 'ASSIGNED', :sm, 'SUPERVISOR', 'D001', :om, 2)"
                ),
                {"auid": audit_id, "gid": gid, "aid": aid, "sm": sup_mem, "om": off_mem},
            )
        with pytest.raises(DBAPIError, match="immutable") as exc_aud:
            with isolated.engine.begin() as tx:
                tx.execute(
                    text("UPDATE app.grievance_workflow_audit SET new_status = 'RESOLVED' WHERE id = :auid"),
                    {"auid": audit_id},
                )
        assert _sqlstate(exc_aud.value) == "P0001"

        # Sensitive assignment succeeds, THEN sensitive resolution explicitly blocked by resolution trigger (P0001)
        s_aid = uuid.uuid4()
        with isolated.engine.begin() as tx:
            tx.execute(
                text(
                    "INSERT INTO app.grievance_assignments(id, grievance_id, department_id, officer_membership_id, assigned_by_membership_id) "
                    "VALUES (:aid, :gid, :dept, :om, :sm)"
                ),
                {"aid": s_aid, "gid": sgid, "dept": sens_dept, "om": sens_off_mem, "sm": sens_sup_mem},
            )
        with pytest.raises(DBAPIError, match="Sensitive grievances cannot be resolved through standard workflow") as exc_sens:
            with isolated.engine.begin() as tx:
                tx.execute(
                    text(
                        "INSERT INTO app.grievance_resolutions(grievance_id, assignment_id, resolved_by_membership_id, department_id, public_resolution_summary) "
                        "VALUES (:gid, :aid, :om, :dept, 'Attempted bypass resolution on sensitive grievance.')"
                    ),
                    {"gid": sgid, "aid": s_aid, "om": sens_off_mem, "dept": sens_dept},
                )
        assert _sqlstate(exc_sens.value) == "P0001"
    finally:
        cleanup_isolated_grievance_database(bootstrap, isolated)
        after_parent = capture_workflow_db_fingerprint(bootstrap.engine)
        bootstrap.engine.dispose()
        assert before_parent == after_parent
