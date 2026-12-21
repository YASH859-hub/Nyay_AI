import pytest
from pydantic import SecretStr

from backend.app.core.config import Settings
from backend.app.core.exceptions import InvalidDatabaseUrlError
from backend.app.database import connection, session
from backend.app.database.connection import normalize_database_url


def test_normalizes_postgres_url_and_preserves_encoded_credentials():
    url = normalize_database_url(
        "postgresql://postgres%2Eproject:pa%40ss%3Aword@localhost:5432/sample?application_name=tests"
    )
    assert url.drivername == "postgresql+psycopg"
    assert url.username == "postgres.project"
    assert url.password == "pa@ss:word"
    assert url.host == "localhost"
    assert url.port == 5432
    assert url.query["application_name"] == "tests"


def test_normalizes_supabase_session_pooler_url():
    url = normalize_database_url(
        "postgresql://postgres.project-ref:encoded%40password@aws-0-region.pooler.supabase.com:5432/postgres"
    )
    assert url.drivername == "postgresql+psycopg"
    assert url.username == "postgres.project-ref"
    assert url.host == "aws-0-region.pooler.supabase.com"
    assert url.port == 5432
    assert url.query["sslmode"] == "require"


def test_remote_ssl_mode_and_configured_ca():
    required = normalize_database_url("postgresql://user:pass@db.example.com/db")
    verified = normalize_database_url(
        "postgresql://user:pass@db.example.com/db?sslrootcert=%2Ftrusted%2Fca.pem"
    )
    assert required.query["sslmode"] == "require"
    assert verified.query["sslmode"] == "verify-full"

    with pytest.raises(InvalidDatabaseUrlError, match="must use sslmode=require"):
        normalize_database_url(
            "postgresql://user:pass@db.example.com/db?sslmode=disable"
        )
    with pytest.raises(InvalidDatabaseUrlError, match="must use sslmode=require"):
        normalize_database_url(
            "postgresql://user:pass@db.example.com/db?sslmode=unknown"
        )


@pytest.mark.parametrize("value", ["not-a-url", "sqlite:///local.db", "mysql://db/test"])
def test_rejects_invalid_or_unsupported_urls(value):
    with pytest.raises(InvalidDatabaseUrlError):
        normalize_database_url(value)


def test_engine_is_reused_and_disposed():
    settings = Settings(
        _env_file=None,
        database_url=SecretStr("postgresql://test:secret@localhost/test"),
    )
    connection.dispose_engine()
    first = connection.get_engine(settings)
    assert connection.get_engine(settings) is first
    connection.dispose_engine()
    second = connection.get_engine(settings)
    assert second is not first
    connection.dispose_engine()


def test_session_factory_is_reused_and_bound_to_process_engine():
    settings = Settings(
        _env_file=None,
        database_url=SecretStr("postgresql://test:secret@localhost/test"),
    )
    connection.dispose_engine()
    try:
        factory = session.get_session_factory(settings)
        assert session.get_session_factory(settings) is factory
        assert factory.kw["bind"] is connection.get_engine(settings)
    finally:
        connection.dispose_engine()


def test_session_dependency_rolls_back_and_closes(monkeypatch):
    class FakeSession:
        rolled_back = False
        closed = False

        def rollback(self):
            self.rolled_back = True

        def close(self):
            self.closed = True

    fake = FakeSession()
    monkeypatch.setattr(session, "get_session_factory", lambda: lambda: fake)
    dependency = session.get_db()
    assert next(dependency) is fake
    with pytest.raises(RuntimeError, match="synthetic failure"):
        dependency.throw(RuntimeError("synthetic failure"))
    assert fake.rolled_back
    assert fake.closed


def test_session_dependency_closes_without_auto_commit(monkeypatch):
    class FakeSession:
        closed = False

        def close(self):
            self.closed = True

    fake = FakeSession()
    monkeypatch.setattr(session, "get_session_factory", lambda: lambda: fake)
    dependency = session.get_db()
    assert next(dependency) is fake
    with pytest.raises(StopIteration):
        next(dependency)
    assert fake.closed
