from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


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
    cors_allowed_origins: list[str] = Field(
        default_factory=lambda: [
            "http://localhost:5173",
            "http://127.0.0.1:5173",
        ]
    )

    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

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

    @model_validator(mode="after")
    def validate_production_cors(self):
        if self.app_env.strip().casefold() in {"production", "prod"}:
            forbidden = {
                "http://localhost:5173",
                "http://127.0.0.1:5173",
            }
            if forbidden.intersection(self.cors_allowed_origins):
                raise ValueError(
                    "Local development origins are not allowed in production."
                )
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
