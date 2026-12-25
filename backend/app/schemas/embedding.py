from __future__ import annotations

import datetime
import hashlib
import math
import re
import unicodedata
import uuid
from collections.abc import Sequence
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

DEFAULT_EMBEDDING_MODEL = "intfloat/multilingual-e5-base"
DEFAULT_EMBEDDING_DIMENSION = 768
DEFAULT_PREPROCESSING_VERSION = "v1"
PASSAGE_PREFIX = "passage: "
QUERY_PREFIX = "query: "
SUPPORTED_MODEL_DIMENSIONS: dict[str, int] = {
    DEFAULT_EMBEDDING_MODEL: DEFAULT_EMBEDDING_DIMENSION,
}
SUPPORTED_PREPROCESSING_VERSIONS: frozenset[str] = frozenset({
    DEFAULT_PREPROCESSING_VERSION,
})
VECTOR_NORM_TOLERANCE = 1e-3
DEFAULT_TOP_K = 5
MIN_TOP_K = 1
MAX_TOP_K = 20
MAX_EMBEDDING_BATCH_SIZE = 100

_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_WHITESPACE_RE = re.compile(r"\s+")
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?91[\s-]?)?[6-9]\d{9}(?!\d)")
_AADHAAR_RE = re.compile(r"(?<!\d)\d{4}[\s-]?\d{4}[\s-]?\d{4}(?!\d)")


def normalize_embedding_text(value: str) -> str:
    """Apply NFC Unicode and whitespace normalization while preserving Indic scripts."""
    if not isinstance(value, str):
        raise ValueError("Input text must be a string.")
    normalized = unicodedata.normalize("NFC", value)
    collapsed = _WHITESPACE_RE.sub(" ", normalized).strip()
    if not collapsed:
        raise ValueError("Input text must not be blank.")
    return collapsed


def sanitize_grievance_text(value: str) -> str:
    """Redact common personal contact identifiers deterministically before embedding."""
    cleaned = normalize_embedding_text(value)
    cleaned = _EMAIL_RE.sub("[REDACTED_EMAIL]", cleaned)
    cleaned = _AADHAAR_RE.sub("[REDACTED_ID]", cleaned)
    cleaned = _PHONE_RE.sub("[REDACTED_PHONE]", cleaned)
    return _WHITESPACE_RE.sub(" ", cleaned).strip()


def format_passage_input(
    sanitized_text: str,
    *,
    preprocessing_version: str = DEFAULT_PREPROCESSING_VERSION,
) -> str:
    """Format a sanitized historical complaint according to the E5 passage contract."""
    if preprocessing_version not in SUPPORTED_PREPROCESSING_VERSIONS:
        raise ValueError(f"Unsupported preprocessing_version: {preprocessing_version!r}.")
    return f"{PASSAGE_PREFIX}{normalize_embedding_text(sanitized_text)}"


def format_query_input(
    sanitized_text: str,
    *,
    preprocessing_version: str = DEFAULT_PREPROCESSING_VERSION,
) -> str:
    """Format a sanitized query complaint according to the E5 query contract."""
    if preprocessing_version not in SUPPORTED_PREPROCESSING_VERSIONS:
        raise ValueError(f"Unsupported preprocessing_version: {preprocessing_version!r}.")
    return f"{QUERY_PREFIX}{normalize_embedding_text(sanitized_text)}"


def build_canonical_passage(
    raw_text: str,
    *,
    sanitize: bool = True,
    preprocessing_version: str = DEFAULT_PREPROCESSING_VERSION,
) -> str:
    """Prepare canonical passage input from source text."""
    prepared = sanitize_grievance_text(raw_text) if sanitize else normalize_embedding_text(raw_text)
    return format_passage_input(prepared, preprocessing_version=preprocessing_version)


def compute_content_hash(canonical_passage: str) -> str:
    """Compute lowercase SHA-256 hex digest over the exact canonical passage string."""
    if not isinstance(canonical_passage, str) or not canonical_passage:
        raise ValueError("canonical_passage must be a non-empty string.")
    if not canonical_passage.startswith(PASSAGE_PREFIX):
        raise ValueError("canonical_passage must begin with the 'passage: ' prefix.")
    if len(canonical_passage) <= len(PASSAGE_PREFIX):
        raise ValueError("canonical_passage body must not be empty.")
    return hashlib.sha256(canonical_passage.encode("utf-8")).hexdigest()


