import ipaddress
from threading import RLock
from typing import cast

from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine, URL, make_url
from sqlalchemy.exc import ArgumentError

from ..core.config import Settings, get_settings
from ..core.exceptions import DatabaseNotConfiguredError, InvalidDatabaseUrlError

_engine: Engine | None = None
_lock = RLock()


def _is_local_host(host: str | None) -> bool:
    if not host or host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def normalize_database_url(database_url: str | SecretStr) -> URL:
    raw_url = database_url.get_secret_value() if isinstance(database_url, SecretStr) else database_url
    try:
        url = make_url(raw_url)
    except (ArgumentError, TypeError, ValueError):
        raise InvalidDatabaseUrlError(
            "DATABASE_URL must be a valid PostgreSQL connection URL."
        ) from None

    if url.drivername in ("postgres", "postgresql"):
        url = url.set(drivername="postgresql+psycopg")
    elif url.drivername != "postgresql+psycopg":
        raise InvalidDatabaseUrlError(
            "DATABASE_URL must use PostgreSQL with the Psycopg 3 driver."
        )

    if not _is_local_host(url.host):
        query = dict(url.query)
        sslmode = query.get("sslmode")
        if isinstance(sslmode, tuple):
            raise InvalidDatabaseUrlError("DATABASE_URL contains an invalid SSL mode.")
        if sslmode is None:
            query["sslmode"] = "verify-full" if query.get("sslrootcert") else "require"
        elif sslmode.lower() not in ("require", "verify-ca", "verify-full"):
            raise InvalidDatabaseUrlError(
                "Remote PostgreSQL connections must use sslmode=require or stronger."
            )
        url = url.set(query=query)
    return url


def get_engine(settings: Settings | None = None) -> Engine:
    """Return the process-wide engine, creating it only when first requested."""
    global _engine
    with _lock:
        if _engine is not None:
            return _engine

        config = settings or get_settings()
        if config.database_url is None or not config.database_url.get_secret_value().strip():
            raise DatabaseNotConfiguredError(
                "DATABASE_URL is not configured. Set it in backend/.env or the process environment."
            )

        url = normalize_database_url(config.database_url)
        try:
            _engine = create_engine(
                url,
                connect_args={"connect_timeout": config.database_connect_timeout},
                echo=False,
                hide_parameters=True,
                pool_pre_ping=True,
                pool_recycle=config.database_pool_recycle,
                pool_size=config.database_pool_size,
                max_overflow=config.database_max_overflow,
                pool_timeout=config.database_pool_timeout,
            )
        except (ArgumentError, TypeError, ValueError):
            raise InvalidDatabaseUrlError(
                "DATABASE_URL could not be used to configure a PostgreSQL connection."
            ) from None
        return cast(Engine, _engine)


def dispose_engine() -> None:
    """Dispose of the process-wide engine without creating a new connection."""
    global _engine
    with _lock:
        if _engine is not None:
            _engine.dispose()
            _engine = None

    from .session import clear_session_factory

    clear_session_factory()
