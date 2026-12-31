from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import text

from backend.tests.identity_db_support import (
    open_validated_disposable_database,
    verifier_output_failed_check,
    verifier_output_is_healthy,
)


pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
@pytest.fixture
def fault_database():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip("Set RUN_DB_INTEGRATION_TESTS=true to run disposable database tests.")
    target = open_validated_disposable_database()
    try:
        yield target.engine
    finally:
        target.engine.dispose()


def _run_verifier(database_url: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["DATABASE_URL"] = database_url
    for name in (
        "PGHOST", "PGHOSTADDR", "PGPORT", "PGDATABASE",
        "PGUSER", "PGPASSWORD", "PGSERVICE", "PGOPTIONS",
    ):
        env.pop(name, None)
    env.pop("TEST_DATABASE_URL", None)
    env.pop("TEST_DATABASE_MARKER", None)
    env.pop("TEST_DISPOSABLE_MUTATION", None)
    env.pop("RUN_DB_INTEGRATION_TESTS", None)
    return subprocess.run(
        [sys.executable, "-m", "scripts.verify_identity"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def _assert_healthy_before_and_after(engine):
    result = _run_verifier(str(engine.url.render_as_string(hide_password=False)))
    assert result.returncode == 0
    assert verifier_output_is_healthy(result.stdout)
    return result


def _assert_invalid(engine, expected_check: str):
    result = _run_verifier(str(engine.url.render_as_string(hide_password=False)))
    assert result.returncode != 0
    assert verifier_output_failed_check(result.stdout, expected_check)


def test_disabled_profile_timestamp_trigger(fault_database):
    _assert_healthy_before_and_after(fault_database)
    try:
        with fault_database.begin() as connection:
            connection.execute(text(
                "ALTER TABLE app.profiles DISABLE TRIGGER profiles_set_updated_at"
            ))
        _assert_invalid(fault_database, "Profile timestamp trigger")
    finally:
        with fault_database.begin() as connection:
            connection.execute(text(
                "ALTER TABLE app.profiles ENABLE TRIGGER profiles_set_updated_at"
            ))
    _assert_healthy_before_and_after(fault_database)


def test_anonymous_profile_display_name_select(fault_database):
    _assert_healthy_before_and_after(fault_database)
    try:
        with fault_database.begin() as connection:
            connection.execute(text(
                "GRANT SELECT(display_name) ON app.profiles TO anon"
            ))
        _assert_invalid(fault_database, "Client column privileges")
    finally:
        with fault_database.begin() as connection:
            connection.execute(text(
                "REVOKE SELECT(display_name) ON app.profiles FROM anon"
            ))
    _assert_healthy_before_and_after(fault_database)


def test_unsafe_eligibility_function_search_path(fault_database):
    _assert_healthy_before_and_after(fault_database)
    try:
        with fault_database.begin() as connection:
            connection.execute(text(
                "ALTER FUNCTION app.ensure_department_membership_eligible() "
                "SET search_path='public'"
            ))
        _assert_invalid(fault_database, "Eligibility function security")
    finally:
        with fault_database.begin() as connection:
            connection.execute(text(
                "ALTER FUNCTION app.ensure_department_membership_eligible() "
                "SET search_path='' "
            ))
    _assert_healthy_before_and_after(fault_database)


def test_authenticated_provisioning_function_execute(fault_database):
    _assert_healthy_before_and_after(fault_database)
    try:
        with fault_database.begin() as connection:
            connection.execute(text(
                "GRANT EXECUTE ON FUNCTION app.provision_auth_profile() "
                "TO authenticated"
            ))
        _assert_invalid(fault_database, "Protected function EXECUTE")
    finally:
        with fault_database.begin() as connection:
            connection.execute(text(
                "REVOKE EXECUTE ON FUNCTION app.provision_auth_profile() "
                "FROM authenticated"
            ))
    _assert_healthy_before_and_after(fault_database)


def test_incorrect_active_user_index(fault_database):
    _assert_healthy_before_and_after(fault_database)
    try:
        with fault_database.begin() as connection:
            connection.execute(text(
                "DROP INDEX app.department_memberships_active_user_idx"
            ))
            connection.execute(text(
                "CREATE INDEX department_memberships_active_user_idx "
                "ON app.department_memberships(department_id) "
                "WHERE is_active"
            ))
        _assert_invalid(fault_database, "Active user index")
    finally:
        with fault_database.begin() as connection:
            connection.execute(text(
                "DROP INDEX app.department_memberships_active_user_idx"
            ))
            connection.execute(text(
                "CREATE INDEX department_memberships_active_user_idx "
                "ON app.department_memberships(user_id, department_id) "
                "WHERE is_active"
            ))
    _assert_healthy_before_and_after(fault_database)


def test_signup_trigger_after_update(fault_database):
    _assert_healthy_before_and_after(fault_database)
    try:
        with fault_database.begin() as connection:
            connection.execute(text(
                "DROP TRIGGER provision_app_profile_after_auth_user ON auth.users"
            ))
            connection.execute(text(
                "CREATE TRIGGER provision_app_profile_after_auth_user "
                "AFTER UPDATE ON auth.users "
                "FOR EACH ROW EXECUTE FUNCTION app.provision_auth_profile()"
            ))
        _assert_invalid(fault_database, "Profile signup trigger")
    finally:
        with fault_database.begin() as connection:
            connection.execute(text(
                "DROP TRIGGER provision_app_profile_after_auth_user ON auth.users"
            ))
            connection.execute(text(
                "CREATE TRIGGER provision_app_profile_after_auth_user "
                "AFTER INSERT ON auth.users "
                "FOR EACH ROW EXECUTE FUNCTION app.provision_auth_profile()"
            ))
    _assert_healthy_before_and_after(fault_database)


def test_extra_platform_role_constraint(fault_database):
    _assert_healthy_before_and_after(fault_database)
    try:
        with fault_database.begin() as connection:
            connection.execute(text(
                "ALTER TABLE app.profiles "
                "DROP CONSTRAINT profiles_platform_role_check"
            ))
            connection.execute(text("""
                ALTER TABLE app.profiles
                ADD CONSTRAINT profiles_platform_role_check
                CHECK (platform_role = ANY (
                    ARRAY['CITIZEN'::text, 'STAFF'::text,
                          'ADMIN'::text, 'EXTRA'::text]
                ))
            """))
        _assert_invalid(fault_database, "Constraints")
    finally:
        with fault_database.begin() as connection:
            connection.execute(text(
                "ALTER TABLE app.profiles "
                "DROP CONSTRAINT profiles_platform_role_check"
            ))
            connection.execute(text("""
                ALTER TABLE app.profiles
                ADD CONSTRAINT profiles_platform_role_check
                CHECK (platform_role = ANY (
                    ARRAY['CITIZEN'::text, 'STAFF'::text, 'ADMIN'::text]
                ))
            """))
    _assert_healthy_before_and_after(fault_database)


def test_permissive_platform_role_constraint(fault_database):
    _assert_healthy_before_and_after(fault_database)
    try:
        with fault_database.begin() as connection:
            connection.execute(text(
                "ALTER TABLE app.profiles "
                "DROP CONSTRAINT profiles_platform_role_check"
            ))
            connection.execute(text("""
                ALTER TABLE app.profiles
                ADD CONSTRAINT profiles_platform_role_check
                CHECK (
                    platform_role = ANY (
                        ARRAY['CITIZEN'::text, 'STAFF'::text, 'ADMIN'::text]
                    )
                    OR platform_role IS NOT NULL
                )
            """))
        _assert_invalid(fault_database, "Constraints")
    finally:
        with fault_database.begin() as connection:
            connection.execute(text(
                "ALTER TABLE app.profiles "
                "DROP CONSTRAINT profiles_platform_role_check"
            ))
            connection.execute(text("""
                ALTER TABLE app.profiles
                ADD CONSTRAINT profiles_platform_role_check
                CHECK (platform_role = ANY (
                    ARRAY['CITIZEN'::text, 'STAFF'::text, 'ADMIN'::text]
                ))
            """))
    _assert_healthy_before_and_after(fault_database)


@pytest.mark.parametrize(
    ("table", "column", "members", "valid"),
    [
        pytest.param("profiles", "platform_role", "'CITIZEN','STAFF','ADMIN','admin'", False, id="FI-10"),
        pytest.param("profiles", "platform_role", "'CITIZEN','STAFF','ADMIN',''", False, id="FI-11"),
        pytest.param("profiles", "platform_role", "'CITIZEN','STAFF','ADMIN','admin',''", False, id="FI-12"),
        pytest.param("profiles", "platform_role", "'CITIZEN','STAFF','ADMIN','STA FF'", False, id="FI-13"),
        pytest.param("profiles", "preferred_language", "'mr','hi','en','EN'", False, id="FI-14"),
        pytest.param("department_memberships", "department_role", "'OFFICER','SUPERVISOR','officer'", False, id="FI-15"),
        pytest.param("profiles", "platform_role", "'CITIZEN','STAFF','admin'", False, id="FI-16"),
        pytest.param("profiles", "platform_role", "'ADMIN','CITIZEN','STAFF'", True, id="FI-17"),
    ],
)
def test_identity_check_literals(fault_database, table, column, members, valid):
    _assert_healthy_before_and_after(fault_database)
    relation = f"app.{table}"
    name = f"{table}_{column}_check"
    alter = f"ALTER TABLE {relation}"

    def replace_constraint(connection, definition):
        connection.exec_driver_sql(f"{alter} DROP CONSTRAINT {name}")
        connection.exec_driver_sql(f"{alter} ADD CONSTRAINT {name} {definition}")

    with fault_database.begin() as connection:
        original = connection.execute(text("""
            SELECT pg_catalog.pg_get_constraintdef(oid)
            FROM pg_catalog.pg_constraint
            WHERE conrelid = CAST(:relation AS regclass) AND conname = :name
        """), {"relation": relation, "name": name}).scalar_one()
        replace_constraint(connection, f"CHECK ({column} IN ({members}))")

    try:
        result = _run_verifier(fault_database.url.render_as_string(hide_password=False))
        if valid:
            assert result.returncode == 0
            assert verifier_output_is_healthy(result.stdout)
            assert re.search(r"(?m)^Constraints\s+PASS$", result.stdout)
        else:
            assert verifier_output_failed_check(result.stdout, "Constraints")
            assert result.returncode == 1
            failed_labels = re.findall(r"(?m)^(.+?) +(?:FAIL|SKIPPED)$", result.stdout)
            assert failed_labels == ["Constraints", "FINAL RESULT"]
    finally:
        with fault_database.begin() as connection:
            replace_constraint(connection, original)
        _assert_healthy_before_and_after(fault_database)


def test_unavailable_database_connection():
    result = _run_verifier("postgresql://nyay_test:unused@127.0.0.1:1/nyay_identity_test")
    assert result.returncode != 0
    assert "Connection                          FAIL" in result.stdout
    assert "Read-only transaction               SKIPPED" in result.stdout
