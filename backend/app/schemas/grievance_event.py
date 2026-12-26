from __future__ import annotations

from datetime import datetime
from enum import StrEnum
import re
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from .grievance import GrievanceStatus

_CODE_VALUE_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_VALID_PRIORITIES = frozenset({"LOW", "MEDIUM", "HIGH", "CRITICAL"})
_VALID_CHANNELS = frozenset({"WEB"})


class GrievanceEventType(StrEnum):
    SUBMITTED = "SUBMITTED"
    ROUTED = "ROUTED"
    ASSIGNED = "ASSIGNED"
    IN_PROGRESS = "IN_PROGRESS"
    RESOLVED = "RESOLVED"
    CLOSED = "CLOSED"
    REOPENED = "REOPENED"


class GrievanceActorType(StrEnum):
    CITIZEN = "CITIZEN"
    STAFF = "STAFF"
    ADMIN = "ADMIN"
    SYSTEM = "SYSTEM"


_ALLOWED_METADATA_KEYS: dict[GrievanceEventType, frozenset[str]] = {
    GrievanceEventType.SUBMITTED: frozenset(
        {
            "category_id",
            "department_id",
            "priority",
            "sla_days",
            "submission_channel",
            "is_sensitive",
            "identity_hiding",
        }
    ),
    GrievanceEventType.ROUTED: frozenset(
        {
            "category_id",
            "department_id",
            "priority",
            "sla_days",
        }
    ),
    GrievanceEventType.ASSIGNED: frozenset({"department_id"}),
    GrievanceEventType.IN_PROGRESS: frozenset({"department_id"}),
    GrievanceEventType.RESOLVED: frozenset({"department_id"}),
    GrievanceEventType.CLOSED: frozenset({"department_id"}),
    GrievanceEventType.REOPENED: frozenset({"department_id"}),
}

_FORBIDDEN_METADATA_KEYS = frozenset(
    {
        "description",
        "title",
        "citizen_id",
        "user_id",
        "email",
        "phone",
        "password",
        "jwt",
        "token",
        "authorization",
        "raw_body",
        "display_name",
        "location_description",
        "idempotency_key",
        "request_fingerprint",
    }
)


def sanitize_event_metadata(
    event_type: GrievanceEventType,
    raw_metadata: dict[str, Any] | None,
) -> dict[str, str | int | bool]:
    """Validate and filter event metadata to a strict non-PII, non-nested allowlist."""
    if raw_metadata is None or raw_metadata == {}:
        return {}
    if not isinstance(raw_metadata, dict):
        raise ValueError("Event metadata must be an object.")
    allowed = _ALLOWED_METADATA_KEYS.get(event_type, frozenset())
    sanitized: dict[str, str | int | bool] = {}
    for key, value in raw_metadata.items():
        if key in _FORBIDDEN_METADATA_KEYS or key not in allowed:
            raise ValueError(f"Unsupported event metadata key: {key}")
        if key in {"is_sensitive", "identity_hiding"}:
            if type(value) is not bool:
                raise ValueError(f"{key} metadata must be a boolean.")
            sanitized[key] = value
        elif key == "sla_days":
            if type(value) is not int or not (1 <= value <= 9999):
                raise ValueError("sla_days metadata must be an integer between 1 and 9999.")
            sanitized[key] = value
        elif key == "priority":
            if not isinstance(value, str) or value not in _VALID_PRIORITIES:
                raise ValueError("priority metadata is invalid.")
            sanitized[key] = value
        elif key == "submission_channel":
            if not isinstance(value, str) or value not in _VALID_CHANNELS:
                raise ValueError("submission_channel metadata is invalid.")
            sanitized[key] = value
        elif key in {"category_id", "department_id"}:
            if not isinstance(value, str) or not _CODE_VALUE_RE.fullmatch(value):
                raise ValueError(f"{key} metadata must be a bounded code identifier.")
            sanitized[key] = value
        else:
            raise ValueError(f"Unsupported metadata value type for {key}")
    return sanitized


class CitizenTimelineEvent(BaseModel):
    """Citizen-visible lifecycle timeline item without internal or staff PII."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    event_id: UUID
    grievance_id: UUID
    event_sequence: int = Field(ge=1)
    event_type: GrievanceEventType
    previous_status: GrievanceStatus | None = None
    new_status: GrievanceStatus
    actor_type: GrievanceActorType
    occurred_at: datetime
    metadata: dict[str, str | int | bool] = Field(default_factory=dict)

    def __repr__(self) -> str:
        return (
            f"CitizenTimelineEvent(event_id={self.event_id!r}, "
            f"event_type={self.event_type.value!r}, "
            f"event_sequence={self.event_sequence!r})"
        )

    __str__ = __repr__
