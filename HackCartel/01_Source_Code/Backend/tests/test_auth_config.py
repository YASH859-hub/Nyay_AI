from pydantic import SecretStr, ValidationError
import pytest

from backend.app.core.config import Settings


def test_supabase_auth_settings_defaults_without_credentials(monkeypatch):
    for key in (
        "SUPABASE_URL",
        "SUPABASE_JWT_ISSUER",
        "SUPABASE_JWT_AUDIENCE",
        "SUPABASE_JWKS_URL",
        "SUPABASE_JWT_ALLOWED_ALGORITHMS",
        "SUPABASE_JWKS_CACHE_TTL_SECONDS",
        "SUPABASE_JWKS_TIMEOUT_SECONDS",
        "SUPABASE_JWT_LEEWAY_SECONDS",
        "SUPABASE_AUTH_VERIFICATION_MODE",
    ):
        monkeypatch.delenv(key, raising=False)

    settings = Settings(_env_file=None)
    assert settings.supabase_auth_verification_mode == "jwks"
    assert settings.supabase_jwt_audience == "authenticated"
    assert settings.supabase_jwt_allowed_algorithms == ["ES256", "RS256"]
    assert settings.supabase_jwks_cache_ttl_seconds == 300
    assert settings.supabase_jwks_timeout_seconds == 5.0
    assert settings.supabase_jwt_leeway_seconds == 30
    assert settings.resolved_supabase_jwt_issuer is None
    assert settings.resolved_supabase_jwks_url is None


def test_supabase_auth_urls_derive_issuer_and_jwks():
    settings = Settings(
        _env_file=None,
        supabase_url="https://synthetic-project.supabase.co/",
    )
    assert settings.supabase_url == "https://synthetic-project.supabase.co"
    assert (
        settings.resolved_supabase_jwt_issuer
        == "https://synthetic-project.supabase.co/auth/v1"
    )
    assert (
        settings.resolved_supabase_jwks_url
        == "https://synthetic-project.supabase.co/auth/v1/.well-known/jwks.json"
    )


@pytest.mark.parametrize(
    "kwargs",
    [
        {"supabase_url": "http://remote.supabase.co"},
        {"supabase_url": "https://user:pass@synthetic.supabase.co"},
        {"supabase_url": "https://synthetic.supabase.co/auth/v1"},
        {"supabase_url": "https://synthetic.supabase.co?foo=bar"},
        {"supabase_url": "https://synthetic.supabase.co#frag"},
        {"supabase_jwt_issuer": "http://remote.supabase.co/auth/v1"},
        {"supabase_jwt_issuer": "https://user@remote.supabase.co/auth/v1"},
        {"supabase_jwt_issuer": "https://remote.supabase.co/auth/v1?x=1"},
        {"supabase_jwks_url": "http://remote.supabase.co/jwks.json"},
        {"supabase_jwks_url": "https://remote.supabase.co/jwks.json#k"},
        {"supabase_jwt_audience": "   "},
        {"supabase_jwt_allowed_algorithms": []},
        {"supabase_jwt_allowed_algorithms": ["none"]},
        {"supabase_jwt_allowed_algorithms": ["HS256"]},
        {"supabase_jwt_allowed_algorithms": ["ES256", "HS256"]},
        {"supabase_jwks_cache_ttl_seconds": 5},
        {"supabase_jwks_cache_ttl_seconds": 99999},
        {"supabase_jwks_timeout_seconds": 0},
        {"supabase_jwks_timeout_seconds": 60.0},
        {"supabase_jwt_leeway_seconds": -1},
        {"supabase_jwt_leeway_seconds": 999},
    ],
)
def test_invalid_supabase_auth_configuration_rejected(kwargs):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **kwargs)


def test_production_requires_https_even_for_loopback_supabase_urls():
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            app_env="production",
            cors_allowed_origins=["https://nyaysaathi.example"],
            supabase_url="http://127.0.0.1:54321",
        )


def test_auth_urls_and_keys_redacted_in_repr():
    settings = Settings(
        _env_file=None,
        supabase_url="https://secret-ref.supabase.co",
        supabase_jwt_issuer="https://secret-ref.supabase.co/auth/v1",
        supabase_jwks_url="https://secret-ref.supabase.co/auth/v1/.well-known/jwks.json",
        supabase_publishable_key=SecretStr("sb_publishable_synthetic"),
        supabase_secret_key=SecretStr("sb_secret_synthetic"),
    )
    rendered = repr(settings)
    for sensitive in (
        "secret-ref",
        "sb_publishable_synthetic",
        "sb_secret_synthetic",
    ):
        assert sensitive not in rendered
