from __future__ import annotations

import io
import os
from pathlib import Path
import uuid

import pytest
from sqlalchemy import text

from backend.app.core.config import get_settings
from backend.app.database.connection import dispose_engine
from backend.tests.auth_db_support import (
    cleanup_isolated_auth_database,
    provision_isolated_auth_database,
    validate_disposable_identity_bootstrap,
)
import scripts.verify_profiles as verify_profiles_module
from scripts.verify_profiles import (
    _verify_identity_tables_and_triggers,
    _verify_profile_consistency,
    _verify_rls_and_privileges,
    verify_profiles,
)

PHASE_4C_SQL_PATH = (
    Path(__file__).resolve().parents[2]
    / "scripts"
    / "sql"
    / "verification"
    / "phase_4c_profiles.sql"
)


def _seed_hosted_equivalent_schema_and_data(engine) -> None:
    """Populate the full 20/30/800/16 synthetic reference dataset in an isolated child DB."""
    with engine.begin() as conn:
        conn.execution_options(no_parameters=True).exec_driver_sql(
            """
            CREATE TABLE IF NOT EXISTS app.grievance_category_master (
                category_id text PRIMARY KEY,
                responsible_department_id text REFERENCES app.department_directory(department_id)
            );
            CREATE TABLE IF NOT EXISTS app.mock_grievance_history (
                grievance_id text PRIMARY KEY
            );
            CREATE TABLE IF NOT EXISTS app.grievance_history_embeddings (
                grievance_id text PRIMARY KEY
            );
            INSERT INTO app.department_directory (
                department_id, department_name, service_scope,
                jurisdiction_type, jurisdiction_mapping, is_real_contact
            )
            SELECT
                'D' || lpad(i::text, 3, '0'),
                'Synthetic Dept ' || i,
                'District',
                'District-wide',
                'All 16 talukas',
                false
            FROM generate_series(1, 20) AS i
            ON CONFLICT DO NOTHING;

            INSERT INTO app.grievance_category_master (category_id, responsible_department_id)
            SELECT
                'C' || lpad(i::text, 3, '0'),
                'D' || lpad((mod(i - 1, 20) + 1)::text, 3, '0')
            FROM generate_series(1, 30) AS i
            ON CONFLICT DO NOTHING;

            INSERT INTO app.mock_grievance_history (grievance_id)
            SELECT 'H' || lpad(i::text, 4, '0')
            FROM generate_series(1, 800) AS i
            ON CONFLICT DO NOTHING;

            INSERT INTO app.talukas (name)
            SELECT 'Taluka ' || i
            FROM generate_series(1, 16) AS i
            ON CONFLICT DO NOTHING;
            """
        )


def _run_sql_verification_script(engine) -> list[tuple[list[str], list[tuple]]]:
    sql_text = PHASE_4C_SQL_PATH.read_text(encoding="utf-8")
    raw_conn = engine.raw_connection()
    result_sets: list[tuple[list[str], list[tuple]]] = []
    try:
        raw_conn.autocommit = True
        with raw_conn.cursor() as cur:
            cur.execute(sql_text)
            while True:
                if cur.description is not None:
                    cols = [desc.name for desc in cur.description]
                    rows = cur.fetchall()
                    result_sets.append((cols, rows))
                if not cur.nextset():
                    break
    finally:
        raw_conn.close()
    return result_sets


def _latest_summary_row(engine) -> dict[str, object]:
    result_sets = _run_sql_verification_script(engine)
    cols, rows = result_sets[-1]
    assert len(rows) == 1
    return dict(zip(cols, rows[0]))


