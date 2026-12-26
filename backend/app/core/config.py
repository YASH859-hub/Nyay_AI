from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ENV_FILE = Path(__file__).resolve().parents[2] / ".env"

SUPPORTED_JWT_ALGORITHMS = frozenset(
    {
        "ES256",
        "ES384",
        "ES512",
        "RS256",
        "RS384",
        "RS512",
        "PS256",
        "EdDSA",
    }
)
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def _validate_http_url(
    raw_value: str | None,
    *,
    field_name: str,
    allow_loopback_http: bool = True,
) -> str | None:
    if raw_value is None:
        return None
    value = raw_value.strip()
    if not value:
        raise ValueError(f"{field_name} must not be blank.")
    parts = urlsplit(value)
    if parts.username is not None or parts.password is not None:
        raise ValueError(f"{field_name} must not contain embedded credentials.")
    if parts.query or parts.fragment:
        raise ValueError(f"{field_name} must not contain query strings or fragments.")
    if not parts.scheme or not parts.netloc or not parts.hostname:
        raise ValueError(f"{field_name} must be a valid absolute URL.")
    scheme = parts.scheme.casefold()
    hostname = parts.hostname.casefold()
    if scheme == "https":
        pass
    elif scheme == "http" and allow_loopback_http and hostname in _LOOPBACK_HOSTS:
        pass
    else:
        raise ValueError(f"{field_name} must use HTTPS.")
    normalized_path = parts.path.rstrip("/")
    return f"{scheme}://{parts.netloc}{normalized_path}"


