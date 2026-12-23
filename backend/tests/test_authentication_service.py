from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
import uuid

import pytest
from sqlalchemy.exc import OperationalError

from backend.app.core.exceptions import AuthorizationError
from backend.app.schemas.auth import VerifiedTokenClaims
from backend.app.schemas.identity import DepartmentRole, PlatformRole, PreferredLanguage
from backend.app.services.authentication import AuthenticationService
from backend.app.services.exceptions import ServiceDataIntegrityError, ServiceUnavailableError


def _claims(sub: uuid.UUID, session_id: uuid.UUID | None = None) -> VerifiedTokenClaims:
    now = datetime.now(UTC)
    return VerifiedTokenClaims(
        subject=sub,
        issuer="https://synthetic.supabase.co/auth/v1",
        audience="authenticated",
        role="authenticated",
        issued_at=now,
        expires_at=now,
        session_id=session_id,
    )


class _FakeRepo:
    def __init__(self, result):
        self._result = result

    def get_profile_with_active_memberships(self, user_id):
        if isinstance(self._result, Exception):
            raise self._result
        return self._result


class _DummyVerifier:
    def __init__(self, claims: VerifiedTokenClaims):
        self._claims = claims

    def verify_access_token(self, _token: str) -> VerifiedTokenClaims:
        return self._claims


def test_authentication_service_resolves_active_staff_profile_and_memberships():
    user_id = uuid.uuid4()
    session_id = uuid.uuid4()
    profile = SimpleNamespace(
        id=user_id,
        display_name="Officer One",
        platform_role="STAFF",
        preferred_language="hi",
        taluka_name="Mukhed",
        is_active=True,
    )
    membership = SimpleNamespace(
        department_id="D001",
        department_role="OFFICER",
        is_active=True,
    )
    service = AuthenticationService(
        _DummyVerifier(_claims(user_id, session_id)),
        _FakeRepo((profile, (membership,))),
    )

    context = service.authenticate("header.payload.signature")
    assert context.user_id == user_id
    assert context.platform_role == PlatformRole.STAFF
    assert context.preferred_language == PreferredLanguage.HINDI
    assert context.session_id == session_id
    assert len(context.department_memberships) == 1
    assert context.department_memberships[0].department_role == DepartmentRole.OFFICER


def test_missing_or_inactive_profile_denied_without_auto_creation():
    user_id = uuid.uuid4()
    service_missing = AuthenticationService(_DummyVerifier(_claims(user_id)), _FakeRepo(None))
    with pytest.raises(AuthorizationError):
        service_missing.authenticate("a.b.c")

    inactive_profile = SimpleNamespace(
        id=user_id,
        display_name="Disabled",
        platform_role="CITIZEN",
        preferred_language="mr",
        taluka_name=None,
        is_active=False,
    )
    service_inactive = AuthenticationService(
        _DummyVerifier(_claims(user_id)),
        _FakeRepo((inactive_profile, ())),
    )
    with pytest.raises(AuthorizationError):
        service_inactive.authenticate("a.b.c")


def test_citizen_with_corrupted_membership_fails_closed():
    user_id = uuid.uuid4()
    citizen_profile = SimpleNamespace(
        id=user_id,
        display_name="Citizen",
        platform_role="CITIZEN",
        preferred_language="mr",
        taluka_name=None,
        is_active=True,
    )
    corrupted_membership = SimpleNamespace(
        department_id="D001",
        department_role="OFFICER",
        is_active=True,
    )
    service = AuthenticationService(
        _DummyVerifier(_claims(user_id)),
        _FakeRepo((citizen_profile, (corrupted_membership,))),
    )
    with pytest.raises(AuthorizationError):
        service.authenticate("a.b.c")


def test_invalid_role_or_db_error_maps_safely():
    user_id = uuid.uuid4()
    bad_role_profile = SimpleNamespace(
        id=user_id,
        display_name="Bad Role",
        platform_role="SUPERUSER",
        preferred_language="mr",
        taluka_name=None,
        is_active=True,
    )
    service_bad = AuthenticationService(
        _DummyVerifier(_claims(user_id)),
        _FakeRepo((bad_role_profile, ())),
    )
    with pytest.raises(ServiceDataIntegrityError):
        service_bad.authenticate("a.b.c")

    db_down = AuthenticationService(
        _DummyVerifier(_claims(user_id)),
        _FakeRepo(OperationalError("SELECT 1", {}, Exception("down"))),
    )
    with pytest.raises(ServiceUnavailableError):
        db_down.authenticate("a.b.c")