def _run_hosted_verifier(
    isolated,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[int, str]:
    dispose_engine()
    get_settings.cache_clear()
    monkeypatch.setenv("RUN_HOSTED_PROFILE_VERIFICATION", "true")
    monkeypatch.setenv("DATABASE_URL", isolated.url)
    buf = io.StringIO()
    try:
        code = verify_profiles(mode="hosted", output=buf)
    finally:
        dispose_engine()
        get_settings.cache_clear()
    return code, buf.getvalue()


@pytest.fixture
def isolated_verifier_db():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip("Set RUN_DB_INTEGRATION_TESTS=true to run Docker verifier fault-injection tests.")
    bootstrap = validate_disposable_identity_bootstrap()
    isolated = provision_isolated_auth_database(bootstrap)
    try:
        _seed_hosted_equivalent_schema_and_data(isolated.engine)
        yield isolated
    finally:
        dispose_engine()
        get_settings.cache_clear()
        try:
            cleanup_isolated_auth_database(bootstrap, isolated)
        finally:
            bootstrap.engine.dispose()


@pytest.mark.integration
def test_baseline_empty_and_valid_population_pass_python_and_sql(
    isolated_verifier_db,
    monkeypatch: pytest.MonkeyPatch,
):
    # T15: Healthy empty tables (0 users, 0 profiles, 0 memberships) pass
    code_empty, out_empty = _run_hosted_verifier(isolated_verifier_db, monkeypatch)
    assert code_empty == 0, out_empty
    assert "7/7" in out_empty
    assert "FINAL RESULT: PASS" in out_empty
    summary_empty = _latest_summary_row(isolated_verifier_db.engine)
    assert summary_empty["phase_4c_ready"] is True
    assert summary_empty["missing_profiles"] == 0
    assert summary_empty["missing_required_triggers"] == 0
    assert summary_empty["exposed_table_privileges"] == 0
    assert summary_empty["exposed_column_privileges"] == 0

    # T16-T18: Incomplete citizen, unassigned active staff, and staffed officers/supervisors pass
    cit_incomplete = uuid.uuid4()
    cit_complete = uuid.uuid4()
    staff_unassigned = uuid.uuid4()
    staff_assigned = uuid.uuid4()
    with isolated_verifier_db.engine.begin() as conn:
        for uid, email in (
            (cit_incomplete, "cit_inc@example.invalid"),
            (cit_complete, "cit_cmp@example.invalid"),
            (staff_unassigned, "staff_un@example.invalid"),
            (staff_assigned, "staff_as@example.invalid"),
        ):
            conn.execute(
                text("INSERT INTO auth.users(id, email) VALUES (:id, :email)"),
                {"id": uid, "email": email},
            )
        conn.execute(
            text(
                "UPDATE app.profiles SET display_name = 'Complete Citizen', taluka_name = 'Taluka 1' "
                "WHERE id = :id"
            ),
            {"id": cit_complete},
        )
        conn.execute(
            text("UPDATE app.profiles SET platform_role = 'STAFF' WHERE id = ANY(:ids)"),
            {"ids": [staff_unassigned, staff_assigned]},
        )
        conn.execute(
            text(
                "INSERT INTO app.department_memberships(user_id, department_id, department_role) "
                "VALUES (:uid, 'D001', 'OFFICER'), (:uid, 'D002', 'SUPERVISOR')"
            ),
            {"uid": staff_assigned},
        )

    code_pop, out_pop = _run_hosted_verifier(isolated_verifier_db, monkeypatch)
    assert code_pop == 0, out_pop
    assert "Complete Citizen" not in out_pop
    assert str(cit_complete) not in out_pop
    summary_pop = _latest_summary_row(isolated_verifier_db.engine)
    assert summary_pop["phase_4c_ready"] is True
    assert summary_pop["total_profiles"] == 4
    assert summary_pop["active_memberships"] == 2


@pytest.mark.integration
def test_trigger_catalog_fault_injection_T01_to_T06(
    isolated_verifier_db,
    monkeypatch: pytest.MonkeyPatch,
):
    engine = isolated_verifier_db.engine

    # T01: Disabled signup trigger -> FAIL, restore -> PASS
    with engine.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE auth.users DISABLE TRIGGER provision_app_profile_after_auth_user")
    code, out = _run_hosted_verifier(isolated_verifier_db, monkeypatch)
    assert code == 1
    assert f"{'hosted_identity_tables_and_triggers':<40} FAIL" in out
    assert _latest_summary_row(engine)["disabled_required_triggers"] == 1
    with engine.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE auth.users ENABLE TRIGGER provision_app_profile_after_auth_user")
    assert _run_hosted_verifier(isolated_verifier_db, monkeypatch)[0] == 0

    # T05: Disabled timestamp trigger -> FAIL, restore -> PASS
    with engine.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE app.profiles DISABLE TRIGGER profiles_set_updated_at")
    assert _run_hosted_verifier(isolated_verifier_db, monkeypatch)[0] == 1
    assert _latest_summary_row(engine)["disabled_required_triggers"] == 1
    with engine.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE app.profiles ENABLE TRIGGER profiles_set_updated_at")
    assert _run_hosted_verifier(isolated_verifier_db, monkeypatch)[0] == 0

    # T02: Dropped signup trigger -> FAIL
    with engine.begin() as conn:
        conn.exec_driver_sql("DROP TRIGGER provision_app_profile_after_auth_user ON auth.users")
    assert _run_hosted_verifier(isolated_verifier_db, monkeypatch)[0] == 1
    assert _latest_summary_row(engine)["missing_required_triggers"] == 1

    # T03: Wrong trigger event (AFTER UPDATE instead of AFTER INSERT) -> FAIL
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TRIGGER provision_app_profile_after_auth_user "
            "AFTER UPDATE ON auth.users FOR EACH ROW EXECUTE FUNCTION app.provision_auth_profile()"
        )
    assert _run_hosted_verifier(isolated_verifier_db, monkeypatch)[0] == 1
    assert _latest_summary_row(engine)["invalid_required_triggers"] == 1

    # T04: Wrong trigger function -> FAIL
    with engine.begin() as conn:
        conn.exec_driver_sql("DROP TRIGGER provision_app_profile_after_auth_user ON auth.users")
        conn.exec_driver_sql(
            "CREATE FUNCTION app.wrong_trig_fn() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RETURN NEW; END; $$;"
        )
        conn.exec_driver_sql(
            "CREATE TRIGGER provision_app_profile_after_auth_user "
            "AFTER INSERT ON auth.users FOR EACH ROW EXECUTE FUNCTION app.wrong_trig_fn()"
        )
    assert _run_hosted_verifier(isolated_verifier_db, monkeypatch)[0] == 1
    assert _latest_summary_row(engine)["invalid_required_triggers"] == 1
    with engine.begin() as conn:
        conn.exec_driver_sql("DROP TRIGGER provision_app_profile_after_auth_user ON auth.users")
        conn.exec_driver_sql("DROP FUNCTION app.wrong_trig_fn()")
        conn.exec_driver_sql(
            "CREATE TRIGGER provision_app_profile_after_auth_user "
            "AFTER INSERT ON auth.users FOR EACH ROW EXECUTE FUNCTION app.provision_auth_profile()"
        )
    assert _run_hosted_verifier(isolated_verifier_db, monkeypatch)[0] == 0

    # T06: Missing required trigger replaced with unrelated trigger (count decoy) -> FAIL
    with engine.begin() as conn:
        conn.exec_driver_sql("DROP TRIGGER profiles_incompatible_change_check ON app.profiles")
        conn.exec_driver_sql(
            "CREATE TRIGGER decoy_profile_trigger "
            "BEFORE UPDATE ON app.profiles FOR EACH ROW EXECUTE FUNCTION app.set_identity_updated_at()"
        )
    assert _run_hosted_verifier(isolated_verifier_db, monkeypatch)[0] == 1
    summary_decoy = _latest_summary_row(engine)
    assert summary_decoy["missing_required_triggers"] == 1
    assert summary_decoy["phase_4c_ready"] is False
    with engine.begin() as conn:
        conn.exec_driver_sql("DROP TRIGGER decoy_profile_trigger ON app.profiles")
        conn.exec_driver_sql(
            "CREATE TRIGGER profiles_incompatible_change_check "
            "BEFORE UPDATE OF platform_role, is_active ON app.profiles "
            "FOR EACH ROW EXECUTE FUNCTION app.prevent_incompatible_profile_changes()"
        )

    # Function security hardening: search_path tampering fails verification
    with engine.begin() as conn:
        conn.exec_driver_sql("ALTER FUNCTION app.provision_auth_profile() RESET search_path")
    assert _run_hosted_verifier(isolated_verifier_db, monkeypatch)[0] == 1
    assert _latest_summary_row(engine)["invalid_trigger_functions"] == 1


