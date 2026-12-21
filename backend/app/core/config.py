from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr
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

    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
