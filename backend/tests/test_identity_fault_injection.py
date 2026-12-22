from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text


pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
LOCAL_URL = "postgresql://nyay_test:nyay_local_disposable_password@127.0.0.1:54329/nyay_identity_test"


@pytest.fixture
def fault_database():
    url = os.getenv("TEST_DATABASE_URL", LOCAL_URL)
    if os.getenv("TEST_DISPOSABLE_MUTATION", "").lower() != "true":
        pytest.skip("TEST_DISPOSABLE_MUTATION=true is required.")
    if os.getenv("TEST_DATABASE_MARKER") != "nyay_identity_test_v1":
        pytest.skip("TEST_DATABASE_MARKER=nyay_identity_test_v1 is required.")
    engine = create_engine(url)
    yield engine
    engine.dispose()


def _run_verifier(database_url: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["DATABASE_URL"] = database_url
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
    result = _run_verifier(LOCAL_URL)
    assert result.returncode == 0
    assert "FINAL RESULT                        PASS" in result.stdout
    return result


def _assert_invalid(engine, expected_check: str):
    result = _run_verifier(LOCAL_URL)
    assert result.returncode != 0
    assert "FINAL RESULT                        FAIL" in result.stdout
    assert expected_check in result.stdout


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


def test_unavailable_database_connection():
    result = _run_verifier("postgresql://nyay_test:unused@127.0.0.1:1/nyay_identity_test")
    assert result.returncode != 0
    assert "Connection                          FAIL" in result.stdout
    assert "Read-only transaction               SKIPPED" in result.stdout
