import uuid

import pytest

from backend.app.core.exceptions import AuthenticationError, AuthorizationError
from backend.app.schemas.auth import (
    AuthenticatedUserContext,
    DepartmentMembershipSummary,
)
from backend.app.schemas.identity import (
    DepartmentRole,
    PlatformRole,
    PreferredLanguage,
)
from backend.app.services.authorization import AuthorizationService


def _user(
    *,
    role: PlatformRole,
    is_active: bool = True,
    memberships: tuple[DepartmentMembershipSummary, ...] = (),
) -> AuthenticatedUserContext:
    return AuthenticatedUserContext(
        user_id=uuid.uuid4(),
        display_name="Test User",
        platform_role=role,
        preferred_language=PreferredLanguage.MARATHI,
        taluka_name=None,
        is_active=is_active,
        department_memberships=memberships,
    )


def test_platform_role_guards():
    citizen = _user(role=PlatformRole.CITIZEN)
    staff = _user(role=PlatformRole.STAFF)
    admin = _user(role=PlatformRole.ADMIN)
    inactive_admin = _user(role=PlatformRole.ADMIN, is_active=False)

    with pytest.raises(AuthenticationError):
        AuthorizationService.require_active(None)
    with pytest.raises(AuthorizationError):
        AuthorizationService.require_active(inactive_admin)

    assert AuthorizationService.require_citizen(citizen) == citizen
    with pytest.raises(AuthorizationError):
        AuthorizationService.require_citizen(staff)
    with pytest.raises(AuthorizationError):
        AuthorizationService.require_citizen(admin)

    assert AuthorizationService.require_staff(staff) == staff
    assert AuthorizationService.require_staff(admin) == admin
    with pytest.raises(AuthorizationError):
        AuthorizationService.require_staff(citizen)

    assert AuthorizationService.require_admin(admin) == admin
    with pytest.raises(AuthorizationError):
        AuthorizationService.require_admin(staff)
    with pytest.raises(AuthorizationError):
        AuthorizationService.require_admin(citizen)


def test_department_authorization_is_evaluated_per_department():
    officer_d1_supervisor_d2 = _user(
        role=PlatformRole.STAFF,
        memberships=(
            DepartmentMembershipSummary(
                department_id="D001",
                department_role=DepartmentRole.OFFICER,
            ),
            DepartmentMembershipSummary(
                department_id="D002",
                department_role=DepartmentRole.SUPERVISOR,
            ),
        ),
    )

    assert (
        AuthorizationService.require_department_membership(
            officer_d1_supervisor_d2,
            "D001",
        )
        == officer_d1_supervisor_d2
    )
    assert (
        AuthorizationService.require_department_officer(
            officer_d1_supervisor_d2,
            "D001",
        )
        == officer_d1_supervisor_d2
    )
    with pytest.raises(AuthorizationError):
        AuthorizationService.require_department_supervisor(
            officer_d1_supervisor_d2,
            "D001",
        )

    assert (
        AuthorizationService.require_department_supervisor(
            officer_d1_supervisor_d2,
            "D002",
        )
        == officer_d1_supervisor_d2
    )
    with pytest.raises(AuthorizationError):
        AuthorizationService.require_department_officer(
            officer_d1_supervisor_d2,
            "D002",
        )

    with pytest.raises(AuthorizationError):
        AuthorizationService.require_department_membership(
            officer_d1_supervisor_d2,
            "D003",
        )


def test_admin_without_department_membership_is_denied_department_routes():
    admin_no_dept = _user(role=PlatformRole.ADMIN, memberships=())
    assert AuthorizationService.require_admin(admin_no_dept) == admin_no_dept
    with pytest.raises(AuthorizationError):
        AuthorizationService.require_department_membership(admin_no_dept, "D001")
    with pytest.raises(AuthorizationError):
        AuthorizationService.require_any_department_role(admin_no_dept)


def test_citizen_cannot_pass_department_guards_and_any_role_works_for_staff():
    citizen = _user(role=PlatformRole.CITIZEN)
    with pytest.raises(AuthorizationError):
        AuthorizationService.require_any_department_role(citizen)

    staff_officer = _user(
        role=PlatformRole.STAFF,
        memberships=(
            DepartmentMembershipSummary(
                department_id="D005",
                department_role=DepartmentRole.OFFICER,
            ),
        ),
    )
    assert AuthorizationService.require_any_department_role(staff_officer) == staff_officer
    with pytest.raises(AuthorizationError):
        AuthorizationService.require_any_department_role(
            staff_officer,
            allowed_roles=(DepartmentRole.SUPERVISOR,),
        )
