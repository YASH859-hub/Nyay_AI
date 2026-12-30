"""Pydantic contracts for the authenticated Officer / Staff Notification Inbox API."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool


StaffNotificationEventType = Literal[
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
    "REMINDER",
    "ESCALATION",
]


class StaffNotificationItem(BaseModel):
    """Single privacy-safe officer inbox notification linked to an authorized grievance."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    event_type: StaffNotificationEventType
    title: str = Field(min_length=1, max_length=200)
    message: str = Field(min_length=1, max_length=500)
    grievance_id: UUID | None = None
    grievance_reference: str | None = Field(default=None, max_length=100)
    department_id: str | None = Field(default=None, max_length=100)
    is_read: StrictBool = False
    read_at: datetime | None = None
    created_at: datetime


class StaffNotificationListResponse(BaseModel):
    """Paginated officer notification inbox response including live unread count."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    items: tuple[StaffNotificationItem, ...]
    page: int = Field(ge=1)
    page_size: int = Field(ge=1, le=100)
    total_items: int = Field(ge=0)
    total_pages: int = Field(ge=0)
    has_next: StrictBool
    has_previous: StrictBool
    unread_count: int = Field(ge=0)


class StaffNotificationUnreadCountResponse(BaseModel):
    """Lightweight unread counter for Officer Portal navigation badges."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    unread_count: int = Field(ge=0)


class StaffNotificationMarkReadResponse(BaseModel):
    """Confirmation payload after marking a single notification as read."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    is_read: StrictBool = True
    read_at: datetime


class StaffNotificationMarkAllReadResponse(BaseModel):
    """Confirmation payload after marking all authorized unread notifications as read."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    marked_count: int = Field(ge=0)