class Settings(BaseSettings):
    app_name: str = "Nyay Saathi"
    app_env: str = "development"
    debug: bool = False

    database_url: SecretStr | None = Field(default=None, repr=False)
    database_pool_size: int = Field(default=2, gt=0)
    database_max_overflow: int = Field(default=1, ge=0)
    database_pool_timeout: int = Field(default=10, gt=0)
    database_connect_timeout: int = Field(default=10, gt=0)
    database_pool_recycle: int = Field(default=1800, gt=0)

    supabase_url: str | None = Field(default=None, repr=False)
    supabase_publishable_key: SecretStr | None = Field(default=None, repr=False)
    supabase_secret_key: SecretStr | None = Field(default=None, repr=False)

    supabase_auth_verification_mode: Literal["jwks", "remote_get_user"] = "jwks"
    supabase_jwt_issuer: str | None = Field(default=None, repr=False)
    supabase_jwt_audience: str = "authenticated"
    supabase_jwks_url: str | None = Field(default=None, repr=False)
    supabase_jwt_allowed_algorithms: list[str] = Field(
        default_factory=lambda: ["ES256", "RS256"]
    )
    supabase_jwks_cache_ttl_seconds: int = Field(default=300, ge=30, le=3600)
    supabase_jwks_timeout_seconds: float = Field(default=5.0, gt=0.0, le=15.0)
    supabase_jwt_leeway_seconds: int = Field(default=30, ge=0, le=120)
    supabase_jwks_max_bytes: int = Field(default=65536, ge=1024, le=1048576)
    supabase_jwks_refresh_cooldown_seconds: float = Field(
        default=10.0,
        ge=1.0,
        le=300.0,
    )
    supabase_jwt_max_iat_future_skew_seconds: int = Field(
        default=60,
        ge=0,
        le=300,
    )

    cors_allowed_origins: list[str] = Field(
        default_factory=lambda: [
            "http://localhost:5173",
            "http://127.0.0.1:5173",
        ]
    )

    llm_provider: Literal["disabled", "ollama"] = "ollama"
    ollama_base_url: str = Field(default="http://127.0.0.1:11434", repr=False)
    ollama_model: str = "qwen3:8b"
    ollama_timeout_seconds: float = Field(default=30.0, gt=0.0, le=120.0)
    sarvam_api_key: SecretStr | None = Field(default=None, repr=False)
    embedding_model_version: str = Field(
        default="d128750597153bb5987e10b1c3493a34e5a4502a"
    )
    ai_incident_days_window: int = Field(default=14, ge=1, le=90)
    ai_checkpoint_pool_max_size: int = Field(default=2, ge=1, le=10)
    ai_checkpoint_pool_timeout_seconds: float = Field(default=10.0, gt=0.0, le=30.0)

    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    @field_validator("supabase_url")
    @classmethod
    def validate_supabase_url(cls, value: str | None) -> str | None:
        normalized = _validate_http_url(
            value,
            field_name="SUPABASE_URL",
            allow_loopback_http=True,
        )
        if normalized is not None:
            parts = urlsplit(normalized)
            if parts.path:
                raise ValueError("SUPABASE_URL must be an origin URL without a path.")
        return normalized

    @field_validator("supabase_jwt_issuer")
    @classmethod
    def validate_supabase_jwt_issuer(cls, value: str | None) -> str | None:
        return _validate_http_url(
            value,
            field_name="SUPABASE_JWT_ISSUER",
            allow_loopback_http=True,
        )

    @field_validator("supabase_jwks_url")
    @classmethod
    def validate_supabase_jwks_url(cls, value: str | None) -> str | None:
        return _validate_http_url(
            value,
            field_name="SUPABASE_JWKS_URL",
            allow_loopback_http=True,
        )

    @field_validator("supabase_jwt_audience")
    @classmethod
    def validate_supabase_jwt_audience(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("SUPABASE_JWT_AUDIENCE must not be blank.")
        return cleaned

    @field_validator("supabase_jwt_allowed_algorithms")
    @classmethod
    def validate_allowed_algorithms(cls, algorithms: list[str]) -> list[str]:
        cleaned: list[str] = []
        for raw_alg in algorithms:
            if not isinstance(raw_alg, str) or not raw_alg.strip():
                raise ValueError("JWT algorithm entries must be nonblank strings.")
            normalized = raw_alg.strip()
            if normalized not in SUPPORTED_JWT_ALGORITHMS:
                raise ValueError(
                    "Only asymmetric JWT algorithms "
                    f"{sorted(SUPPORTED_JWT_ALGORITHMS)} are supported."
                )
            if normalized not in cleaned:
                cleaned.append(normalized)
        if not cleaned:
            raise ValueError("SUPABASE_JWT_ALLOWED_ALGORITHMS must not be empty.")
        return cleaned

    @field_validator("cors_allowed_origins")
    @classmethod
    def validate_cors_origins(cls, origins: list[str]) -> list[str]:
        cleaned: list[str] = []
        for origin in origins:
            if not isinstance(origin, str) or not origin.strip():
                raise ValueError("CORS origins must be nonblank strings.")
            value = origin.strip()
            if value == "*" or "://" not in value:
                raise ValueError("CORS origins must be explicit HTTP(S) origins.")
            scheme, _, rest = value.partition("://")
            if scheme not in {"http", "https"} or not rest or "/" in rest:
                raise ValueError("CORS origins must not include paths.")
            if value not in cleaned:
                cleaned.append(value)
        if not cleaned:
            raise ValueError("CORS_ALLOWED_ORIGINS must not be empty.")
        return cleaned

    @field_validator("ollama_base_url")
    @classmethod
    def validate_ollama_base_url(cls, value: str) -> str:
        normalized = _validate_http_url(
            value,
            field_name="OLLAMA_BASE_URL",
            allow_loopback_http=True,
        )
        if normalized is None:
            raise ValueError("OLLAMA_BASE_URL must not be blank.")
        return normalized

    @field_validator("ollama_model")
    @classmethod
    def validate_ollama_model(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("OLLAMA_MODEL must not be blank.")
        return cleaned

    @model_validator(mode="after")
    def validate_environment_constraints(self):
        is_prod = self.app_env.strip().casefold() in {"production", "prod"}
        if is_prod:
            forbidden = {
                "http://localhost:5173",
                "http://127.0.0.1:5173",
            }
            if forbidden.intersection(self.cors_allowed_origins):
                raise ValueError(
                    "Local development origins are not allowed in production."
                )
            for field_name, url_value in (
                ("SUPABASE_URL", self.supabase_url),
                ("SUPABASE_JWT_ISSUER", self.supabase_jwt_issuer),
                ("SUPABASE_JWKS_URL", self.supabase_jwks_url),
            ):
                if url_value is not None and not url_value.startswith("https://"):
                    raise ValueError(f"{field_name} must use HTTPS in production.")
        return self

    @property
    def resolved_supabase_jwt_issuer(self) -> str | None:
        if self.supabase_jwt_issuer is not None:
            return self.supabase_jwt_issuer
        if self.supabase_url is not None:
            return f"{self.supabase_url}/auth/v1"
        return None

    @property
    def resolved_supabase_jwks_url(self) -> str | None:
        if self.supabase_jwks_url is not None:
            return self.supabase_jwks_url
        if self.supabase_url is not None:
            return f"{self.supabase_url}/auth/v1/.well-known/jwks.json"
        return None


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
