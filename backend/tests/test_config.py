from pathlib import Path

from pydantic import SecretStr, ValidationError
import pytest

from backend.app.core.config import ENV_FILE, Settings
from backend.app.core.exceptions import DatabaseNotConfiguredError
from backend.app.database import connection


def test_defaults_and_numeric_settings(monkeypatch):
    for key in (
        "APP_NAME", "APP_ENV", "DEBUG", "DATABASE_URL", "DATABASE_POOL_SIZE",
        "DATABASE_MAX_OVERFLOW", "DATABASE_POOL_TIMEOUT", "DATABASE_CONNECT_TIMEOUT",
        "DATABASE_POOL_RECYCLE", "SUPABASE_URL", "SUPABASE_PUBLISHABLE_KEY",
        "SUPABASE_SECRET_KEY",
    ):
        monkeypatch.delenv(key, raising=False)

    settings = Settings(_env_file=None)
    assert settings.app_name == "Nyay Saathi"
    assert settings.app_env == "development"
    assert settings.debug is False
    assert settings.database_pool_size == 2
    assert settings.database_max_overflow == 1
    assert settings.database_pool_timeout == 10
    assert settings.database_connect_timeout == 10
    assert settings.database_pool_recycle == 1800


def test_env_file_location_is_backend_relative():
    assert ENV_FILE == Path(__file__).resolve().parents[1] / ".env"


def test_operating_system_environment_overrides_env_file(tmp_path, monkeypatch):
    env_file = tmp_path / "settings.env"
    env_file.write_text("APP_NAME=from-file\n", encoding="utf-8")
    monkeypatch.setenv("APP_NAME", "from-process")

    assert Settings(_env_file=env_file).app_name == "from-process"


def test_numeric_settings_are_validated(monkeypatch):
    monkeypatch.setenv("DATABASE_POOL_SIZE", "0")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_secrets_are_redacted_from_settings_repr():
    settings = Settings(
        _env_file=None,
        database_url=SecretStr("postgresql://synthetic:secret@localhost/db"),
        supabase_publishable_key=SecretStr("publishable-placeholder"),
        supabase_secret_key=SecretStr("secret-placeholder"),
        supabase_url="https://synthetic-project.supabase.co",
    )
    output = repr(settings)
    for sensitive in ("secret", "publishable-placeholder", "synthetic-project"):
        assert sensitive not in output


def test_missing_database_url_fails_explicitly(monkeypatch):
    for key in (
        "DATABASE_URL",
        "SUPABASE_DATABASE_URL",
        "POSTGRES_URL",
        "POSTGRESQL_URL",
    ):
        monkeypatch.delenv(key, raising=False)
    settings = Settings(_env_file=None)
    connection.dispose_engine()
    try:
        with pytest.raises(DatabaseNotConfiguredError, match="DATABASE_URL is not configured"):
            connection.get_engine(settings)
    finally:
        connection.dispose_engine()


def test_cors_origins_are_json_configurable(monkeypatch):
    monkeypatch.setenv(
        "CORS_ALLOWED_ORIGINS",
        '["https://frontend.example.invalid"]',
    )
    settings = Settings(_env_file=None)
    assert settings.cors_allowed_origins == [
        "https://frontend.example.invalid"
    ]


def test_production_rejects_localhost_cors(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv(
        "CORS_ALLOWED_ORIGINS",
        '["http://localhost:5173"]',
    )
    with pytest.raises(ValidationError):
        Settings(_env_file=None)
