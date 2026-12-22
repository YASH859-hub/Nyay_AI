from __future__ import annotations

import ipaddress
import os
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url


pytestmark = pytest.mark.integration

MIGRATION = (
    Path(__file__).resolve().parents[2]
    / "scripts"
    / "sql"
    / "migrations"
    / "004_identity_schema.sql"
)


def _disposable_test_database_url() -> str | None:
    return os.getenv("TEST_DATABASE_URL")


def _require_disposable_database():
    raw = _disposable_test_database_url()
    if not raw:
        pytest.skip("TEST_DATABASE_URL is not configured.")
    url = make_url(raw)
    host = (url.host or "").lower()
    if host not in {"localhost", "127.0.0.1", "::1"}:
        try:
            ipaddress.ip_address(host)
        except ValueError:
            raise RuntimeError("TEST_DATABASE_URL must use a loopback host.")
        if not ipaddress.ip_address(host).is_loopback:
            raise RuntimeError("Refused a non-loopback mutation target.")
    database = (url.database or "").lower()
    if "test" not in database:
        raise RuntimeError(
            "Refused: TEST_DATABASE_URL database name must contain 'test'."
        )
    return url


@pytest.fixture
def identity_database():
    url = _require_disposable_database()
    engine = create_engine(url)
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE SCHEMA IF NOT EXISTS auth")
        connection.exec_driver_sql("CREATE SCHEMA IF NOT EXISTS app")
        connection.exec_driver_sql("DROP TABLE IF EXISTS app.department_memberships CASCADE")
        connection.exec_driver_sql("DROP TABLE IF EXISTS app.profiles CASCADE")
        connection.exec_driver_sql("DROP TABLE IF EXISTS app.department_directory CASCADE")
        connection.exec_driver_sql("DROP TABLE IF EXISTS app.talukas CASCADE")
        connection.exec_driver_sql("DROP TABLE IF EXISTS auth.users CASCADE")
        connection.exec_driver_sql("""
            CREATE TABLE auth.users (
                id uuid PRIMARY KEY
            )
        """)
        connection.exec_driver_sql("""
            CREATE TABLE app.department_directory (
                department_id text PRIMARY KEY
            )
        """)
        connection.exec_driver_sql("""
            CREATE TABLE app.talukas (
                name text PRIMARY KEY
            )
        """)
        connection.execute(
            text("INSERT INTO app.department_directory(department_id) VALUES ('D1')")
        )
        connection.execute(
            text("INSERT INTO app.talukas(name) VALUES ('Mukhed')")
        )
        connection.exec_driver_sql(MIGRATION.read_text(encoding="utf-8"))
    yield engine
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
                VALUES (:id, 'D1', 'OFFICER')
            """),
            {"id": user_id},
        )
        with pytest.raises(Exception):
            connection.execute(
                text("""
                    INSERT INTO app.department_memberships(
                        user_id, department_id, department_role
                    )
                    VALUES (:id, 'D1', 'SUPERVISOR')
                """),
                {"id": user_id},
            )


def test_identity_mutation_safety_rejects_hosted_database(monkeypatch):
    monkeypatch.setenv(
        "TEST_DATABASE_URL",
        "postgresql://user:password@example.supabase.co:5432/postgres",
    )
    with pytest.raises(RuntimeError, match="loopback"):
        _require_disposable_database()
