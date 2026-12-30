import os
import re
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
_PRIVATE_SERVICE_HOSTS = frozenset({"n8n", "backend", "notification-simulator"})
_SUPPORTED_NOTIFICATION_CHANNELS = frozenset({"email", "sms", "whatsapp"})
_EVIDENCE_BUCKET_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$")


def _validate_n8n_base_url(raw_value: str) -> str:
    value = raw_value.strip()
    if not value:
        raise ValueError("N8N_BASE_URL must not be blank.")
    parts = urlsplit(value)
    if parts.username is not None or parts.password is not None:
        raise ValueError("N8N_BASE_URL must not contain embedded credentials.")
    if parts.query or parts.fragment:
        raise ValueError("N8N_BASE_URL must not contain query strings or fragments.")
    if not parts.scheme or not parts.netloc or not parts.hostname:
        raise ValueError("N8N_BASE_URL must be a valid absolute URL.")
    scheme = parts.scheme.casefold()
    hostname = parts.hostname.casefold()
    is_private_or_loopback = (
        hostname in _LOOPBACK_HOSTS
        or hostname in _PRIVATE_SERVICE_HOSTS
        or "." not in hostname
        or hostname.endswith(".local")
        or hostname.endswith(".internal")
    )
    if scheme == "https":
        pass
    elif scheme == "http" and is_private_or_loopback:
        pass
    else:
        raise ValueError("N8N_BASE_URL must use HTTPS for non-local hosts.")
    normalized_path = parts.path.rstrip("/")
    return f"{scheme}://{parts.netloc}{normalized_path}"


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

    llm_provider: Literal["disabled", "ollama", "gemini"] = "ollama"
    ollama_base_url: str = Field(default="http://127.0.0.1:11434", repr=False)
    ollama_model: str = "qwen3:8b"
    ollama_timeout_seconds: float = Field(default=30.0, gt=0.0, le=120.0)
    gemini_api_key: SecretStr | None = Field(default=None, repr=False)
    gemini_model: str = "gemini-2.5-flash"
    gemini_base_url: str = Field(
        default="https://generativelanguage.googleapis.com",
        repr=False,
    )
    gemini_timeout_seconds: float = Field(default=20.0, gt=0.0, le=120.0)
    gemini_thinking_budget: int | None = Field(default=0, ge=0, le=24576)
    sarvam_api_key: SecretStr | None = Field(default=None, repr=False)
    embedding_provider: Literal["local", "huggingface", "disabled"] = "local"
    embedding_model_version: str = Field(
        default="d128750597153bb5987e10b1c3493a34e5a4502a"
    )
    huggingface_api_token: SecretStr | None = Field(default=None, repr=False)
    huggingface_embedding_base_url: str = Field(
        default="https://router.huggingface.co/hf-inference/models/intfloat/multilingual-e5-base/pipeline/feature-extraction",
        repr=False,
    )
    huggingface_embedding_timeout_seconds: float = Field(default=15.0, gt=0.0, le=60.0)
    ai_incident_days_window: int = Field(default=14, ge=1, le=90)
    ai_checkpoint_pool_max_size: int = Field(default=2, ge=1, le=10)
    ai_checkpoint_pool_timeout_seconds: float = Field(default=10.0, gt=0.0, le=30.0)
    ai_audit_enabled: bool = False
    langfuse_enabled: bool = False
    langfuse_public_key: SecretStr | None = Field(default=None, repr=False)
    langfuse_secret_key: SecretStr | None = Field(default=None, repr=False)
    langfuse_base_url: str | None = Field(default=None, repr=False)
    langfuse_environment: str = "development"
    langfuse_sample_rate: float = Field(default=1.0, ge=0.0, le=1.0)
    langfuse_timeout_seconds: float = Field(default=5.0, gt=0.0, le=30.0)
    langfuse_flush_at: int = Field(default=20, ge=1, le=200)
    langfuse_flush_interval_seconds: float = Field(default=2.0, gt=0.0, le=30.0)

    notifications_enabled: bool = False
    notification_dispatcher_enabled: bool = False
    sla_monitor_enabled: bool = False
    n8n_base_url: str = Field(default="http://n8n:5678", repr=False)
    n8n_event_secret: SecretStr | None = Field(default=None, repr=False)
    n8n_callback_secret: SecretStr | None = Field(default=None, repr=False)
    n8n_webhook_header_name: str = "X-Nyay-Webhook-Key"
    n8n_webhook_header_value: SecretStr | None = Field(default=None, repr=False)
    n8n_citizen_webhook_header_value: SecretStr | None = Field(default=None, repr=False)
    n8n_supervisor_webhook_header_value: SecretStr | None = Field(default=None, repr=False)
    n8n_department_webhook_header_value: SecretStr | None = Field(default=None, repr=False)
    notification_channels: list[str] = Field(
        default_factory=lambda: ["email", "sms", "whatsapp"]
    )
    notification_batch_size: int = Field(default=20, ge=1, le=200)
    notification_max_attempts: int = Field(default=5, ge=1, le=20)
    notification_http_timeout_seconds: float = Field(default=15.0, gt=0.0, le=60.0)
    notification_retry_base_seconds: int = Field(default=30, ge=1, le=3600)
    notification_retry_max_seconds: int = Field(default=1800, ge=1, le=86400)
    notification_callback_timeout_seconds: int = Field(default=60, ge=5, le=3600)
    notification_lease_seconds: int = Field(default=60, ge=10, le=3600)
    notification_callback_max_bytes: int = Field(default=16384, ge=1024, le=65536)
    sla_monitor_batch_size: int = Field(default=50, ge=1, le=500)
    sla_monitor_warning_hours: int = Field(default=24, ge=1, le=168)
    e03_escalation_department_id: str = Field(default="D020", min_length=1, max_length=64)

    e05_followup_enabled: bool = True
    e05_reminders_enabled: bool = True
    e05_first_reminder_hours: int = Field(default=24, ge=1, le=720)
    e05_second_reminder_hours: int = Field(default=48, ge=1, le=720)
    e05_final_reminder_hours: int = Field(default=72, ge=1, le=720)
    e05_max_reminders: int = Field(default=3, ge=0, le=20)
    e05_monitor_batch_size: int = Field(default=50, ge=1, le=500)
    e05_human_review_after_hours: int = Field(default=96, ge=1, le=1440)

    e05_followup_enabled: bool = True
    e05_reminders_enabled: bool = True
    e05_first_reminder_hours: int = Field(default=24, ge=1, le=720)
    e05_second_reminder_hours: int = Field(default=48, ge=1, le=720)
    e05_final_reminder_hours: int = Field(default=72, ge=1, le=720)
    e05_max_reminders: int = Field(default=3, ge=0, le=20)
    e05_monitor_batch_size: int = Field(default=50, ge=1, le=500)
    e05_human_review_after_hours: int = Field(default=96, ge=1, le=1440)

    evidence_enabled: bool = False
    evidence_storage_provider: Literal["supabase"] = "supabase"
    evidence_storage_bucket: str = "grievance-evidence"
    evidence_max_file_bytes: int = Field(default=5242880, ge=65536, le=20971520)
    evidence_max_pixels: int = Field(default=20000000, ge=10000, le=50000000)
    evidence_max_dimension: int = Field(default=8192, ge=256, le=16384)
    evidence_max_citizen_images: int = Field(default=5, ge=1, le=20)
    evidence_max_additional_images: int = Field(default=5, ge=1, le=20)
    evidence_max_resolution_images: int = Field(default=5, ge=1, le=20)
    evidence_max_dispute_images: int = Field(default=3, ge=1, le=10)
    evidence_max_reopen_images: int = Field(default=3, ge=1, le=10)
    evidence_normalized_max_edge: int = Field(default=2560, ge=480, le=8192)
    evidence_thumbnail_max_edge: int = Field(default=480, ge=120, le=1024)
    evidence_signed_url_ttl_seconds: int = Field(default=120, ge=15, le=900)
    evidence_pending_ttl_seconds: int = Field(default=1800, ge=60, le=86400)
    evidence_processing_lease_seconds: int = Field(default=120, ge=15, le=900)
    evidence_ready_retention_seconds: int = Field(default=86400, ge=60, le=2592000)
    evidence_storage_connect_timeout_seconds: float = Field(default=5.0, gt=0.0, le=30.0)
    evidence_storage_read_timeout_seconds: float = Field(default=20.0, gt=0.0, le=120.0)
    evidence_cleanup_batch_size: int = Field(default=50, ge=1, le=500)

    location_enabled: bool = False
    location_provider: Literal["disabled", "nominatim"] = "disabled"
    location_geocoding_base_url: str | None = Field(default=None, repr=False)
    location_geocoding_api_key: SecretStr | None = Field(default=None, repr=False)
    location_geocoding_user_agent: str | None = Field(default=None, repr=False)
    location_timeout_seconds: float = Field(default=5.0, gt=0.0, le=15.0)
    location_max_accuracy_meters: float = Field(default=1000.0, gt=0.0, le=50000.0)
    location_rate_limit_per_minute: int = Field(default=10, ge=1, le=120)
    location_provider_rate_limit_per_second: float = Field(default=1.0, gt=0.0, le=100.0)
    location_max_response_bytes: int = Field(default=65536, ge=1024, le=524288)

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

    @field_validator("gemini_model")
    @classmethod
    def validate_gemini_model(cls, value: str) -> str:
        cleaned = value.strip()
        if (
            not cleaned
            or len(cleaned) > 100
            or "/" in cleaned
            or "\\" in cleaned
            or any(ch.isspace() for ch in cleaned)
        ):
            raise ValueError(
                "GEMINI_MODEL must be a nonblank model identifier without whitespace or slashes."
            )
        return cleaned

    @field_validator("gemini_base_url")
    @classmethod
    def validate_gemini_base_url(cls, value: str) -> str:
        normalized = _validate_http_url(
            value,
            field_name="GEMINI_BASE_URL",
            allow_loopback_http=True,
        )
        if normalized is None:
            raise ValueError("GEMINI_BASE_URL must not be blank.")
        return normalized

    @field_validator("huggingface_embedding_base_url")
    @classmethod
    def validate_huggingface_embedding_base_url(cls, value: str) -> str:
        normalized = _validate_http_url(
            value,
            field_name="HUGGINGFACE_EMBEDDING_BASE_URL",
            allow_loopback_http=True,
        )
        if normalized is None:
            raise ValueError("HUGGINGFACE_EMBEDDING_BASE_URL must not be blank.")
        return normalized

    @field_validator("n8n_base_url")
    @classmethod
    def validate_n8n_base_url(cls, value: str) -> str:
        return _validate_n8n_base_url(value)

    @field_validator("n8n_webhook_header_name")
    @classmethod
    def validate_n8n_header_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned or any(ch.isspace() for ch in cleaned):
            raise ValueError("N8N_WEBHOOK_HEADER_NAME must be a valid HTTP header name.")
        return cleaned

    @field_validator("notification_channels")
    @classmethod
    def validate_notification_channels(cls, channels: list[str]) -> list[str]:
        cleaned: list[str] = []
        for raw_ch in channels:
            if not isinstance(raw_ch, str) or not raw_ch.strip():
                raise ValueError("Notification channel entries must be nonblank strings.")
            norm = raw_ch.strip().casefold()
            if norm not in _SUPPORTED_NOTIFICATION_CHANNELS:
                raise ValueError(
                    f"Unsupported notification channel {raw_ch!r}; allowed: {sorted(_SUPPORTED_NOTIFICATION_CHANNELS)}."
                )
            if norm not in cleaned:
                cleaned.append(norm)
        if not cleaned:
            raise ValueError("NOTIFICATION_CHANNELS must not be empty.")
        return cleaned

    @field_validator("langfuse_base_url")
    @classmethod
    def validate_langfuse_base_url(cls, value: str | None) -> str | None:
        return _validate_http_url(
            value,
            field_name="LANGFUSE_BASE_URL",
            allow_loopback_http=True,
        )

    @field_validator("langfuse_environment")
    @classmethod
    def validate_langfuse_environment(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned or len(cleaned) > 64 or any(ch.isspace() for ch in cleaned):
            raise ValueError(
                "LANGFUSE_ENVIRONMENT must be a nonblank identifier (1-64 chars, no whitespace)."
            )
        return cleaned

    @field_validator("location_geocoding_base_url")
    @classmethod
    def validate_location_geocoding_base_url(cls, value: str | None) -> str | None:
        return _validate_http_url(
            value,
            field_name="LOCATION_GEOCODING_BASE_URL",
            allow_loopback_http=True,
        )

    @field_validator("location_geocoding_user_agent")
    @classmethod
    def validate_location_geocoding_user_agent(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned or len(cleaned) > 200 or "\r" in cleaned or "\n" in cleaned:
            raise ValueError(
                "LOCATION_GEOCODING_USER_AGENT must be a nonblank single-line string (1-200 chars)."
            )
        return cleaned

    @field_validator("evidence_storage_bucket")
    @classmethod
    def validate_evidence_storage_bucket(cls, value: str) -> str:
        cleaned = value.strip()
        if not _EVIDENCE_BUCKET_RE.fullmatch(cleaned):
            raise ValueError(
                "EVIDENCE_STORAGE_BUCKET must match lowercase bucket naming rules (3-63 chars)."
            )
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
                ("LANGFUSE_BASE_URL", self.langfuse_base_url),
                ("LOCATION_GEOCODING_BASE_URL", self.location_geocoding_base_url),
                ("GEMINI_BASE_URL", self.gemini_base_url),
                ("HUGGINGFACE_EMBEDDING_BASE_URL", self.huggingface_embedding_base_url),
            ):
                if url_value is not None and not url_value.startswith("https://"):
                    raise ValueError(f"{field_name} must use HTTPS in production.")
            n8n_parts = urlsplit(self.n8n_base_url)
            if n8n_parts.scheme == "http" and (
                n8n_parts.hostname or ""
            ).casefold() not in (_PRIVATE_SERVICE_HOSTS | _LOOPBACK_HOSTS):
                raise ValueError("N8N_BASE_URL must use HTTPS or internal service networking in production.")

        if self.notification_retry_max_seconds < self.notification_retry_base_seconds:
            raise ValueError("NOTIFICATION_RETRY_MAX_SECONDS must be >= NOTIFICATION_RETRY_BASE_SECONDS.")

        event_sec = self.n8n_event_secret.get_secret_value().strip() if self.n8n_event_secret else ""
        cb_sec = self.n8n_callback_secret.get_secret_value().strip() if self.n8n_callback_secret else ""
        if event_sec and cb_sec and event_sec == cb_sec:
            raise ValueError("N8N_EVENT_SECRET and N8N_CALLBACK_SECRET must be distinct.")
        if self.evidence_thumbnail_max_edge > self.evidence_normalized_max_edge:
            raise ValueError(
                "EVIDENCE_THUMBNAIL_MAX_EDGE must be <= EVIDENCE_NORMALIZED_MAX_EDGE."
            )
        if self.evidence_normalized_max_edge > self.evidence_max_dimension:
            raise ValueError(
                "EVIDENCE_NORMALIZED_MAX_EDGE must be <= EVIDENCE_MAX_DIMENSION."
            )
        return self

    def location_is_configured(self) -> bool:
        """Return True iff location resolution is enabled with required provider settings."""
        if not self.location_enabled or self.location_provider == "disabled":
            return False
        base_url = (self.location_geocoding_base_url or "").strip()
        if not base_url:
            return False
        if self.location_provider == "nominatim":
            ua = (self.location_geocoding_user_agent or "").strip()
            return bool(ua)
        return True

    def langfuse_is_configured(self) -> bool:
        """Return True iff Langfuse is enabled and has nonblank public/secret keys and base URL."""
        if not self.langfuse_enabled:
            return False
        pub = self.langfuse_public_key.get_secret_value().strip() if self.langfuse_public_key else ""
        sec = self.langfuse_secret_key.get_secret_value().strip() if self.langfuse_secret_key else ""
        url = (self.langfuse_base_url or "").strip()
        return bool(pub and sec and url)

    def require_evidence_storage_credentials(self) -> tuple[str, str, str]:
        """Return (supabase_url, secret_key, bucket) or fail closed with ValueError."""
        base_url = (self.supabase_url or "").strip()
        raw_secret = (
            self.supabase_secret_key.get_secret_value().strip()
            if self.supabase_secret_key is not None
            else ""
        )
        if not base_url or not raw_secret:
            raise ValueError(
                "SUPABASE_URL and SUPABASE_SECRET_KEY are required when evidence storage is active."
            )
        return base_url, raw_secret, self.evidence_storage_bucket

    def webhook_header_value_for_alias(self, alias: str) -> str | None:
        alias_overrides = {
            "citizen-demo": self.n8n_citizen_webhook_header_value,
            "supervisor-demo": self.n8n_supervisor_webhook_header_value,
            "department-demo": self.n8n_department_webhook_header_value,
        }
        specific = alias_overrides.get(alias)
        chosen = specific if specific is not None else self.n8n_webhook_header_value
        if chosen is None:
            return None
        val = chosen.get_secret_value().strip()
        return val or None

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
    if os.getenv("NYAY_IGNORE_ENV_FILE", "").strip().lower() in {"1", "true", "yes"}:
        return Settings(_env_file=None)
    return Settings()
