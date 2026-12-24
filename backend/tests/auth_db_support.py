from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
from urllib.parse import quote_plus
import uuid

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url

EXPECTED_IDENTITY_DB_HOST = "127.0.0.1"
EXPECTED_IDENTITY_DB_PORT = 54329
EXPECTED_IDENTITY_DB_NAME = "nyay_identity_test"
EXPECTED_IDENTITY_DB_USER = "nyay_test"
EXPECTED_IDENTITY_MARKER = "nyay_identity_test_v1"
MIGRATION_004_PATH = (
    Path(__file__).resolve().parents[2]
    / "scripts"
    / "sql"
    / "migrations"
    / "004_identity_schema.sql"
)


@dataclass(frozen=True, slots=True)
class BootstrapIdentityDatabase:
    url: str
    engine: Engine


@dataclass(frozen=True, slots=True)
class IsolatedAuthDatabase:
    database_name: str
    database_oid: int
    ownership_token: str
    url: str
    engine: Engine

    def __repr__(self) -> str:
        return (
            f"IsolatedAuthDatabase(database_name={self.database_name!r}, "
            f"database_oid={self.database_oid})"
        )


def _quote_ident(identifier: str) -> str:
    if not identifier or "\x00" in identifier or len(identifier) > 63:
        raise ValueError("Invalid PostgreSQL identifier.")
    return '"' + identifier.replace('"', '""') + '"'


def _normalize_psycopg_url(raw_url: str) -> str:
    parsed = make_url(raw_url.strip())
    if parsed.drivername not in {"postgresql", "postgresql+psycopg", "postgres"}:
        raise RuntimeError("Unsupported PostgreSQL driver in TEST_DATABASE_URL.")
    normalized = parsed.set(drivername="postgresql+psycopg")
    return normalized.render_as_string(hide_password=False)


def validate_disposable_identity_bootstrap() -> BootstrapIdentityDatabase:
    if os.getenv("TEST_DISPOSABLE_MUTATION", "").lower() != "true":
        raise RuntimeError(
            "TEST_DISPOSABLE_MUTATION=true is required for disposable auth DB tests."
        )
    if os.getenv("TEST_DATABASE_MARKER") != EXPECTED_IDENTITY_MARKER:
        raise RuntimeError("TEST_DATABASE_MARKER must match nyay_identity_test_v1.")
    raw_url = os.getenv("TEST_DATABASE_URL")
    if not raw_url:
        raise RuntimeError("TEST_DATABASE_URL must be configured explicitly.")

    normalized = _normalize_psycopg_url(raw_url)
    parsed = make_url(normalized)
    if parsed.host != EXPECTED_IDENTITY_DB_HOST:
        raise RuntimeError("Refusing non-loopback auth test database host.")
    if parsed.port != EXPECTED_IDENTITY_DB_PORT:
        raise RuntimeError("Refusing unexpected auth test database port.")
    if parsed.database != EXPECTED_IDENTITY_DB_NAME:
        raise RuntimeError("Refusing non-disposable identity bootstrap database name.")
    if parsed.username != EXPECTED_IDENTITY_DB_USER:
        raise RuntimeError("Refusing unexpected auth test database user.")
    if parsed.query:
        raise RuntimeError("Refusing unsafe query overrides in TEST_DATABASE_URL.")

    engine = create_engine(normalized, pool_pre_ping=True)
    try:
        with engine.connect() as conn:
            current_db, current_user = conn.execute(
                text("SELECT current_database(), current_user")
            ).one()
            if current_db != EXPECTED_IDENTITY_DB_NAME:
                raise RuntimeError("Connected database name did not match nyay_identity_test.")
            if current_user != EXPECTED_IDENTITY_DB_USER:
                raise RuntimeError("Connected role did not match nyay_test.")
            marker = conn.execute(
                text(
                    "SELECT marker FROM app.test_environment_marker "
                    "WHERE marker = :expected"
                ),
                {"expected": EXPECTED_IDENTITY_MARKER},
            ).scalar_one_or_none()
            if marker != EXPECTED_IDENTITY_MARKER:
                raise RuntimeError("Server-side identity test marker verification failed.")
    except BaseException:
        engine.dispose()
        raise

    return BootstrapIdentityDatabase(url=normalized, engine=engine)


