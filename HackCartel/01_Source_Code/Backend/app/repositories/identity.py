from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session, load_only

from ..models.department_membership import DepartmentMembership
from ..models.profile import Profile
from ._support import one_or_none, scalars_all
from .pagination import RepositoryValidationError


class IdentityRepository:
    """Read-only repository for application profiles and department memberships."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get_profile_by_id(self, user_id: UUID) -> Profile | None:
        if not isinstance(user_id, UUID):
            raise RepositoryValidationError("user_id must be a valid UUID.")
        statement = (
            select(Profile)
            .options(
                load_only(
                    Profile.id,
                    Profile.display_name,
                    Profile.platform_role,
                    Profile.preferred_language,
                    Profile.taluka_name,
                    Profile.is_active,
                    Profile.created_at,
                    Profile.updated_at,
                )
            )
            .where(Profile.id == user_id)
        )
        return one_or_none(self._session, statement)

    def list_active_memberships_for_user(
        self,
        user_id: UUID,
    ) -> tuple[DepartmentMembership, ...]:
        if not isinstance(user_id, UUID):
            raise RepositoryValidationError("user_id must be a valid UUID.")
        statement = (
            select(DepartmentMembership)
            .options(
                load_only(
                    DepartmentMembership.id,
                    DepartmentMembership.user_id,
                    DepartmentMembership.department_id,
                    DepartmentMembership.department_role,
                    DepartmentMembership.is_active,
                    DepartmentMembership.created_at,
                    DepartmentMembership.updated_at,
                )
            )
            .where(
                DepartmentMembership.user_id == user_id,
                DepartmentMembership.is_active.is_(True),
            )
            .order_by(DepartmentMembership.department_id.asc())
        )
        return tuple(scalars_all(self._session, statement))

    def get_active_membership_for_department(
        self,
        user_id: UUID,
        department_id: str,
    ) -> DepartmentMembership | None:
        if not isinstance(user_id, UUID):
            raise RepositoryValidationError("user_id must be a valid UUID.")
        if not isinstance(department_id, str):
            raise RepositoryValidationError("department_id must be a string.")
        clean_department_id = department_id.strip()
        if not clean_department_id or len(clean_department_id) > 100:
            raise RepositoryValidationError(
                "department_id must be between 1 and 100 characters."
            )
        statement = (
            select(DepartmentMembership)
            .options(
                load_only(
                    DepartmentMembership.id,
                    DepartmentMembership.user_id,
                    DepartmentMembership.department_id,
                    DepartmentMembership.department_role,
                    DepartmentMembership.is_active,
                    DepartmentMembership.created_at,
                    DepartmentMembership.updated_at,
                )
            )
            .where(
                DepartmentMembership.user_id == user_id,
                DepartmentMembership.department_id == clean_department_id,
                DepartmentMembership.is_active.is_(True),
            )
        )
        return one_or_none(self._session, statement)

    def get_profile_with_active_memberships(
        self,
        user_id: UUID,
    ) -> tuple[Profile, tuple[DepartmentMembership, ...]] | None:
        profile = self.get_profile_by_id(user_id)
        if profile is None:
            return None
        memberships = self.list_active_memberships_for_user(user_id)
        return profile, memberships
