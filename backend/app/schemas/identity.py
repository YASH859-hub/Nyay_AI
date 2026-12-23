from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class PlatformRole(StrEnum):
    CITIZEN = "CITIZEN"
    STAFF = "STAFF"
    ADMIN = "ADMIN"


class DepartmentRole(StrEnum):
    OFFICER = "OFFICER"
    SUPERVISOR = "SUPERVISOR"


class PreferredLanguage(StrEnum):
    MARATHI = "mr"
    HINDI = "hi"
    ENGLISH = "en"


class ProfileRecord(BaseModel):
    """Read-only projection of an application user profile."""

    model_config = ConfigDict(extra="forbid", frozen=True, from_attributes=True)

    id: UUID
    display_name: str | None = Field(default=None, max_length=120)
    platform_role: PlatformRole
    preferred_language: PreferredLanguage
    taluka_name: str | None = Field(default=None, max_length=200)
    is_active: bool
    created_at: datetime
    updated_at: datetime

    def __repr__(self) -> str:
        return (
            f"ProfileRecord(id={self.id!r}, "
            f"platform_role={self.platform_role.value!r}, "
            f"is_active={self.is_active!r})"
        )


class DepartmentMembershipRecord(BaseModel):
    """Read-only projection of a department membership row."""

    model_config = ConfigDict(extra="forbid", frozen=True, from_attributes=True)

    id: UUID
    user_id: UUID
    department_id: str = Field(min_length=1, max_length=100)
    department_role: DepartmentRole
    is_active: bool
    created_at: datetime
    updated_at: datetime

    def __repr__(self) -> str:
        return (
            f"DepartmentMembershipRecord(id={self.id!r}, "
            f"department_id={self.department_id!r}, "
            f"department_role={self.department_role.value!r}, "
            f"is_active={self.is_active!r})"
        )
