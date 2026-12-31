"""Pydantic v2 notification, callback, delivery, and state-transition schemas."""

from __future__ import annotations

import datetime
import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, field_validator

NotificationRecipientAlias = Literal["citizen-demo", "supervisor-demo", "department-demo"]
NotificationChannel = Literal["email", "sms", "whatsapp"]
NotificationLocale = Literal["mr", "hi", "en"]
NotificationTemplate = Literal[
    "grievance_registered",
    "grievance_assigned",
    "sla_warning",
    "resolution_proposed",
    "grievance_reopened",
    "citizen_information_requested",
    "citizen_reminder",
    "resolution_confirmation_reminder",
    "citizen_response_received",
    "human_intervention_required",
]
NotificationEventType = Literal[
    "GRIEVANCE_REGISTERED",
    "GRIEVANCE_ASSIGNED",
    "SLA_WARNING",
    "RESOLUTION_PROPOSED",
    "GRIEVANCE_REOPENED",
    "CITIZEN_INFORMATION_REQUESTED",
    "CITIZEN_REMINDER",
    "RESOLUTION_CONFIRMATION_REMINDER",
    "CITIZEN_RESPONSE_RECEIVED",
    "HUMAN_INTERVENTION_REQUIRED",
]
NotificationDeliveryStatus = Literal[
    "PENDING",
    "PROCESSING",
    "AWAITING_CALLBACK",
    "RETRY_PENDING",
    "DELIVERED",
    "FAILED",
    "RECONCILIATION_REQUIRED",
    "DEAD_LETTER",
]

ALLOWED_DELIVERY_STATUS_TRANSITIONS: dict[
    NotificationDeliveryStatus,
    frozenset[NotificationDeliveryStatus],
] = {
    "PENDING": frozenset({"PROCESSING", "FAILED"}),
    "PROCESSING": frozenset(
        {
            "AWAITING_CALLBACK",
            "RETRY_PENDING",
            "DELIVERED",
            "FAILED",
            "RECONCILIATION_REQUIRED",
            "DEAD_LETTER",
        }
    ),
    "AWAITING_CALLBACK": frozenset(
        {"DELIVERED", "RETRY_PENDING", "FAILED", "RECONCILIATION_REQUIRED", "DEAD_LETTER"}
    ),
    "RETRY_PENDING": frozenset({"PROCESSING", "DELIVERED", "DEAD_LETTER"}),
    "RECONCILIATION_REQUIRED": frozenset({"DELIVERED", "RETRY_PENDING", "FAILED", "DEAD_LETTER"}),
    "FAILED": frozenset({"DELIVERED", "RETRY_PENDING", "DEAD_LETTER"}),
    "DEAD_LETTER": frozenset({"DELIVERED"}),
    "DELIVERED": frozenset({"DELIVERED"}),
}


def can_transition_delivery_status(
    current: NotificationDeliveryStatus,
    target: NotificationDeliveryStatus,
) -> bool:
    """Enforce monotonic and valid delivery state transitions."""
    return target in ALLOWED_DELIVERY_STATUS_TRANSITIONS[current]


def _reject_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, val in pairs:
        if key in obj:
            raise ValueError(f"Duplicate JSON key: {key!r}")
        obj[key] = val
    return obj


def _reject_nonfinite_constant(token: str) -> Any:
    raise ValueError(f"Invalid non-finite JSON constant: {token!r}")


def strict_json_loads(raw: bytes | str) -> Any:
    """Parse strict UTF-8 JSON rejecting duplicate keys and non-finite constants."""
    if isinstance(raw, (bytes, bytearray)):
        text_val = bytes(raw).decode("utf-8")
    elif isinstance(raw, str):
        text_val = raw
    else:
        raise ValueError("JSON input must be bytes or str.")
    return json.loads(
        text_val,
        object_pairs_hook=_reject_duplicate_json_keys,
        parse_constant=_reject_nonfinite_constant,
    )


class N8NCallbackEnvelope(BaseModel):
    """Signed outer envelope sent by n8n to POST /api/v1/callbacks/n8n."""

    model_config = ConfigDict(extra="forbid")

    payload: str = Field(min_length=2, max_length=8192, repr=False)
    timestamp: StrictInt
    signature: str = Field(min_length=64, max_length=64, repr=False)

    @field_validator("signature")
    @classmethod
    def _validate_hex_signature(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) != 64 or any(c not in "0123456789abcdefABCDEF" for c in cleaned):
            raise ValueError("Invalid hex signature format.")
        return cleaned.lower()


class N8NCallbackPayload(BaseModel):
    """Inner signed callback payload emitted by Raj's simulator via n8n."""

    model_config = ConfigDict(extra="forbid")

    delivery_id: str = Field(min_length=1, max_length=100)
    status: Literal["delivered", "failed"]
    replay: StrictBool = False
    attempt_number: StrictInt | None = Field(default=None, ge=1, le=20)

    @field_validator("delivery_id")
    @classmethod
    def _strip_nonempty(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned or cleaned != value:
            raise ValueError("delivery_id must be trimmed and non-empty.")
        return cleaned


class N8NCallbackAckResponse(BaseModel):
    """Minimal sanitized acknowledgement returned to n8n callback callers."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    accepted: Literal[True] = True
    status: Literal["delivered", "failed"]


class NotificationDeliveryInspection(BaseModel):
    """Safe internal delivery summary without raw bodies, PII, or secrets."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    delivery_id: str
    outbox_id: str
    channel: NotificationChannel
    recipient_alias: NotificationRecipientAlias
    preferred_language: NotificationLocale
    template: NotificationTemplate
    status: NotificationDeliveryStatus
    attempt_count: int
    max_attempts: int
    last_error_code: str | None = None
    next_attempt_at: datetime.datetime | None = None
    delivered_at: datetime.datetime | None = None
