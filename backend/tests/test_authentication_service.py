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


def test_real_repository_operational_and_programming_error_classification(monkeypatch):
    from sqlalchemy import create_engine, event
    from sqlalchemy.exc import IntegrityError, ProgrammingError
    from sqlalchemy.orm import Session

    from backend.app.database.base import Base
    from backend.app.models import Department, DepartmentMembership, Profile, Taluka
    from backend.app.repositories.identity import IdentityRepository
    from backend.app.repositories.pagination import RepositoryDatabaseError

    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        execution_options={"schema_translate_map": {"app": None}},
    )

    @event.listens_for(engine, "connect")
    def _sqlite_shims(dbapi_connection, _record):
        dbapi_connection.create_function(
            "btrim",
            1,
            lambda v: v.strip() if v is not None else None,
        )

    Base.metadata.create_all(
        engine,
        tables=[
            Department.__table__,
            Taluka.__table__,
            Profile.__table__,
            DepartmentMembership.__table__,
        ],
    )
    now = datetime.now(UTC)
    staff_no_dept_id = uuid.uuid4()
    with Session(engine) as seed_session:
        seed_session.add(
            Profile(
                id=staff_no_dept_id,
                display_name="Staff Without Depts",
                platform_role="STAFF",
                preferred_language="mr",
                taluka_name=None,
                is_active=True,
                created_at=now,
                updated_at=now,
            )
        )
        seed_session.commit()

    with Session(engine) as session:
        repo = IdentityRepository(session)
        service = AuthenticationService(_DummyVerifier(_claims(staff_no_dept_id)), repo)

        # DB-REG-01 & DB-REG-15: Normal staff lookup with 0 memberships succeeds cleanly
        ok_ctx = service.authenticate("a.b.c")
        assert ok_ctx.user_id == staff_no_dept_id
        assert ok_ctx.platform_role == PlatformRole.STAFF
        assert ok_ctx.department_memberships == ()

        # DB-REG-02: OperationalError during profile Session.execute -> ServiceUnavailableError
        orig_execute = Session.execute

        def _fail_profile(self, statement, *args, **kwargs):
            if "profiles" in str(statement):
                raise OperationalError("SELECT", {}, Exception("CANARY_PROFILE_DOWN"))
            return orig_execute(self, statement, *args, **kwargs)

        monkeypatch.setattr(Session, "execute", _fail_profile)
        with pytest.raises(ServiceUnavailableError) as profile_exc:
            service.authenticate("a.b.c")
        assert "CANARY_PROFILE_DOWN" not in str(profile_exc.value)
        monkeypatch.undo()

        # DB-REG-03 & DB-REG-15: OperationalError during membership Session.scalars -> ServiceUnavailableError
        orig_scalars = Session.scalars

        def _fail_membership(self, statement, *args, **kwargs):
            if "department_memberships" in str(statement):
                raise OperationalError("SELECT", {}, Exception("CANARY_MEMBERSHIP_DOWN"))
            return orig_scalars(self, statement, *args, **kwargs)

        monkeypatch.setattr(Session, "scalars", _fail_membership)
        with pytest.raises(ServiceUnavailableError) as membership_exc:
            service.authenticate("a.b.c")
        assert "CANARY_MEMBERSHIP_DOWN" not in str(membership_exc.value)
        monkeypatch.undo()

        # DB-REG-10: ProgrammingError & IntegrityError remain distinct from availability errors
        def _fail_programming(self, statement, *args, **kwargs):
            raise ProgrammingError("SELECT", {}, Exception("bad column"))

        monkeypatch.setattr(Session, "execute", _fail_programming)
        with pytest.raises(RepositoryDatabaseError):
            service.authenticate("a.b.c")
        monkeypatch.undo()

        def _fail_integrity(self, statement, *args, **kwargs):
            raise IntegrityError("SELECT", {}, Exception("constraint"))

        monkeypatch.setattr(Session, "execute", _fail_integrity)
        with pytest.raises(ServiceDataIntegrityError):
            service.authenticate("a.b.c")
        monkeypatch.undo()

    engine.dispose()
