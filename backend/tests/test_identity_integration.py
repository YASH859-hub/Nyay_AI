from __future__ import annotations

import ipaddress
import os
import re
import socket
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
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
    if url.drivername not in {"postgresql", "postgresql+psycopg"}:
        raise RuntimeError("TEST_DATABASE_URL must use the PostgreSQL Psycopg driver.")
    if url.query:
        raise RuntimeError("TEST_DATABASE_URL must not use service or custom query settings.")
    if host not in {"localhost", "127.0.0.1", "::1"}:
        try:
            ipaddress.ip_address(host)
        except ValueError:
            raise RuntimeError("TEST_DATABASE_URL must use a loopback host.")
        if not ipaddress.ip_address(host).is_loopback:
            raise RuntimeError("Refused a non-loopback mutation target.")
    database = url.database or ""
    marker = os.getenv("TEST_DATABASE_MARKER")
    if not marker:
        raise RuntimeError("TEST_DATABASE_MARKER is required.")
    if database != "nyay_identity_test" and not re.fullmatch(r"nyay_identity_test_[a-z0-9]{8,32}", database):
        raise RuntimeError("TEST_DATABASE_URL uses an unexpected test database name.")
    if not re.fullmatch(r"nyay_identity_test_v[1-9][0-9]*", marker):
        raise RuntimeError("TEST_DATABASE_MARKER is not an exact recognized test marker.")
    if os.getenv("TEST_DISPOSABLE_MUTATION", "").lower() != "true":
        raise RuntimeError("TEST_DISPOSABLE_MUTATION=true is required.")
    return url


@pytest.fixture
def identity_database():
    url = _require_disposable_database()
    engine = create_engine(url)
    try:
        with engine.connect() as guard:
            server_marker = guard.execute(text("""
                SELECT marker
                FROM app.test_environment_marker
            """)).scalar_one_or_none()
            current_database = guard.execute(text("SELECT current_database()")).scalar_one()
            current_role = guard.execute(text("SELECT current_user")).scalar_one()
            if server_marker != os.getenv("TEST_DATABASE_MARKER"):
                raise RuntimeError("Server-side disposable database marker mismatch.")
            if current_database != (url.database or ""):
                raise RuntimeError("Connected database does not match TEST_DATABASE_URL.")
            if current_role != "nyay_test":
                raise RuntimeError("Unexpected disposable database role.")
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
