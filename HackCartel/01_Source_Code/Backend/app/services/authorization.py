from __future__ import annotations

from collections.abc import Iterable

from ..core.exceptions import AuthenticationError, AuthorizationError
from ..schemas.auth import AuthenticatedUserContext
from ..schemas.identity import DepartmentRole, PlatformRole


class AuthorizationService:
    """Deterministic policy checks over a per-request AuthenticatedUserContext."""

    @staticmethod
    def require_active(user: AuthenticatedUserContext | None) -> AuthenticatedUserContext:
        if user is None:
            raise AuthenticationError("Authentication credentials are required.")
        if not user.is_active:
            raise AuthorizationError("Authenticated account is inactive.")
        return user

    @classmethod
    def require_platform_roles(
        cls,
        user: AuthenticatedUserContext,
        allowed_roles: Iterable[PlatformRole],
    ) -> AuthenticatedUserContext:
        active_user = cls.require_active(user)
        allowed = frozenset(allowed_roles)
        if active_user.platform_role not in allowed:
            raise AuthorizationError("Insufficient platform role permissions.")
        return active_user

    @classmethod
    def require_citizen(
        cls,
        user: AuthenticatedUserContext,
    ) -> AuthenticatedUserContext:
        return cls.require_platform_roles(user, (PlatformRole.CITIZEN,))

    @classmethod
    def require_staff(
        cls,
        user: AuthenticatedUserContext,
        *,
        allow_admin: bool = True,
    ) -> AuthenticatedUserContext:
        allowed = (
            (PlatformRole.STAFF, PlatformRole.ADMIN)
            if allow_admin
            else (PlatformRole.STAFF,)
        )
        return cls.require_platform_roles(user, allowed)

    @classmethod
    def require_admin(
        cls,
        user: AuthenticatedUserContext,
    ) -> AuthenticatedUserContext:
        return cls.require_platform_roles(user, (PlatformRole.ADMIN,))

    @classmethod
    def require_department_membership(
        cls,
        user: AuthenticatedUserContext,
        department_id: str,
        *,
        allowed_roles: Iterable[DepartmentRole] | None = None,
    ) -> AuthenticatedUserContext:
        active_user = cls.require_staff(user, allow_admin=True)
        clean_department_id = department_id.strip() if isinstance(department_id, str) else ""
        if not clean_department_id:
            raise AuthorizationError("Department identifier is required.")
        permitted = (
            frozenset(allowed_roles)
            if allowed_roles is not None
            else frozenset({DepartmentRole.OFFICER, DepartmentRole.SUPERVISOR})
        )
        if not active_user.has_department_role(clean_department_id, permitted):
            raise AuthorizationError("Insufficient department membership permissions.")
        return active_user

    @classmethod
    def require_department_officer(
        cls,
        user: AuthenticatedUserContext,
        department_id: str,
        *,
        allow_supervisor: bool = False,
    ) -> AuthenticatedUserContext:
        roles = (
            (DepartmentRole.OFFICER, DepartmentRole.SUPERVISOR)
            if allow_supervisor
            else (DepartmentRole.OFFICER,)
        )
        return cls.require_department_membership(
            user,
            department_id,
            allowed_roles=roles,
        )

    @classmethod
    def require_department_supervisor(
        cls,
        user: AuthenticatedUserContext,
        department_id: str,
    ) -> AuthenticatedUserContext:
        return cls.require_department_membership(
            user,
            department_id,
            allowed_roles=(DepartmentRole.SUPERVISOR,),
        )

    @classmethod
    def require_any_department_role(
        cls,
        user: AuthenticatedUserContext,
        *,
        allowed_roles: Iterable[DepartmentRole] | None = None,
    ) -> AuthenticatedUserContext:
        active_user = cls.require_staff(user, allow_admin=True)
        permitted = (
            frozenset(allowed_roles)
            if allowed_roles is not None
            else frozenset({DepartmentRole.OFFICER, DepartmentRole.SUPERVISOR})
        )
        if not any(
            membership.department_role in permitted
            for membership in active_user.department_memberships
        ):
            raise AuthorizationError("Active department role membership is required.")
        return active_user