@pytest.mark.integration
def test_rls_and_effective_privilege_fault_injection_T07_to_T13(
    isolated_verifier_db,
    monkeypatch: pytest.MonkeyPatch,
):
    engine = isolated_verifier_db.engine

    # T07: anon column-level SELECT on app.profiles(display_name)
    with engine.begin() as conn:
        conn.exec_driver_sql("GRANT SELECT (display_name) ON app.profiles TO anon")
    code, out = _run_hosted_verifier(isolated_verifier_db, monkeypatch)
    assert code == 1
    assert f"{'hosted_rls_and_privileges':<40} FAIL" in out
    assert _latest_summary_row(engine)["exposed_column_privileges"] > 0
    with engine.begin() as conn:
        conn.exec_driver_sql("REVOKE SELECT (display_name) ON app.profiles FROM anon")
    assert _run_hosted_verifier(isolated_verifier_db, monkeypatch)[0] == 0

    # T08: authenticated column-level UPDATE on app.profiles(platform_role)
    with engine.begin() as conn:
        conn.exec_driver_sql("GRANT UPDATE (platform_role) ON app.profiles TO authenticated")
    assert _run_hosted_verifier(isolated_verifier_db, monkeypatch)[0] == 1
    assert _latest_summary_row(engine)["exposed_column_privileges"] > 0
    with engine.begin() as conn:
        conn.exec_driver_sql("REVOKE UPDATE (platform_role) ON app.profiles FROM authenticated")

    # T09: authenticated column-level SELECT on app.department_memberships(department_role)
    with engine.begin() as conn:
        conn.exec_driver_sql("GRANT SELECT (department_role) ON app.department_memberships TO authenticated")
    assert _run_hosted_verifier(isolated_verifier_db, monkeypatch)[0] == 1
    assert _latest_summary_row(engine)["exposed_column_privileges"] > 0
    with engine.begin() as conn:
        conn.exec_driver_sql("REVOKE SELECT (department_role) ON app.department_memberships FROM authenticated")

    # T10: PUBLIC column-level SELECT on app.profiles(id)
    with engine.begin() as conn:
        conn.exec_driver_sql("GRANT SELECT (id) ON app.profiles TO PUBLIC")
    assert _run_hosted_verifier(isolated_verifier_db, monkeypatch)[0] == 1
    assert _latest_summary_row(engine)["exposed_column_privileges"] > 0
    with engine.begin() as conn:
        conn.exec_driver_sql("REVOKE SELECT (id) ON app.profiles FROM PUBLIC")

    # T11: Table-level grant + inherited role grant to anon
    helper_role = f"nyay_helper_ro_{uuid.uuid4().hex[:8]}"
    with engine.begin() as conn:
        conn.exec_driver_sql("GRANT SELECT ON app.profiles TO anon")
    assert _run_hosted_verifier(isolated_verifier_db, monkeypatch)[0] == 1
    assert _latest_summary_row(engine)["exposed_table_privileges"] > 0
    with engine.begin() as conn:
        conn.exec_driver_sql("REVOKE SELECT ON app.profiles FROM anon")
        conn.exec_driver_sql(f'CREATE ROLE "{helper_role}" NOLOGIN')
        conn.exec_driver_sql(f'GRANT SELECT ON app.profiles TO "{helper_role}"')
        conn.exec_driver_sql(f'GRANT "{helper_role}" TO anon')
    assert _run_hosted_verifier(isolated_verifier_db, monkeypatch)[0] == 1
    assert _latest_summary_row(engine)["exposed_table_privileges"] > 0
    with engine.begin() as conn:
        conn.exec_driver_sql(f'REVOKE "{helper_role}" FROM anon')
        conn.exec_driver_sql(f'REVOKE SELECT ON app.profiles FROM "{helper_role}"')
        conn.exec_driver_sql(f'DROP ROLE "{helper_role}"')
    assert _run_hosted_verifier(isolated_verifier_db, monkeypatch)[0] == 0

    # T12: Disable RLS on app.profiles -> FAIL, re-enable -> PASS
    with engine.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE app.profiles DISABLE ROW LEVEL SECURITY")
    assert _run_hosted_verifier(isolated_verifier_db, monkeypatch)[0] == 1
    assert _latest_summary_row(engine)["rls_disabled_tables"] == 1
    with engine.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE app.profiles ENABLE ROW LEVEL SECURITY")
    assert _run_hosted_verifier(isolated_verifier_db, monkeypatch)[0] == 0

    # T13: Disable RLS on app.department_memberships -> FAIL, re-enable -> PASS
    with engine.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE app.department_memberships DISABLE ROW LEVEL SECURITY")
    assert _run_hosted_verifier(isolated_verifier_db, monkeypatch)[0] == 1
    assert _latest_summary_row(engine)["rls_disabled_tables"] == 1
    with engine.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE app.department_memberships ENABLE ROW LEVEL SECURITY")
    assert _run_hosted_verifier(isolated_verifier_db, monkeypatch)[0] == 0


