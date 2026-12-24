from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import text

from backend.tests.grievance_workflow_db_support import (
    MIGRATION_007_PATH,
    ROLLBACK_007_PATH,
    apply_migration_007,
    capture_workflow_db_fingerprint,
    cleanup_isolated_grievance_database,
    provision_isolated_workflow_database,
    validate_disposable_grievance_bootstrap,
)

pytestmark = pytest.mark.integration


def _require_integration():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip("Set RUN_DB_INTEGRATION_TESTS=true to run PostgreSQL fault-injection tests.")


def test_migration_007_security_preflight_and_guarded_rollback():
    _require_integration()
    bootstrap = validate_disposable_grievance_bootstrap()
    before_parent = capture_workflow_db_fingerprint(bootstrap.engine)
    isolated = provision_isolated_workflow_database(bootstrap, apply_migration_007_flag=True)
    try:
        rollback_sql = ROLLBACK_007_PATH.read_text(encoding="utf-8")

        # 1. Rollback fails closed when confirmation setting is omitted
        with pytest.raises(Exception):
            with isolated.engine.connect().execution_options(
                isolation_level="AUTOCOMMIT",
                no_parameters=True,
            ) as conn:
                conn.exec_driver_sql(rollback_sql)

        # 2. Preflight rejects pre-existing RLS downgrade before migration reapplication
        with isolated.engine.begin() as tx:
            tx.execute(text("ALTER TABLE app.grievance_assignments DISABLE ROW LEVEL SECURITY"))
        with pytest.raises(Exception, match="Security drift"):
            apply_migration_007(isolated.engine)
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
                    "SELECT :gid, 'NYAY-2026-FI5BTEST0001', :cit, 'FI Grievance Title', 'FI Grievance Description', 'en', 'C001', 'D001', 'Nanded', 'SUBMITTED', 'HIGH', 5, ts.t + interval '5 days', false, false, true, ts.t FROM ts"
                ),
                {"gid": gid, "cit": cit_id},
            )
            tx.execute(
                text(
                    "WITH ts AS (SELECT now() AS t) "
                    "INSERT INTO app.grievances(id, tracking_number, citizen_id, title, description, original_language, category_id, department_id, taluka_name, status, priority, sla_days, sla_due_at, is_sensitive, identity_hiding, auto_resolution_allowed, submitted_at) "
                    "SELECT :sgid, 'NYAY-2026-FI5BTEST0002', :cit, 'FI Sens Title', 'FI Sens Description', 'en', :cat, :dept, 'Nanded', 'IN_PROGRESS', 'CRITICAL', 1, ts.t + interval '1 day', true, true, false, ts.t FROM ts"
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

        # Cross-department officer assignment rejected
        with pytest.raises(Exception):
            with isolated.engine.begin() as tx:
                tx.execute(
                    text(
                        "INSERT INTO app.grievance_assignments(grievance_id, department_id, officer_membership_id, assigned_by_membership_id) "
                        "VALUES (:gid, 'D002', :oom, :sm)"
                    ),
                    {"gid": gid, "oom": other_dept_mem, "sm": sup_mem},
                )

        # Second active assignment for same grievance blocked by partial unique index
        with pytest.raises(Exception):
            with isolated.engine.begin() as tx:
                tx.execute(
                    text(
                        "INSERT INTO app.grievance_assignments(grievance_id, department_id, officer_membership_id, assigned_by_membership_id) "
                        "VALUES (:gid, 'D001', :om, :sm)"
                    ),
                    {"gid": gid, "om": off_mem, "sm": sup_mem},
                )

        # Assignment DELETE rejected by immutability trigger
        with pytest.raises(Exception):
            with isolated.engine.begin() as tx:
                tx.execute(
                    text("DELETE FROM app.grievance_assignments WHERE id = :aid"),
                    {"aid": aid},
                )

        # Sensitive resolution blocked by resolution trigger
        s_aid = uuid.uuid4()
        with isolated.engine.begin() as tx:
            tx.execute(
                text(
                    "INSERT INTO app.grievance_assignments(id, grievance_id, department_id, officer_membership_id, assigned_by_membership_id) "
                    "VALUES (:aid, :gid, :dept, :om, :sm)"
                ),
                {"aid": s_aid, "gid": sgid, "dept": sens_dept, "om": sens_off_mem, "sm": sens_sup_mem},
            )
        with pytest.raises(Exception, match="Sensitive grievances cannot be resolved"):
            with isolated.engine.begin() as tx:
                tx.execute(
                    text(
                        "INSERT INTO app.grievance_resolutions(grievance_id, assignment_id, resolved_by_membership_id, department_id, public_resolution_summary) "
                        "VALUES (:gid, :aid, :om, :dept, 'Attempted bypass resolution on sensitive grievance.')"
                    ),
                    {"gid": sgid, "aid": s_aid, "om": sens_off_mem, "dept": sens_dept},
                )
    finally:
        cleanup_isolated_grievance_database(bootstrap, isolated)
        after_parent = capture_workflow_db_fingerprint(bootstrap.engine)
        bootstrap.engine.dispose()
        assert before_parent == after_parent
