from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from .identity import DepartmentRole, PlatformRole, PreferredLanguage


class VerifiedTokenClaims(BaseModel):
    """Validated non-secret identity claims extracted from a verified Supabase token."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    subject: UUID
    issuer: str = Field(min_length=1)
    audience: str = Field(min_length=1)
    role: Literal["authenticated"]
    issued_at: datetime
    expires_at: datetime
    not_before: datetime | None = None
    session_id: UUID | None = None
    aal: str | None = Field(default=None, max_length=32)
    verification_method: Literal["jwks", "remote_get_user"] = "jwks"

    def __repr__(self) -> str:
        return (
            f"VerifiedTokenClaims(subject={self.subject!r}, "
            f"role={self.role!r}, "
            f"verification_method={self.verification_method!r})"
        )


class DepartmentMembershipSummary(BaseModel):
    """Approved department role summary for an authenticated user context."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    department_id: str = Field(min_length=1, max_length=100)
    department_role: DepartmentRole


class AuthenticatedUserContext(BaseModel):
    """Trusted per-request identity and authorization context resolved from PostgreSQL."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    user_id: UUID
    display_name: str | None = Field(default=None, max_length=120)
    platform_role: PlatformRole
    preferred_language: PreferredLanguage
    taluka_name: str | None = Field(default=None, max_length=200)
    is_active: bool
    department_memberships: tuple[DepartmentMembershipSummary, ...] = ()
    session_id: UUID | None = None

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
            f"AuthenticatedUserContext(user_id={self.user_id!r}, "
            f"platform_role={self.platform_role.value!r}, "
            f"is_active={self.is_active!r}, "
            f"memberships={len(self.department_memberships)})"
        )


class CurrentUserResponse(BaseModel):
    """Sanitized response payload returned by GET /api/v1/auth/me."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    user_id: UUID
    display_name: str | None = Field(default=None, max_length=120)
    platform_role: PlatformRole
    preferred_language: PreferredLanguage
    taluka_name: str | None = Field(default=None, max_length=200)
    is_active: bool
    department_memberships: tuple[DepartmentMembershipSummary, ...] = ()

    def __repr__(self) -> str:
        return (
            f"CurrentUserResponse(user_id={self.user_id!r}, "
            f"platform_role={self.platform_role.value!r}, "
            f"is_active={self.is_active!r})"
        )