@pytest.mark.integration
def test_identity_consistency_and_opt_in_fault_injection_T14_and_T19(
    isolated_verifier_db,
    monkeypatch: pytest.MonkeyPatch,
):
    engine = isolated_verifier_db.engine

    # T14: Missing application profile while trigger is enabled -> trigger PASS, consistency FAIL
    missing_uid = uuid.uuid4()
    with engine.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE auth.users DISABLE TRIGGER provision_app_profile_after_auth_user")
        conn.execute(
            text("INSERT INTO auth.users(id, email) VALUES (:id, 'missing@example.invalid')"),
            {"id": missing_uid},
        )
        conn.exec_driver_sql("ALTER TABLE auth.users ENABLE TRIGGER provision_app_profile_after_auth_user")

    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        assert _verify_identity_tables_and_triggers(conn)[0] is True
        assert _verify_rls_and_privileges(conn)[0] is True
        cons_ok, cons_diag = _verify_profile_consistency(conn)
        assert cons_ok is False
        assert cons_diag is not None and "missing_profiles=1" in cons_diag
        assert str(missing_uid) not in cons_diag

    code, out = _run_hosted_verifier(isolated_verifier_db, monkeypatch)
    assert code == 1
    assert f"{'hosted_identity_tables_and_triggers':<40} PASS" in out
    assert f"{'hosted_profile_consistency':<40} FAIL" in out
    assert str(missing_uid) not in out
    summary = _latest_summary_row(engine)
    assert summary["missing_profiles"] == 1
    assert summary["phase_4c_ready"] is False

    # Restore missing profile, then inject active membership on a CITIZEN while triggers stay intact afterward
    with engine.begin() as conn:
        conn.execute(
            text("INSERT INTO app.profiles(id) VALUES (:id) ON CONFLICT DO NOTHING"),
            {"id": missing_uid},
        )
        conn.exec_driver_sql("ALTER TABLE app.department_memberships DISABLE TRIGGER department_memberships_eligibility_check")
        conn.execute(
            text(
                "INSERT INTO app.department_memberships(user_id, department_id, department_role, is_active) "
                "VALUES (:id, 'D001', 'OFFICER', true)"
            ),
            {"id": missing_uid},
        )
        conn.exec_driver_sql("ALTER TABLE app.department_memberships ENABLE TRIGGER department_memberships_eligibility_check")

    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        assert _verify_identity_tables_and_triggers(conn)[0] is True
        cons_ok2, cons_diag2 = _verify_profile_consistency(conn)
        assert cons_ok2 is False
        assert cons_diag2 is not None and "invalid_active_memberships=1" in cons_diag2
    assert _latest_summary_row(engine)["invalid_active_memberships"] == 1

    # T19: Opt-in guard blocks hosted mode without RUN_HOSTED_PROFILE_VERIFICATION=true
    monkeypatch.delenv("RUN_HOSTED_PROFILE_VERIFICATION", raising=False)
    called = False

    def _unexpected_session_factory():
        nonlocal called
        called = True
        raise AssertionError("Should not open DB session without opt-in")

    monkeypatch.setattr(verify_profiles_module, "get_session_factory", _unexpected_session_factory)
    buf = io.StringIO()
    blocked_code = verify_profiles(mode="hosted", output=buf)
    assert blocked_code == 1
    assert not called
    assert "RuntimeError" in buf.getvalue()