def validate_embedding_vector(
    values: Any,
    *,
    expected_dimension: int = DEFAULT_EMBEDDING_DIMENSION,
    require_normalized: bool = True,
) -> tuple[float, ...]:
    """Validate dimensionality, finiteness, non-zero norm, and optional L2 normalization."""
    if (
        values is None
        or isinstance(values, (str, bytes, bytearray, dict))
        or not isinstance(values, Sequence)
    ):
        raise ValueError("Embedding vector must be a sequence of finite numbers.")

    if len(values) != expected_dimension:
        raise ValueError(
            f"Embedding vector must contain exactly {expected_dimension} dimensions."
        )

    floats: list[float] = []
    norm_sq = 0.0
    for item in values:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise ValueError("Embedding vector elements must be numeric values.")
        number = float(item)
        if not math.isfinite(number):
            raise ValueError("Embedding vector must contain only finite numbers.")
        floats.append(number)
        norm_sq += number * number

    norm = math.sqrt(norm_sq)
    if norm <= 0.0:
        raise ValueError("Embedding vector must have a non-zero Euclidean norm.")
    if require_normalized and abs(norm - 1.0) > VECTOR_NORM_TOLERANCE:
        raise ValueError(
            "Embedding vector must be L2-normalized within tolerance."
        )
    return tuple(floats)


