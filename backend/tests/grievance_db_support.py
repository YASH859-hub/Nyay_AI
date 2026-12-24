from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
from urllib.parse import quote_plus
import uuid

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url

EXPECTED_GRIEVANCE_DB_HOST = "127.0.0.1"
EXPECTED_GRIEVANCE_DB_PORT = 54331
EXPECTED_GRIEVANCE_DB_NAME = "nyay_grievance_test"
EXPECTED_GRIEVANCE_DB_USER = "nyay_grievance_test"
EXPECTED_GRIEVANCE_MARKER = "nyay_grievance_test_v1"

_REPO_ROOT = Path(__file__).resolve().parents[2]
INIT_GRIEVANCE_SQL_PATH = _REPO_ROOT / "scripts" / "sql" / "test" / "init_grievance_test.sql"
MIGRATION_004_PATH = _REPO_ROOT / "scripts" / "sql" / "migrations" / "004_identity_schema.sql"
MIGRATION_006_PATH = _REPO_ROOT / "scripts" / "sql" / "migrations" / "006_grievance_foundation.sql"
ROLLBACK_006_PATH = _REPO_ROOT / "scripts" / "sql" / "rollback" / "006_grievance_foundation.sql"
VERIFICATION_5A_SQL_PATH = _REPO_ROOT / "scripts" / "sql" / "verification" / "phase_5a_grievances.sql"


@dataclass(frozen=True, slots=True)
class BootstrapGrievanceDatabase:
    url: str
    engine: Engine

    def __repr__(self) -> str:
        return "BootstrapGrievanceDatabase(url='<redacted>')"

    __str__ = __repr__


@dataclass(frozen=True, slots=True)
class IsolatedGrievanceDatabase:
    database_name: str
    database_oid: int
    ownership_token: str
    url: str
    engine: Engine

    def __repr__(self) -> str:
        return (
            f"IsolatedGrievanceDatabase(database_name={self.database_name!r}, "
            f"database_oid={self.database_oid})"
        )

    __str__ = __repr__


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


def validate_disposable_grievance_bootstrap() -> BootstrapGrievanceDatabase:
    if os.getenv("TEST_DISPOSABLE_MUTATION", "").lower() != "true":
        raise RuntimeError(
            "TEST_DISPOSABLE_MUTATION=true is required for disposable grievance DB tests."
        )
    if os.getenv("TEST_DATABASE_MARKER") != EXPECTED_GRIEVANCE_MARKER:
        raise RuntimeError("TEST_DATABASE_MARKER must match nyay_grievance_test_v1.")
    raw_url = os.getenv("TEST_DATABASE_URL")
    if not raw_url:
        raise RuntimeError("TEST_DATABASE_URL must be configured explicitly.")

    normalized = _normalize_psycopg_url(raw_url)
    parsed = make_url(normalized)
    if parsed.host != EXPECTED_GRIEVANCE_DB_HOST:
        raise RuntimeError("Refusing non-loopback grievance test database host.")
    if parsed.port != EXPECTED_GRIEVANCE_DB_PORT:
        raise RuntimeError("Refusing unexpected grievance test database port.")
    if parsed.database != EXPECTED_GRIEVANCE_DB_NAME:
        raise RuntimeError("Refusing non-disposable grievance bootstrap database name.")
    if parsed.username != EXPECTED_GRIEVANCE_DB_USER:
        raise RuntimeError("Refusing unexpected grievance test database user.")
    if parsed.query:
        raise RuntimeError("Refusing unsafe query overrides in TEST_DATABASE_URL.")

    engine = create_engine(normalized, pool_pre_ping=True)
    try:
        with engine.connect() as conn:
            current_db, current_user = conn.execute(
                text("SELECT current_database(), current_user")
            ).one()
            if current_db != EXPECTED_GRIEVANCE_DB_NAME:
                raise RuntimeError("Connected database name did not match nyay_grievance_test.")
            if current_user != EXPECTED_GRIEVANCE_DB_USER:
                raise RuntimeError("Connected role did not match nyay_grievance_test.")
            marker_rel = conn.execute(
                text("SELECT pg_catalog.to_regclass('app.test_environment_marker')")
            ).scalar_one_or_none()
            if marker_rel is None:
                raise RuntimeError("Server-side grievance test marker table is missing.")
            has_marker_col = conn.execute(
                text(
                    "SELECT EXISTS ("
                    "SELECT 1 FROM pg_catalog.pg_attribute "
                    "WHERE attrelid = pg_catalog.to_regclass('app.test_environment_marker') "
                    "AND attname = 'marker' AND attnum > 0 AND NOT attisdropped)"
                )
            ).scalar_one()
            if not has_marker_col:
                raise RuntimeError("Expected column 'marker' missing on app.test_environment_marker.")
            markers = list(
                conn.execute(
                    text("SELECT marker FROM app.test_environment_marker ORDER BY marker")
                ).scalars().all()
            )
            if markers != [EXPECTED_GRIEVANCE_MARKER]:
                raise RuntimeError("Server-side grievance test marker verification failed.")
    except BaseException:
        engine.dispose()
        raise

    return BootstrapGrievanceDatabase(url=normalized, engine=engine)


