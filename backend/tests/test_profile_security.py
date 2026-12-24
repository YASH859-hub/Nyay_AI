from __future__ import annotations

import uuid

from fastapi.testclient import TestClient

from backend.app.core.exceptions import AuthorizationError
from backend.app.main import app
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
from backend.app.services.profile import ProfileService


def test_department_isolation_and_citizen_boundary_enforced():
    d1_officer = AuthenticatedUserContext(
        user_id=uuid.uuid4(),
        display_name="Officer A",
        platform_role=PlatformRole.STAFF,
        preferred_language=PreferredLanguage.ENGLISH,
        taluka_name=None,
        is_active=True,
        department_memberships=(
            DepartmentMembershipSummary(department_id="D001", department_role=DepartmentRole.OFFICER),
        ),
    )
    d1_supervisor = AuthenticatedUserContext(
        user_id=uuid.uuid4(),
        display_name="Supervisor A",
        platform_role=PlatformRole.STAFF,
        preferred_language=PreferredLanguage.ENGLISH,
        taluka_name=None,
        is_active=True,
        department_memberships=(
            DepartmentMembershipSummary(department_id="D001", department_role=DepartmentRole.SUPERVISOR),
        ),
    )
    unassigned_staff = AuthenticatedUserContext(
        user_id=uuid.uuid4(),
        display_name="Unassigned",
        platform_role=PlatformRole.STAFF,
        preferred_language=PreferredLanguage.MR if hasattr(PreferredLanguage, "MR") else PreferredLanguage.MARATHI,
        taluka_name=None,
        is_active=True,
        department_memberships=(),
    )

    # D001 officer cannot access D002 or supervisor-only D001
    try:
        AuthorizationService.require_department_officer(d1_officer, "D002")
        assert False, "Expected cross-department denial"
    except AuthorizationError:
        pass
    try:
        AuthorizationService.require_department_supervisor(d1_officer, "D001")
        assert False, "Expected supervisor-only denial"
    except AuthorizationError:
        pass
    # D001 supervisor cannot automatically access D002
    try:
        AuthorizationService.require_department_supervisor(d1_supervisor, "D002")
        assert False, "Expected cross-department supervisor denial"
    except AuthorizationError:
        pass
    # STAFF without active memberships denied departmental access
    try:
        AuthorizationService.require_any_department_role(unassigned_staff)
        assert False, "Expected unassigned staff denial"
    except AuthorizationError:
        pass


def test_no_unapproved_profile_or_staff_registration_routes_exist():
    paths = set(app.openapi()["paths"].keys())
    forbidden = {
        "/api/v1/profiles",
        "/api/v1/profiles/{user_id}",
        "/api/v1/register/officer",
        "/api/v1/register/supervisor",
        "/api/v1/promote",
        "/api/v1/roles",
    }
    assert paths.isdisjoint(forbidden)
    client = TestClient(app)
    assert client.post("/api/v1/profiles/me", json={}).status_code == 405
    assert client.delete("/api/v1/profiles/me").status_code == 405
