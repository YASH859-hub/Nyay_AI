"""Strict Pydantic v2 request and response schemas for Phase 6.6 Location Resolution."""

from __future__ import annotations

import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .identity import PreferredLanguage

MAX_REQUEST_ACCURACY_METERS = 100_000.0

LocationResolutionStatus = Literal[
    "MATCHED",
    "PARTIAL",
    "AMBIGUOUS",
    "OUTSIDE_SERVICE_AREA",
    "LOW_ACCURACY",
    "UNRESOLVED",
]

LocationReasonCode = Literal[
    "TALUKA_NOT_IDENTIFIED",
    "TALUKA_NOT_SUPPORTED",
    "AMBIGUOUS_TALUKA",
    "OUTSIDE_NANDED_DISTRICT",
    "ADMINISTRATIVE_AREA_UNVERIFIED",
    "LOCATION_ACCURACY_LOW",
]

LocationResolutionPurpose = Literal[
    "onboarding",
    "profile_edit",
    "grievance_intake",
    "voice_intake",
    "clarification",
    "incident_matching",
]

LocationOrigin = Literal[
    "SAVED_RESIDENTIAL_PROFILE",
    "CURRENT_DEVICE_SUGGESTION",
    "CONFIRMED_INCIDENT_LOCATION",
]


def _validate_strict_finite_number(
    value: object,
    *,
    field_name: str,
    minimum: float | None = None,
    maximum: float | None = None,
    exclusive_min: float | None = None,
) -> float:
    """Validate a strict JSON number (rejecting booleans, strings, NaN, and Infinity)
    without echoing the numeric coordinate value in error messages."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a finite numeric value.")
    try:
        num = float(value)
    except (OverflowError, ValueError, TypeError):
        raise ValueError(f"{field_name} must be a finite numeric value.") from None
    if not math.isfinite(num):
        raise ValueError(f"{field_name} must be a finite numeric value.")
    if minimum is not None and num < minimum:
        raise ValueError(f"{field_name} is out of allowed range.")
    if exclusive_min is not None and num <= exclusive_min:
        raise ValueError(f"{field_name} must be strictly positive.")
    if maximum is not None and num > maximum:
        raise ValueError(f"{field_name} is out of allowed range.")
    return num


class LocationResolveRequest(BaseModel):
    """Strict, privacy-hardened request payload for POST /api/v1/location/resolve."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    latitude: float = Field(
        repr=False,
        description="WGS-84 latitude in decimal degrees (-90 to 90). Never persisted or logged.",
    )
    longitude: float = Field(
        repr=False,
        description="WGS-84 longitude in decimal degrees (-180 to 180). Never persisted or logged.",
    )
    accuracy_meters: float | None = Field(
        default=None,
        repr=False,
        description=(
            "Optional device-reported horizontal accuracy radius in meters "
            "(strictly positive, up to 100000 m)."
        ),
    )
    locale: PreferredLanguage | None = Field(
        default=None,
        description="Optional language preference (mr, hi, en); defaults to caller profile language.",
    )
    purpose: LocationResolutionPurpose | None = Field(
        default=None,
        description=(
            "Optional foreground workflow context for on-demand location assistance "
            "(onboarding, profile_edit, grievance_intake, voice_intake, clarification, "
            "or incident_matching). Never persisted; browser/OS manages location permission."
        ),
    )

    @field_validator("latitude", mode="before")
    @classmethod
    def _validate_latitude(cls, value: object) -> float:
        return _validate_strict_finite_number(
            value,
            field_name="latitude",
            minimum=-90.0,
            maximum=90.0,
        )

    @field_validator("longitude", mode="before")
    @classmethod
    def _validate_longitude(cls, value: object) -> float:
        return _validate_strict_finite_number(
            value,
            field_name="longitude",
            minimum=-180.0,
            maximum=180.0,
        )

    @field_validator("accuracy_meters", mode="before")
    @classmethod
    def _validate_accuracy(cls, value: object) -> float | None:
        if value is None:
            return None
        return _validate_strict_finite_number(
            value,
            field_name="accuracy_meters",
            exclusive_min=0.0,
            maximum=MAX_REQUEST_ACCURACY_METERS,
        )

    def __repr__(self) -> str:
        return (
            "LocationResolveRequest("
            "coordinates='<redacted>', "
            f"has_accuracy={self.accuracy_meters is not None!r}, "
            f"locale={self.locale.value if self.locale else None!r}, "
            f"purpose={self.purpose!r})"
        )

    __str__ = __repr__


class ResolvedAdministrativeLocation(BaseModel):
    """Minimum sanitized administrative suggestion (never contains coordinates, OSM IDs, or house numbers)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    country_code: str | None = Field(default=None, max_length=8)
    state: str | None = Field(default=None, max_length=120)
    district: str | None = Field(default=None, max_length=120)
    taluka_name: str | None = Field(default=None, max_length=120)
    locality: str | None = Field(default=None, max_length=120)
    postal_code: str | None = Field(default=None, max_length=20)


class LocationResolveResponse(BaseModel):
    """Non-authoritative editable location suggestion requiring explicit citizen confirmation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    resolution_status: LocationResolutionStatus
    location: ResolvedAdministrativeLocation
    supported_district: bool | None = None
    taluka_valid: bool = False
    requires_confirmation: bool = True
    manual_entry_allowed: bool = True
    reason_code: LocationReasonCode | None = None
