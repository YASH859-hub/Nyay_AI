from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from .identity import DepartmentRole, PlatformRole, PreferredLanguage


class VerifiedTokenClaims(BaseModel):
    """Validated non-secret identity claims extracted from a verified Supabase token."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    subject: UUID = Field(repr=False)
    issuer: str = Field(min_length=1, repr=False)
    audience: str = Field(min_length=1, repr=False)
    role: Literal["authenticated"]
    issued_at: datetime = Field(repr=False)
    expires_at: datetime = Field(repr=False)
    not_before: datetime | None = Field(default=None, repr=False)
    session_id: UUID | None = Field(default=None, repr=False)
    aal: str | None = Field(default=None, max_length=32, repr=False)
    verification_method: Literal["jwks", "remote_get_user"] = "jwks"

    def __repr__(self) -> str:
        return (
            "VerifiedTokenClaims(subject='<redacted>', "
            f"role={self.role!r}, "
            f"verification_method={self.verification_method!r})"
        )

    __str__ = __repr__


class DepartmentMembershipSummary(BaseModel):
    """Approved department role summary for an authenticated user context."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    department_id: str = Field(min_length=1, max_length=100, repr=False)
    department_role: DepartmentRole

    def __repr__(self) -> str:
        return (
            "DepartmentMembershipSummary(department_id='<redacted>', "
            f"department_role={self.department_role.value!r})"
        )

    __str__ = __repr__


class AuthenticatedUserContext(BaseModel):
    """Trusted per-request identity and authorization context resolved from PostgreSQL."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    user_id: UUID = Field(repr=False)
    display_name: str | None = Field(default=None, max_length=120, repr=False)
    platform_role: PlatformRole
    preferred_language: PreferredLanguage = Field(repr=False)
    taluka_name: str | None = Field(default=None, max_length=200, repr=False)
    is_active: bool
    department_memberships: tuple[DepartmentMembershipSummary, ...] = Field(
        default=(),
        repr=False,
    )
    session_id: UUID | None = Field(default=None, repr=False)

    def department_ids(self) -> frozenset[str]:
        return frozenset(m.department_id for m in self.department_memberships)

    def role_for_department(self, department_id: str) -> DepartmentRole | None:
        for membership in self.department_memberships:
            if membership.department_id == department_id:
                return membership.department_role
        return None

    def has_department_role(
        self,
        department_id: str,
        allowed_roles: frozenset[DepartmentRole] | set[DepartmentRole] | None = None,
    ) -> bool:
        role = self.role_for_department(department_id)
        if role is None:
            return False
        if allowed_roles is None:
            return True
        return role in allowed_roles

    def to_current_user_response(self) -> CurrentUserResponse:
        return CurrentUserResponse(
            user_id=self.user_id,
            display_name=self.display_name,
            platform_role=self.platform_role,
            preferred_language=self.preferred_language,
            taluka_name=self.taluka_name,
            is_active=self.is_active,
            department_memberships=self.department_memberships,
        )

    def __repr__(self) -> str:
        return (
            "AuthenticatedUserContext(user_id='<redacted>', "
            f"platform_role={self.platform_role.value!r}, "
            f"is_active={self.is_active!r}, "
            f"memberships={len(self.department_memberships)})"
        )

    __str__ = __repr__


class CurrentUserResponse(BaseModel):
    """Sanitized response payload returned by GET /api/v1/auth/me."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    user_id: UUID = Field(repr=False)
    display_name: str | None = Field(default=None, max_length=120, repr=False)
    platform_role: PlatformRole
    preferred_language: PreferredLanguage = Field(repr=False)
    taluka_name: str | None = Field(default=None, max_length=200, repr=False)
    is_active: bool
    department_memberships: tuple[DepartmentMembershipSummary, ...] = Field(
        default=(),
        repr=False,
    )

    def __repr__(self) -> str:
        return (
            "CurrentUserResponse(user_id='<redacted>', "
            f"platform_role={self.platform_role.value!r}, "
            f"is_active={self.is_active!r}, "
            f"memberships={len(self.department_memberships)})"
        )

    __str__ = __repr__
