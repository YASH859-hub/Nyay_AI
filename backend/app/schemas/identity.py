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

    id: UUID = Field(repr=False)
    display_name: str | None = Field(default=None, max_length=120, repr=False)
    platform_role: PlatformRole
    preferred_language: PreferredLanguage = Field(repr=False)
    taluka_name: str | None = Field(default=None, max_length=200, repr=False)
    is_active: bool
    created_at: datetime = Field(repr=False)
    updated_at: datetime = Field(repr=False)

    def __repr__(self) -> str:
        return (
            "ProfileRecord(id='<redacted>', "
            f"platform_role={self.platform_role.value!r}, "
            f"is_active={self.is_active!r})"
        )

    __str__ = __repr__


class DepartmentMembershipRecord(BaseModel):
    """Read-only projection of a department membership row."""

    model_config = ConfigDict(extra="forbid", frozen=True, from_attributes=True)

    id: UUID = Field(repr=False)
    user_id: UUID = Field(repr=False)
    department_id: str = Field(min_length=1, max_length=100, repr=False)
    department_role: DepartmentRole
    is_active: bool
    created_at: datetime = Field(repr=False)
    updated_at: datetime = Field(repr=False)

    def __repr__(self) -> str:
        return (
            "DepartmentMembershipRecord(id='<redacted>', "
            "user_id='<redacted>', "
            f"department_role={self.department_role.value!r}, "
            f"is_active={self.is_active!r})"
        )

    __str__ = __repr__
