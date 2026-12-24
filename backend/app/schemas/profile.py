from __future__ import annotations

from typing import Literal
import unicodedata
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .identity import PreferredLanguage

MissingProfileField = Literal["display_name", "preferred_language", "taluka_name"]


def _contains_control_characters(value: str) -> bool:
    return any(unicodedata.category(ch) in {"Cc", "Cs"} for ch in value)


def normalize_display_name(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("display_name must be a string.")
    if _contains_control_characters(value):
        raise ValueError("display_name must not contain control characters.")
    trimmed = value.strip()
    if len(trimmed) < 2 or len(trimmed) > 120:
        raise ValueError("display_name must be between 2 and 120 characters.")
    return trimmed


def normalize_taluka_input(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("taluka_name must be a string.")
    if _contains_control_characters(value):
        raise ValueError("taluka_name must not contain control characters.")
    trimmed = value.strip()
    if not trimmed or len(trimmed) > 200:
        raise ValueError("taluka_name must be between 1 and 200 characters.")
    return trimmed


class CitizenProfileResponse(BaseModel):
    """Sanitized citizen profile projection and dynamic completeness status."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    user_id: UUID = Field(repr=False)
    display_name: str | None = Field(default=None, max_length=120, repr=False)
    preferred_language: PreferredLanguage = Field(repr=False)
    taluka_name: str | None = Field(default=None, max_length=200, repr=False)
    profile_complete: bool
    missing_fields: tuple[MissingProfileField, ...] = ()

    def __repr__(self) -> str:
        return (
            "CitizenProfileResponse("
            "user_id='<redacted>', "
            f"profile_complete={self.profile_complete!r}, "
            f"missing_fields={self.missing_fields!r})"
        )

    __str__ = __repr__


class CitizenProfileUpdateRequest(BaseModel):
    """Strict allowlisted partial update payload for PATCH /api/v1/profiles/me."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    display_name: str | None = Field(
        default=None,
        min_length=2,
        max_length=120,
        repr=False,
        description="Citizen display name (2 to 120 characters after trimming).",
    )
    preferred_language: PreferredLanguage | None = Field(
        default=None,
        repr=False,
        description="Preferred language code: mr, hi, or en.",
    )
    taluka_name: str | None = Field(
        default=None,
        min_length=1,
        max_length=200,
        repr=False,
        description="Taluka name validated against app.talukas.",
    )

    @field_validator("display_name", mode="before")
    @classmethod
    def _validate_display_name(cls, value):
        if value is None:
            return None
        return normalize_display_name(value)

    @field_validator("taluka_name", mode="before")
    @classmethod
    def _validate_taluka_name(cls, value):
        if value is None:
            return None
        return normalize_taluka_input(value)

    @model_validator(mode="after")
    def _require_non_empty_non_null_patch(self):
        if not self.model_fields_set:
            raise ValueError("At least one updatable profile field must be provided.")
        for field_name in self.model_fields_set:
            if getattr(self, field_name) is None:
                raise ValueError(f"{field_name} must not be null.")
        return self

    def __repr__(self) -> str:
        updated = tuple(sorted(self.model_fields_set))
        return f"CitizenProfileUpdateRequest(fields={updated!r})"

    __str__ = __repr__