def provision_isolated_grievance_database(
    bootstrap: BootstrapGrievanceDatabase,
    *,
    apply_migration_006: bool = True,
) -> IsolatedGrievanceDatabase:
    child_name = f"nyay_grievance_session_{uuid.uuid4().hex[:14]}"
    ownership_token = uuid.uuid4().hex

    with bootstrap.engine.connect().execution_options(
        isolation_level="AUTOCOMMIT"
    ) as conn:
        exists = conn.execute(
            text("SELECT 1 FROM pg_database WHERE datname = :name"),
            {"name": child_name},
        ).scalar_one_or_none()
        if exists is not None:
            raise RuntimeError("Generated isolated grievance database name already exists.")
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
        init_sql = INIT_GRIEVANCE_SQL_PATH.read_text(encoding="utf-8")
        migration_004_sql = MIGRATION_004_PATH.read_text(encoding="utf-8")
        with child_engine.connect().execution_options(
            isolation_level="AUTOCOMMIT",
            no_parameters=True,
        ) as conn:
            conn.exec_driver_sql(init_sql)
            conn.exec_driver_sql(migration_004_sql)
            if apply_migration_006:
                migration_006_sql = MIGRATION_006_PATH.read_text(encoding="utf-8")
                conn.exec_driver_sql(migration_006_sql)
            conn.exec_driver_sql(
                "CREATE TABLE app.grievance_session_ownership (ownership_token text PRIMARY KEY);"
            )
        with child_engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO app.grievance_session_ownership(ownership_token) "
                    "VALUES (:token)"
                ),
                {"token": ownership_token},
            )
    except BaseException:
        child_engine.dispose()
        raise

    return IsolatedGrievanceDatabase(
        database_name=child_name,
        database_oid=database_oid,
        ownership_token=ownership_token,
        url=child_url,
        engine=child_engine,
    )


def cleanup_isolated_grievance_database(
    bootstrap: BootstrapGrievanceDatabase,
    isolated: IsolatedGrievanceDatabase,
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
                    "SELECT ownership_token FROM app.grievance_session_ownership "
                    "WHERE ownership_token = :token"
                ),
                {"token": isolated.ownership_token},
            ).scalar_one_or_none()
            if (
                current_db != isolated.database_name
                or int(current_oid) != isolated.database_oid
                or token != isolated.ownership_token
            ):
                raise RuntimeError("Isolated grievance database ownership verification failed.")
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


def capture_grievance_db_fingerprint(engine: Engine) -> dict[str, object]:
    """Capture aggregate counts without returning any PII or sensitive content."""
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        db_name = conn.execute(text("SELECT current_database()")).scalar_one()
        counts = conn.execute(
            text(
                """
                SELECT
                    (SELECT count(*) FROM auth.users) AS auth_users,
                    CASE WHEN to_regclass('app.profiles') IS NOT NULL
                         THEN (SELECT count(*) FROM app.profiles) ELSE 0 END AS profiles,
                    CASE WHEN to_regclass('app.department_memberships') IS NOT NULL
                         THEN (SELECT count(*) FROM app.department_memberships) ELSE 0 END AS department_memberships,
                    (SELECT count(*) FROM app.department_directory) AS department_directory,
                    (SELECT count(*) FROM app.grievance_category_master) AS grievance_category_master,
                    (SELECT count(*) FROM app.mock_grievance_history) AS mock_grievance_history,
                    (SELECT count(*) FROM app.talukas) AS talukas,
                    CASE WHEN to_regclass('app.grievances') IS NOT NULL
                         THEN (SELECT count(*) FROM app.grievances) ELSE -1 END AS grievances,
                    CASE WHEN to_regclass('app.grievance_events') IS NOT NULL
                         THEN (SELECT count(*) FROM app.grievance_events) ELSE -1 END AS grievance_events
                """
            )
        ).mappings().one()
        return {
            "database": str(db_name),
            "counts": {key: int(val) for key, val in counts.items()},
        }
