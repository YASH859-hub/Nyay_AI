from __future__ import annotations

import os
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from backend.tests.identity_db_support import (
    open_validated_disposable_database,
    require_disposable_database,
)


pytestmark = pytest.mark.integration

MIGRATION = (
    Path(__file__).resolve().parents[2]
    / "scripts"
    / "sql"
    / "migrations"
    / "004_identity_schema.sql"
)


def _require_disposable_database():
    return require_disposable_database()


@pytest.fixture
def identity_database():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip("Set RUN_DB_INTEGRATION_TESTS=true to run disposable database tests.")
    target = open_validated_disposable_database()
    engine = target.engine
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql("CREATE SCHEMA IF NOT EXISTS auth")
            connection.exec_driver_sql("CREATE SCHEMA IF NOT EXISTS app")
            connection.exec_driver_sql("""
                CREATE TABLE IF NOT EXISTS auth.users (
                    id uuid PRIMARY KEY
                )
            """)
            connection.exec_driver_sql("""
                CREATE TABLE IF NOT EXISTS app.department_directory (
                    department_id text PRIMARY KEY
                )
            """)
            connection.exec_driver_sql("""
                CREATE TABLE IF NOT EXISTS app.talukas (
                    name text PRIMARY KEY
                )
            """)
            connection.exec_driver_sql(
                MIGRATION.read_text(encoding="utf-8"),
                execution_options={"no_parameters": True},
            )
        yield engine
    finally:
        engine.dispose()


def test_disposable_migration_provisions_citizen_profile(identity_database):
    user_id = uuid4()
    with identity_database.begin() as connection:
        connection.execute(
            text("INSERT INTO auth.users(id) VALUES (:id)"),
            {"id": user_id},
        )
        profile = connection.execute(
            text("""
                SELECT id, platform_role, preferred_language, is_active
                FROM app.profiles
                WHERE id=:id
            """),
            {"id": user_id},
        ).one()
        assert profile.platform_role == "CITIZEN"
        assert profile.preferred_language == "mr"
        assert profile.is_active is True


def test_disposable_migration_rejects_unknown_roles_and_duplicate_memberships(
    identity_database,
):
    user_id = uuid4()
    with identity_database.begin() as connection:
        connection.execute(
            text("INSERT INTO auth.users(id) VALUES (:id)"),
            {"id": user_id},
        )
        connection.execute(
            text("""
                UPDATE app.profiles
                SET platform_role='STAFF'
                WHERE id=:id
            """),
            {"id": user_id},
        )
        connection.execute(
            text("""
                INSERT INTO app.department_memberships(
                    user_id, department_id, department_role
                )
                VALUES (:id, 'D001', 'OFFICER')
            """),
            {"id": user_id},
        )
        with pytest.raises(IntegrityError) as exc_info:
            connection.execute(
                text("""
                    INSERT INTO app.department_memberships(
                        user_id, department_id, department_role
                    )
                    VALUES (:id, 'D001', 'SUPERVISOR')
                """),
                {"id": user_id},
            )
        assert (
            getattr(exc_info.value.orig, "sqlstate", None)
            or getattr(exc_info.value.orig, "pgcode", None)
        ) == "23505"


def test_identity_mutation_safety_rejects_hosted_database(monkeypatch):
    monkeypatch.setenv(
        "TEST_DATABASE_URL",
        "postgresql://user:password@example.supabase.co:5432/postgres",
    )
    with pytest.raises(RuntimeError, match="loopback"):
        _require_disposable_database()


def test_disposable_database_safety_requires_marker(monkeypatch):
    monkeypatch.setenv(
        "TEST_DATABASE_URL",
        "postgresql://nyay_test:test@127.0.0.1:54329/nyay_identity_test",
    )
    monkeypatch.setenv("TEST_DISPOSABLE_MUTATION", "true")
    monkeypatch.delenv("TEST_DATABASE_MARKER", raising=False)
    with pytest.raises(RuntimeError, match="TEST_DATABASE_MARKER"):
        _require_disposable_database()


def test_disposable_database_safety_rejects_query_options(monkeypatch):
    monkeypatch.setenv(
        "TEST_DATABASE_URL",
        "postgresql://nyay_test:test@127.0.0.1:54329/nyay_identity_test?sslmode=require",
    )
    monkeypatch.setenv("TEST_DATABASE_MARKER", "nyay_identity_test_v1")
    monkeypatch.setenv("TEST_DISPOSABLE_MUTATION", "true")
    with pytest.raises(RuntimeError, match="query"):
        _require_disposable_database()


def test_disposable_database_safety_requires_mutation_opt_in(monkeypatch):
    monkeypatch.setenv(
        "TEST_DATABASE_URL",
        "postgresql://nyay_test:test@127.0.0.1:54329/nyay_identity_test",
    )
    monkeypatch.setenv("TEST_DATABASE_MARKER", "nyay_identity_test_v1")
    monkeypatch.delenv("TEST_DISPOSABLE_MUTATION", raising=False)
    with pytest.raises(RuntimeError, match="TEST_DISPOSABLE_MUTATION"):
        _require_disposable_database()


def test_disposable_database_safety_rejects_wrong_database_name(monkeypatch):
    monkeypatch.setenv(
        "TEST_DATABASE_URL",
        "postgresql://nyay_test:test@127.0.0.1:54329/unmarked",
    )
    monkeypatch.setenv("TEST_DATABASE_MARKER", "nyay_identity_test_v1")
    monkeypatch.setenv("TEST_DISPOSABLE_MUTATION", "true")
    with pytest.raises(RuntimeError, match="unexpected test database name"):
        _require_disposable_database()
