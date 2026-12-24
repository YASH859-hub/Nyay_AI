from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
import uuid

import pytest

from backend.app.core.exceptions import AuthorizationError
from backend.app.repositories.pagination import (
    RepositoryDatabaseError,
    RepositoryIntegrityError,
    RepositoryUnavailableError,
)
from backend.app.repositories.profile import CitizenProfileUpdateResult
from backend.app.schemas.auth import (
    AuthenticatedUserContext,
    DepartmentMembershipSummary,
)
from backend.app.schemas.identity import (
    DepartmentRole,
    PlatformRole,
    PreferredLanguage,
)
from backend.app.schemas.profile import CitizenProfileUpdateRequest
from backend.app.services.exceptions import (
    ServiceDataIntegrityError,
    ServiceUnavailableError,
    ServiceValidationError,
)
from backend.app.services.profile import ProfileService


def _ctx(*, role: PlatformRole = PlatformRole.CITIZEN, is_active: bool = True, memberships=()):
    return AuthenticatedUserContext(
        user_id=uuid.uuid4(),
        display_name=None,
        platform_role=role,
        preferred_language=PreferredLanguage.MARATHI,
        taluka_name=None,
        is_active=is_active,
        department_memberships=memberships,
    )


class _FakeProfileRepo:
    def __init__(self, row=None, *, exc=None, commit_exc=None, update_result=None):
        self.row = row
        self.exc = exc
        self.commit_exc = commit_exc
        self.update_result = update_result
        self.commits = 0
        self.last_updates = None

    def get_profile_by_id(self, user_id):
        if self.exc:
            raise self.exc
        if self.row and self.row.id == user_id:
            return self.row
        return None

    def update_citizen_profile(self, user_id, *, updates):
        if self.exc:
            raise self.exc
        self.last_updates = dict(updates)
        if self.update_result is not None:
            return self.update_result
        for key, value in updates.items():
            setattr(self.row, key, value)
        return CitizenProfileUpdateResult(status="updated", profile=self.row)

    def commit(self):
        if self.commit_exc:
            raise self.commit_exc
        self.commits += 1


class _FakeTalukaRepo:
    def __init__(self, mapping=None):
        self.mapping = mapping or {"nanded": "Nanded", "mukhed": "Mukhed"}

    def get_by_name(self, name: str):
        canonical = self.mapping.get(name.strip().lower())
        return SimpleNamespace(name=canonical) if canonical else None


def test_get_my_profile_incomplete_and_complete():
    ctx = _ctx()
    row = SimpleNamespace(
        id=ctx.user_id,
        display_name=None,
        platform_role="CITIZEN",
        preferred_language="mr",
        taluka_name=None,
        is_active=True,
    )
    service = ProfileService(_FakeProfileRepo(row), _FakeTalukaRepo())
    incomplete = service.get_my_profile(ctx)
    assert incomplete.profile_complete is False
    assert incomplete.missing_fields == ("display_name", "taluka_name")

    row.display_name = "आयशा शेख"
    row.taluka_name = "nanded"
    complete = service.get_my_profile(ctx)
    assert complete.profile_complete is True
    assert complete.taluka_name == "Nanded"
    assert complete.missing_fields == ()


def test_update_my_profile_partial_updates_and_canonical_taluka():
    ctx = _ctx()
    row = SimpleNamespace(
        id=ctx.user_id,
        display_name=None,
        platform_role="CITIZEN",
        preferred_language="mr",
        taluka_name=None,
        is_active=True,
    )
    repo = _FakeProfileRepo(row)
    service = ProfileService(repo, _FakeTalukaRepo())

    res1 = service.update_my_profile(ctx, CitizenProfileUpdateRequest(display_name="  Rahul Patil  "))
    assert res1.display_name == "Rahul Patil"
    assert res1.preferred_language == PreferredLanguage.MARATHI
    assert res1.taluka_name is None
    assert res1.profile_complete is False
    assert repo.commits == 1

    res2 = service.update_my_profile(
        ctx,
        CitizenProfileUpdateRequest(preferred_language="hi", taluka_name="  nanded  "),
    )
    assert res2.display_name == "Rahul Patil"
    assert res2.preferred_language == PreferredLanguage.HINDI
    assert res2.taluka_name == "Nanded"
    assert res2.profile_complete is True
    assert repo.commits == 2


def test_unchanged_update_skips_commit_and_unknown_taluka_rejected():
    ctx = _ctx()
    row = SimpleNamespace(
        id=ctx.user_id,
        display_name="Rahul Patil",
        platform_role="CITIZEN",
        preferred_language="mr",
        taluka_name="Nanded",
        is_active=True,
    )
    repo = _FakeProfileRepo(
        row,
        update_result=CitizenProfileUpdateResult(status="unchanged", profile=row),
    )
    service = ProfileService(repo, _FakeTalukaRepo())
    unchanged = service.update_my_profile(ctx, CitizenProfileUpdateRequest(display_name="Rahul Patil"))
    assert unchanged.profile_complete is True
    assert repo.commits == 0

    with pytest.raises(ServiceValidationError):
        service.update_my_profile(ctx, CitizenProfileUpdateRequest(taluka_name="Unknown"))


def test_staff_admin_inactive_and_missing_profile_rejected():
    service = ProfileService(_FakeProfileRepo(None), _FakeTalukaRepo())
    with pytest.raises(AuthorizationError):
        service.get_my_profile(_ctx())
    with pytest.raises(AuthorizationError):
        service.get_my_profile(_ctx(is_active=False))
    with pytest.raises(AuthorizationError):
        service.get_my_profile(
            _ctx(
                role=PlatformRole.STAFF,
                memberships=(DepartmentMembershipSummary(department_id="D001", department_role=DepartmentRole.OFFICER),),
            )
        )
    with pytest.raises(AuthorizationError):
        service.get_my_profile(_ctx(role=PlatformRole.ADMIN))


def test_service_translates_availability_and_commit_and_integrity_errors():
    ctx = _ctx()
    row = SimpleNamespace(
        id=ctx.user_id,
        display_name=None,
        platform_role="CITIZEN",
        preferred_language="mr",
        taluka_name=None,
        is_active=True,
    )
    with pytest.raises(ServiceUnavailableError):
        ProfileService(
            _FakeProfileRepo(row, exc=RepositoryUnavailableError("down")),
            _FakeTalukaRepo(),
        ).get_my_profile(ctx)

    with pytest.raises(ServiceUnavailableError):
        ProfileService(
            _FakeProfileRepo(row, commit_exc=RepositoryUnavailableError("commit down")),
            _FakeTalukaRepo(),
        ).update_my_profile(ctx, CitizenProfileUpdateRequest(display_name="Rahul"))

    with pytest.raises(ServiceDataIntegrityError):
        ProfileService(
            _FakeProfileRepo(row, exc=RepositoryIntegrityError("fk")),
            _FakeTalukaRepo(),
        ).update_my_profile(ctx, CitizenProfileUpdateRequest(display_name="Rahul"))

    with pytest.raises(RepositoryDatabaseError):
        ProfileService(
            _FakeProfileRepo(row, exc=RepositoryDatabaseError("bad sql")),
            _FakeTalukaRepo(),
        ).get_my_profile(ctx)