def provision_isolated_auth_database(
    bootstrap: BootstrapIdentityDatabase,
) -> IsolatedAuthDatabase:
    child_name = f"nyay_auth_session_{uuid.uuid4().hex[:16]}"
    ownership_token = uuid.uuid4().hex

    with bootstrap.engine.connect().execution_options(
        isolation_level="AUTOCOMMIT"
    ) as conn:
        exists = conn.execute(
            text("SELECT 1 FROM pg_database WHERE datname = :name"),
            {"name": child_name},
        ).scalar_one_or_none()
        if exists is not None:
            raise RuntimeError("Generated isolated auth database name already exists.")
        conn.execute(
            text(
                f"CREATE DATABASE {_quote_ident(child_name)} "
                "TEMPLATE template0 ENCODING 'UTF8'"
            )
        )
        database_oid = int(
            conn.execute(
                text("SELECT oid FROM pg_database WHERE datname = :name"),
                {"name": child_name},
            ).scalar_one()
        )

    parsed_bootstrap = make_url(bootstrap.url)
    password = quote_plus(parsed_bootstrap.password or "")
    child_url = (
        f"postgresql+psycopg://{parsed_bootstrap.username}:{password}"
        f"@{parsed_bootstrap.host}:{parsed_bootstrap.port}/{child_name}"
    )
    child_engine = create_engine(child_url, pool_pre_ping=True)

    try:
        with child_engine.begin() as conn:
            conn.exec_driver_sql("CREATE SCHEMA IF NOT EXISTS app;")
            conn.exec_driver_sql("CREATE SCHEMA IF NOT EXISTS auth;")
            conn.exec_driver_sql(
                """
                DO $$
                BEGIN
                    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'anon') THEN
                        CREATE ROLE anon NOLOGIN;
                    END IF;
                    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'authenticated') THEN
                        CREATE ROLE authenticated NOLOGIN;
                    END IF;
                END;
                $$;
                """
            )
            conn.exec_driver_sql(
                """
                CREATE TABLE app.auth_session_ownership (
                    ownership_token text PRIMARY KEY
                );
                """
            )
            conn.execute(
                text(
                    "INSERT INTO app.auth_session_ownership(ownership_token) "
                    "VALUES (:token)"
                ),
                {"token": ownership_token},
            )
            conn.exec_driver_sql(
                """
                CREATE TABLE auth.users (
                    id uuid PRIMARY KEY,
                    email text,
                    raw_user_meta_data jsonb DEFAULT '{}'::jsonb,
                    created_at timestamptz NOT NULL DEFAULT now()
                );
                CREATE TABLE app.talukas (
                    name text PRIMARY KEY
                );
                CREATE TABLE app.department_directory (
                    department_id text PRIMARY KEY,
                    department_name text UNIQUE NOT NULL,
                    service_scope text NOT NULL,
                    jurisdiction_type text NOT NULL,
                    jurisdiction_mapping text NOT NULL,
                    contact_email_demo text,
                    contact_channel text,
                    mock_webhook_id text,
                    is_real_contact boolean NOT NULL CHECK (is_real_contact = false),
                    notes text
                );
                """
            )
        migration_sql = MIGRATION_004_PATH.read_text(encoding="utf-8")
        with child_engine.connect().execution_options(
            isolation_level="AUTOCOMMIT",
            no_parameters=True,
        ) as conn:
            conn.exec_driver_sql(migration_sql)
    except BaseException:
        child_engine.dispose()
        raise

    return IsolatedAuthDatabase(
        database_name=child_name,
        database_oid=database_oid,
        ownership_token=ownership_token,
        url=child_url,
        engine=child_engine,
    )


def cleanup_isolated_auth_database(
    bootstrap: BootstrapIdentityDatabase,
    isolated: IsolatedAuthDatabase,
) -> None:
    try:
        with isolated.engine.connect() as conn:
            current_db, current_oid = conn.execute(
                text(
                    "SELECT current_database(), oid "
                    "FROM pg_database WHERE datname = current_database()"
                )
            ).one()
            token = conn.execute(
                text(
                    "SELECT ownership_token FROM app.auth_session_ownership "
                    "WHERE ownership_token = :token"
                ),
                {"token": isolated.ownership_token},
            ).scalar_one_or_none()
            if (
                current_db != isolated.database_name
                or int(current_oid) != isolated.database_oid
                or token != isolated.ownership_token
            ):
                raise RuntimeError("Isolated auth database ownership verification failed.")
    finally:
        isolated.engine.dispose()

    with bootstrap.engine.connect().execution_options(
        isolation_level="AUTOCOMMIT"
    ) as conn:
        verified_oid = conn.execute(
            text("SELECT oid FROM pg_database WHERE datname = :name"),
            {"name": isolated.database_name},
        ).scalar_one_or_none()
        if verified_oid is None or int(verified_oid) != isolated.database_oid:
            raise RuntimeError("Refusing to drop unverified database OID.")
        conn.execute(text(f"DROP DATABASE {_quote_ident(isolated.database_name)}"))