def _validate_non_empty_token(value: str, field_name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string.")
    stripped = value.strip()
    if not stripped:
        raise ValueError(f"{field_name} must not be blank.")
    if _CONTROL_CHAR_RE.search(stripped):
        raise ValueError(f"{field_name} must not contain control characters.")
    return stripped


class EmbeddingContract(BaseModel):
    """Explicit embedding model, revision, preprocessing, and dimension contract."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    embedding_model: str = Field(default=DEFAULT_EMBEDDING_MODEL, min_length=1)
    model_version: str = Field(min_length=1, max_length=128)
    preprocessing_version: str = Field(
        default=DEFAULT_PREPROCESSING_VERSION,
        min_length=1,
    )
    embedding_dimension: int = Field(
        default=DEFAULT_EMBEDDING_DIMENSION,
        strict=True,
    )

    @field_validator("embedding_model")
    @classmethod
    def validate_model(cls, value: str) -> str:
        cleaned = _validate_non_empty_token(value, "embedding_model")
        if cleaned not in SUPPORTED_MODEL_DIMENSIONS:
            raise ValueError(f"Unsupported embedding_model: {cleaned!r}.")
        return cleaned

    @field_validator("model_version")
    @classmethod
    def validate_model_version(cls, value: str) -> str:
        return _validate_non_empty_token(value, "model_version")

    @field_validator("preprocessing_version")
    @classmethod
    def validate_preprocessing_version(cls, value: str) -> str:
        cleaned = _validate_non_empty_token(value, "preprocessing_version")
        if cleaned not in SUPPORTED_PREPROCESSING_VERSIONS:
            raise ValueError(
                f"Unsupported preprocessing_version: {cleaned!r}."
            )
        return cleaned

    @model_validator(mode="after")
    def validate_dimension_matches_model(self) -> "EmbeddingContract":
        expected = SUPPORTED_MODEL_DIMENSIONS[self.embedding_model]
        if self.embedding_dimension != expected:
            raise ValueError(
                f"embedding_dimension must equal {expected} for {self.embedding_model}."
            )
        return self


class EmbeddingCreate(BaseModel):
    """Internal ingestion schema for storing or updating one historical embedding."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    grievance_id: str = Field(min_length=1)
    embedding: tuple[float, ...] = Field(repr=False, exclude=True)
    embedding_model: str = Field(default=DEFAULT_EMBEDDING_MODEL, min_length=1)
    model_version: str = Field(min_length=1, max_length=128)
    preprocessing_version: str = Field(
        default=DEFAULT_PREPROCESSING_VERSION,
        min_length=1,
    )
    embedding_dimension: int = Field(
        default=DEFAULT_EMBEDDING_DIMENSION,
        strict=True,
    )
    content_hash: str
    require_normalized: bool = Field(default=True, exclude=True, repr=False)

    @field_validator("grievance_id")
    @classmethod
    def validate_grievance_id(cls, value: str) -> str:
        return _validate_non_empty_token(value, "grievance_id")

    @field_validator("content_hash")
    @classmethod
    def validate_content_hash(cls, value: str) -> str:
        if not isinstance(value, str) or not _SHA256_HEX_RE.fullmatch(value):
            raise ValueError(
                "content_hash must be a 64-character lowercase SHA-256 hex digest."
            )
        return value

    @field_validator("embedding", mode="before")
    @classmethod
    def validate_vector_shape(cls, value: Any) -> tuple[float, ...]:
        # Dimension and normalization constraints are finalized in model_validator.
        return validate_embedding_vector(
            value,
            expected_dimension=DEFAULT_EMBEDDING_DIMENSION,
            require_normalized=False,
        )

    @model_validator(mode="after")
    def validate_contract_and_norm(self) -> "EmbeddingCreate":
        contract = EmbeddingContract(
            embedding_model=self.embedding_model,
            model_version=self.model_version,
            preprocessing_version=self.preprocessing_version,
            embedding_dimension=self.embedding_dimension,
        )
        validate_embedding_vector(
            self.embedding,
            expected_dimension=contract.embedding_dimension,
            require_normalized=self.require_normalized,
        )
        return self

    def __repr__(self) -> str:
        return (
            "EmbeddingCreate("
            f"grievance_id={self.grievance_id!r}, "
            f"embedding_model={self.embedding_model!r}, "
            f"model_version={self.model_version!r}, "
            f"preprocessing_version={self.preprocessing_version!r}, "
            f"embedding_dimension={self.embedding_dimension!r}"
            ")"
        )


class EmbeddingMetadata(BaseModel):
    """Metadata-only projection of a stored historical embedding (never exposes vector)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: uuid.UUID
    grievance_id: str = Field(min_length=1)
    embedding_model: str = Field(min_length=1)
    model_version: str = Field(min_length=1)
    preprocessing_version: str = Field(min_length=1)
    embedding_dimension: int = Field(gt=0)
    content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    created_at: datetime.datetime
    updated_at: datetime.datetime


class EmbeddingSearchRequest(BaseModel):
    """Internal semantic search request schema."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    query_embedding: tuple[float, ...] = Field(repr=False, exclude=True)
    embedding_model: str = Field(default=DEFAULT_EMBEDDING_MODEL, min_length=1)
    model_version: str = Field(min_length=1, max_length=128)
    preprocessing_version: str = Field(
        default=DEFAULT_PREPROCESSING_VERSION,
        min_length=1,
    )
    top_k: int = Field(
        default=DEFAULT_TOP_K,
        ge=MIN_TOP_K,
        le=MAX_TOP_K,
        strict=True,
    )
    min_similarity: float | None = Field(default=None)
    category_id: str | None = Field(default=None, min_length=1)
    department_id: str | None = Field(default=None, min_length=1)
    taluka: str | None = Field(default=None, min_length=1)
    allowed_departments: frozenset[str] | None = None
    allowed_talukas: frozenset[str] | None = None
    completed_only: bool = Field(default=True, strict=True)
    submission_date_from: datetime.date | None = None
    submission_date_to: datetime.date | None = None
    require_normalized: bool = Field(default=True, exclude=True, repr=False)

    @field_validator("query_embedding", mode="before")
    @classmethod
    def validate_query_vector(cls, value: Any) -> tuple[float, ...]:
        return validate_embedding_vector(
            value,
            expected_dimension=DEFAULT_EMBEDDING_DIMENSION,
            require_normalized=False,
        )

    @field_validator("min_similarity", mode="before")
    @classmethod
    def validate_min_similarity(cls, value: Any) -> float | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("min_similarity must be a finite float between -1.0 and 1.0.")
        numeric = float(value)
        if not math.isfinite(numeric) or numeric < -1.0 or numeric > 1.0:
            raise ValueError("min_similarity must be between -1.0 and 1.0.")
        return numeric

    @field_validator("allowed_departments", "allowed_talukas", mode="before")
    @classmethod
    def validate_allowlist(cls, value: Any) -> frozenset[str] | None:
        if value is None:
            return None
        if isinstance(value, (str, bytes, bytearray, dict)):
            raise ValueError("Allowlist must be a collection of non-empty strings.")
        try:
            items = list(value)
        except TypeError:
            raise ValueError("Allowlist must be a collection of non-empty strings.") from None
        cleaned: set[str] = set()
        for item in items:
            cleaned.add(_validate_non_empty_token(item, "allowlist entry"))
        return frozenset(cleaned)

    @field_validator("submission_date_from", "submission_date_to", mode="before")
    @classmethod
    def reject_datetime_values(cls, value: Any) -> Any:
        if isinstance(value, datetime.datetime):
            raise ValueError("Datetime values are not valid; use a date.")
        return value

    @model_validator(mode="after")
    def validate_request(self) -> "EmbeddingSearchRequest":
        contract = EmbeddingContract(
            embedding_model=self.embedding_model,
            model_version=self.model_version,
            preprocessing_version=self.preprocessing_version,
        )
        validate_embedding_vector(
            self.query_embedding,
            expected_dimension=contract.embedding_dimension,
            require_normalized=self.require_normalized,
        )
        if (
            self.submission_date_from is not None
            and self.submission_date_to is not None
            and self.submission_date_from > self.submission_date_to
        ):
            raise ValueError(
                "submission_date_from must not be after submission_date_to."
            )
        return self

    def __repr__(self) -> str:
        return (
            "EmbeddingSearchRequest("
            f"embedding_model={self.embedding_model!r}, "
            f"model_version={self.model_version!r}, "
            f"preprocessing_version={self.preprocessing_version!r}, "
            f"top_k={self.top_k!r}, "
            f"completed_only={self.completed_only!r}"
            ")"
        )


class EmbeddingSearchResult(BaseModel):
    """Sanitized, authorized historical grievance match (no raw vectors or raw text)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    grievance_id: str = Field(min_length=1)
    category_id: str = Field(min_length=1)
    category: str = Field(min_length=1)
    subcategory: str = Field(min_length=1)
    department_id: str = Field(min_length=1)
    taluka: str = Field(min_length=1)
    similarity_score: float = Field(ge=-1.0, le=1.0)
    cosine_distance: float = Field(ge=0.0, le=2.0)
    submission_date: datetime.date
    resolution_date: datetime.date | None = None
    resolution_days: int | None = Field(default=None, ge=0)
    sla_days: int = Field(gt=0)
    resolution_status: Literal["COMPLETED", "INCOMPLETE"]
    priority: str = Field(min_length=1)
    has_resolution_evidence: bool
    evidence_reference: str = Field(min_length=1)


class EmbeddingSearchResponse(BaseModel):
    """Typed semantic retrieval response envelope."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    items: tuple[EmbeddingSearchResult, ...]
    returned_count: int = Field(ge=0)
    requested_top_k: int = Field(ge=MIN_TOP_K, le=MAX_TOP_K)
    embedding_model: str = Field(min_length=1)
    model_version: str = Field(min_length=1)
    preprocessing_version: str = Field(min_length=1)
    completed_only: bool
    distance_metric: Literal["cosine"] = "cosine"


class EmbeddingCoverage(BaseModel):
    """Coverage summary for eligible vs excluded historical grievances."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    total_historical_grievances: int = Field(ge=0)
    eligible_historical_grievances: int = Field(ge=0)
    excluded_historical_grievances: int = Field(ge=0)
    embedded_eligible_grievances: int = Field(ge=0)
    missing_eligible_grievances: int = Field(ge=0)
    coverage_percentage: Decimal | None = Field(default=None, ge=0, le=100)
    stale_eligible_grievances: int | None = Field(default=None, ge=0)
    embedding_model: str = Field(min_length=1)
    model_version: str = Field(min_length=1)
    preprocessing_version: str = Field(min_length=1)


class EmbeddingBatchResult(BaseModel):
    """Result summary for an atomic bounded batch ingestion operation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    total_submitted: int = Field(ge=0)
    inserted_count: int = Field(ge=0)
    updated_count: int = Field(ge=0)
    unchanged_count: int = Field(ge=0)
    atomic: bool = True
    embedding_model: str = Field(min_length=1)
    model_version: str = Field(min_length=1)
    preprocessing_version: str = Field(min_length=1)


class EmbeddingIngestionCandidate(BaseModel):
    """Authorized, sanitized candidate record ready for embedding generation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    grievance_id: str = Field(min_length=1)
    category_id: str = Field(min_length=1)
    department_id: str = Field(min_length=1)
    taluka: str = Field(min_length=1)
    submission_date: datetime.date
    resolution_date: datetime.date | None = None
    sanitized_complaint_text: str = Field(min_length=1, repr=False)
    canonical_passage: str = Field(min_length=1, repr=False)
    content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    existing_content_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    is_stale: bool | None = None

    def __repr__(self) -> str:
        return (
            "EmbeddingIngestionCandidate("
            f"grievance_id={self.grievance_id!r}, "
            f"category_id={self.category_id!r}, "
            f"is_stale={self.is_stale!r}"
            ")"
        )


class AuthoritativeEmbeddingSource(BaseModel):
    """Authoritative DB eligibility and content-hash metadata for cache import validation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    grievance_id: str = Field(min_length=1)
    category_id: str | None = None
    department_id: str | None = None
    taluka: str | None = None
    submission_date: datetime.date | None = None
    resolution_date: datetime.date | None = None
    is_eligible: bool
    is_completed: bool
    has_resolution_evidence: bool
    content_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
