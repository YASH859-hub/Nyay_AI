from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
from types import SimpleNamespace
import uuid

from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import APIRouter, Depends, FastAPI
from fastapi.testclient import TestClient
import httpx
import jwt
from jwt.algorithms import ECAlgorithm
import pytest

import backend.app.api.auth_dependencies as auth_dependencies
import backend.app.api.dependencies as api_dependencies
from backend.app.api.auth_dependencies import (
    get_identity_repository,
    get_jwt_verifier,
    require_admin,
    require_any_department_role,
    require_citizen,
    require_department_membership,
    require_department_officer,
    require_department_supervisor,
    require_staff,
)
from backend.app.api.exception_handlers import register_auth_exception_handlers
from backend.app.core.config import Settings
from backend.app.core.exceptions import DatabaseNotConfiguredError
from backend.app.core.security import SupabaseJwksClient, SupabaseJwtVerifier
from backend.app.main import app


def _make_key_and_token(*, sub: uuid.UUID, offset_exp: int = 300, role: str = "authenticated", priv=None):
    priv = priv or ec.generate_private_key(ec.SECP256R1())
    pub_jwk = json.loads(ECAlgorithm.to_jwk(priv.public_key()))
    pub_jwk.update({"kid": "api-kid-1", "use": "sig", "alg": "ES256"})
    now = datetime.now(UTC)
    claims = {
        "iss": "https://synthetic-project.supabase.co/auth/v1",
        "sub": str(sub),
        "aud": "authenticated",
        "role": role,
        "iat": int((now - timedelta(seconds=10)).timestamp()),
        "exp": int((now + timedelta(seconds=offset_exp)).timestamp()),
        "session_id": str(uuid.uuid4()),
        "user_metadata": {"platform_role": "ADMIN"},
    }
    token = jwt.encode(claims, priv, algorithm="ES256", headers={"kid": "api-kid-1"})
    settings = Settings(
        _env_file=None,
        supabase_url="https://synthetic-project.supabase.co",
        supabase_jwt_issuer=None,
        supabase_jwks_url=None,
        supabase_publishable_key=None,
        supabase_secret_key=None,
        supabase_auth_verification_mode="jwks",
        supabase_jwt_audience="authenticated",
        supabase_jwt_allowed_algorithms=["ES256", "RS256"],
    )
    jwks_client = SupabaseJwksClient(
        jwks_url=settings.resolved_supabase_jwks_url,
        http_client_factory=lambda: httpx.Client(
            transport=httpx.MockTransport(
                lambda _r: httpx.Response(200, json={"keys": [pub_jwk]})
            )
        ),
    )
    verifier = SupabaseJwtVerifier(settings=settings, jwks_client=jwks_client)
    return verifier, token


class _StubIdentityRepo:
    def __init__(self, records_by_id: dict):
        self._records = records_by_id

    def get_profile_with_active_memberships(self, user_id):
        return self._records.get(user_id)


@pytest.fixture
def db_guard(monkeypatch):
    calls = []

    def fail_db(*_args, **_kwargs):
        calls.append(True)
        raise DatabaseNotConfiguredError("DATABASE_URL is not configured.")

    monkeypatch.setattr(api_dependencies, "get_session_factory", fail_db)
    return calls


def test_me_requires_bearer_token_without_touching_database(db_guard):
    client = TestClient(app)

    missing = client.get(
        "/api/v1/auth/me",
        headers={"Origin": "http://localhost:5173"},
    )
    assert missing.status_code == 401
    assert missing.headers.get("www-authenticate") == "Bearer"
    assert missing.headers.get("access-control-allow-origin") == "http://localhost:5173"
    assert missing.json()["error"]["code"] == "AUTHENTICATION_REQUIRED"

    wrong_scheme = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": "Basic dXNlcjpwYXNz"},
    )
    assert wrong_scheme.status_code == 401
    assert wrong_scheme.headers.get("www-authenticate") == "Bearer"

    malformed = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": "Bearer not-a-jwt"},
    )
    assert malformed.status_code == 401
    assert malformed.headers.get("www-authenticate") == "Bearer"
    assert db_guard == []


def test_me_fails_closed_503_when_auth_not_configured(monkeypatch, db_guard):
    from scripts.verify_auth import (
        build_synthetic_es256_token,
        build_unconfigured_auth_settings,
    )

    monkeypatch.setenv("SUPABASE_URL", "https://auth-test.invalid")
    monkeypatch.setenv("SUPABASE_JWT_ISSUER", "https://auth-test.invalid/auth/v1")
    monkeypatch.setenv(
        "SUPABASE_JWKS_URL",
        "https://auth-test.invalid/auth/v1/.well-known/jwks.json",
    )
    auth_dependencies.reset_jwt_verifier_cache()
    monkeypatch.setattr(
        auth_dependencies,
        "get_settings",
        build_unconfigured_auth_settings,
    )
    outbound_calls = []
    orig_send = httpx.Client.send

    def _guarded_send(self_client, request, *args, **kwargs):
        if request.url.host != "testserver":
            outbound_calls.append(request.url.host)
            raise AssertionError("External HTTP request should not happen.")
        return orig_send(self_client, request, *args, **kwargs)

    monkeypatch.setattr(httpx.Client, "send", _guarded_send)
    synthetic_token, _ = build_synthetic_es256_token()

    client = TestClient(app)
    res_missing = client.get("/api/v1/auth/me")
    assert res_missing.status_code == 401
    assert res_missing.headers.get("www-authenticate") == "Bearer"

    res = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {synthetic_token}"},
    )
    assert res.status_code == 503
    assert res.json()["error"]["code"] == "AUTH_SERVICE_UNAVAILABLE"
    assert synthetic_token not in res.text
    assert db_guard == []
    assert outbound_calls == []
    auth_dependencies.reset_jwt_verifier_cache()


def test_me_returns_sanitized_profile_and_cache_headers():
    user_id = uuid.uuid4()
    verifier, token = _make_key_and_token(sub=user_id)
    profile = SimpleNamespace(
        id=user_id,
        display_name="Citizen User",
        platform_role="CITIZEN",
        preferred_language="mr",
        taluka_name="Mukhed",
        is_active=True,
    )
    repo = _StubIdentityRepo({user_id: (profile, ())})

    previous = dict(app.dependency_overrides)
    app.dependency_overrides[get_jwt_verifier] = lambda: verifier
    app.dependency_overrides[get_identity_repository] = lambda: repo
    try:
        client = TestClient(app)
        res = client.get(
            "/api/v1/auth/me",
            headers={
                "Authorization": f"Bearer {token}",
                "Origin": "http://localhost:5173",
            },
        )
        assert res.status_code == 200
        assert res.headers.get("cache-control") == "no-store, private"
        assert res.headers.get("pragma") == "no-cache"
        assert "Authorization" in res.headers.get("vary", "")
        assert res.headers.get("access-control-allow-origin") == "http://localhost:5173"
        body = res.json()
        assert set(body.keys()) == {
            "user_id",
            "display_name",
            "platform_role",
            "preferred_language",
            "taluka_name",
            "is_active",
            "department_memberships",
        }
        assert body["user_id"] == str(user_id)
        assert body["platform_role"] == "CITIZEN"
        assert body["department_memberships"] == []
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous)


def test_me_denies_missing_or_inactive_profile_with_403():
    user_id = uuid.uuid4()
    inactive_id = uuid.uuid4()
    verifier, token = _make_key_and_token(sub=user_id)
    repo = _StubIdentityRepo(
        {
            inactive_id: (
                SimpleNamespace(
                    id=inactive_id,
                    display_name="Inactive",
                    platform_role="STAFF",
                    preferred_language="en",
                    taluka_name=None,
                    is_active=False,
                ),
                (),
            )
        }
    )

    previous = dict(app.dependency_overrides)
    app.dependency_overrides[get_jwt_verifier] = lambda: verifier
    app.dependency_overrides[get_identity_repository] = lambda: repo
    try:
        client = TestClient(app)
        res = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert res.status_code == 403
        assert res.json()["error"]["code"] == "AUTHORIZATION_DENIED"
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous)


def test_composable_rbac_dependencies_enforced_per_request():
    test_app = FastAPI()
    register_auth_exception_handlers(test_app)
    router = APIRouter(prefix="/rbac")

    @router.get("/citizen")
    def _citizen(u=Depends(require_citizen)):
        return {"role": u.platform_role}

    @router.get("/staff")
    def _staff(u=Depends(require_staff)):
        return {"role": u.platform_role}

    @router.get("/admin")
    def _admin(u=Depends(require_admin)):
        return {"role": u.platform_role}

    @router.get("/departments/{department_id}/member")
    def _dept_member(department_id: str, u=Depends(require_department_membership())):
        return {"dept": department_id, "user_id": str(u.user_id)}

    @router.get("/departments/{department_id}/officer")
    def _dept_officer(department_id: str, u=Depends(require_department_officer())):
        return {"dept": department_id}

    @router.get("/departments/{department_id}/supervisor")
    def _dept_sup(department_id: str, u=Depends(require_department_supervisor())):
        return {"dept": department_id}

    @router.get("/any-dept")
    def _any_dept(u=Depends(require_any_department_role())):
        return {"user_id": str(u.user_id)}

    test_app.include_router(router)

    user_id = uuid.uuid4()
    verifier, token = _make_key_and_token(sub=user_id)
    records = {
        user_id: (
            SimpleNamespace(
                id=user_id,
                display_name="Staff User",
                platform_role="STAFF",
                preferred_language="mr",
                taluka_name=None,
                is_active=True,
            ),
            (
                SimpleNamespace(
                    department_id="D001",
                    department_role="OFFICER",
                    is_active=True,
                ),
            ),
        )
    }
    test_app.dependency_overrides[get_jwt_verifier] = lambda: verifier
    test_app.dependency_overrides[get_identity_repository] = lambda: _StubIdentityRepo(records)

    client = TestClient(test_app)
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get("/rbac/staff", headers=headers).status_code == 200
    assert client.get("/rbac/citizen", headers=headers).status_code == 403
    assert client.get("/rbac/admin", headers=headers).status_code == 403
    assert client.get("/rbac/departments/D001/member", headers=headers).status_code == 200
    assert client.get("/rbac/departments/D001/officer", headers=headers).status_code == 200
    assert client.get("/rbac/departments/D001/supervisor", headers=headers).status_code == 403
    assert client.get("/rbac/departments/D002/member", headers=headers).status_code == 403
    assert client.get("/rbac/any-dept", headers=headers).status_code == 200

    # Role demotion / deactivation takes effect immediately on next request (no role cache)
    records[user_id] = (
        SimpleNamespace(
            id=user_id,
            display_name="Demoted Citizen",
            platform_role="CITIZEN",
            preferred_language="mr",
            taluka_name=None,
            is_active=True,
        ),
        (),
    )
    assert client.get("/rbac/staff", headers=headers).status_code == 403
    assert client.get("/rbac/citizen", headers=headers).status_code == 200
    assert client.get("/rbac/any-dept", headers=headers).status_code == 403


def test_public_health_endpoint_remains_unauthenticated():
    client = TestClient(app)
    assert client.get("/health").status_code == 200


def test_configured_invalid_or_expired_jwt_returns_401(db_guard):
    user_id = uuid.uuid4()
    verifier, expired_token = _make_key_and_token(sub=user_id, offset_exp=-600)
    _, anon_token = _make_key_and_token(sub=user_id, role="anon")
    previous = dict(app.dependency_overrides)
    app.dependency_overrides[get_jwt_verifier] = lambda: verifier
    try:
        client = TestClient(app)
        r_exp = client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {expired_token}"},
        )
        assert r_exp.status_code == 401
        assert r_exp.headers.get("www-authenticate") == "Bearer"

        r_anon = client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {anon_token}"},
        )
        assert r_anon.status_code == 401
        assert r_anon.headers.get("www-authenticate") == "Bearer"
        assert db_guard == []
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous)


def test_me_db_operational_failures_return_503_release_session_and_recover(
    monkeypatch,
    tmp_path,
):
    # DB-REG-04, DB-REG-05, DB-REG-08, DB-REG-09, DB-REG-10, DB-REG-11, DB-REG-12, DB-REG-13, DB-REG-15
    from sqlalchemy import create_engine, event
    from sqlalchemy.exc import OperationalError, ProgrammingError
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import QueuePool

    from backend.app.database.base import Base
    from backend.app.models import Department, DepartmentMembership, Profile, Taluka
    from backend.app.repositories.identity import IdentityRepository

    user_id = uuid.uuid4()
    staff_no_dept_id = uuid.uuid4()
    shared_priv = ec.generate_private_key(ec.SECP256R1())
    verifier, staff_token = _make_key_and_token(sub=user_id, priv=shared_priv)
    _, staff_no_dept_token = _make_key_and_token(sub=staff_no_dept_id, priv=shared_priv)

    db_file = tmp_path / "auth_fault_test.sqlite"
    engine = create_engine(
        f"sqlite+pysqlite:///{db_file.as_posix()}",
        poolclass=QueuePool,
        pool_size=1,
        max_overflow=0,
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
    with Session(engine) as seed:
        seed.add(
            Department(
                department_id="D001",
                department_name="Dept One",
                service_scope="District",
                jurisdiction_type="District-wide",
                jurisdiction_mapping="All talukas",
                is_real_contact=False,
            )
        )
        seed.add_all(
            [
                Profile(
                    id=user_id,
                    display_name="Staff Officer",
                    platform_role="STAFF",
                    preferred_language="mr",
                    taluka_name=None,
                    is_active=True,
                    created_at=now,
                    updated_at=now,
                ),
                Profile(
                    id=staff_no_dept_id,
                    display_name="Staff No Depts",
                    platform_role="STAFF",
                    preferred_language="en",
                    taluka_name=None,
                    is_active=True,
                    created_at=now,
                    updated_at=now,
                ),
            ]
        )
        seed.flush()
        seed.add(
            DepartmentMembership(
                id=uuid.uuid4(),
                user_id=user_id,
                department_id="D001",
                department_role="OFFICER",
                is_active=True,
                created_at=now,
                updated_at=now,
            )
        )
        seed.commit()

    rollback_count = 0
    close_count = 0

    def _tracked_repo():
        nonlocal rollback_count, close_count
        session = Session(engine)
        try:
            yield IdentityRepository(session)
        except BaseException:
            session.rollback()
            rollback_count += 1
            raise
        finally:
            session.close()
            close_count += 1

    previous = dict(app.dependency_overrides)
    app.dependency_overrides[get_jwt_verifier] = lambda: verifier
    app.dependency_overrides[get_identity_repository] = _tracked_repo
    try:
        client = TestClient(app, raise_server_exceptions=False)

        # DB-REG-04 & DB-REG-09: Profile Session.execute OperationalError -> 503
        orig_execute = Session.execute
        profile_injected = []

        def _fail_profile(self, statement, *args, **kwargs):
            if "profiles" in str(statement):
                profile_injected.append(True)
                raise OperationalError("SELECT", {}, Exception("CANARY_DB_SECRET_HOST"))
            return orig_execute(self, statement, *args, **kwargs)

        monkeypatch.setattr(Session, "execute", _fail_profile)
        r_prof = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {staff_token}"})
        assert profile_injected == [True]
        assert r_prof.status_code == 503
        assert r_prof.json()["error"]["code"] == "SERVICE_UNAVAILABLE"
        assert "CANARY_DB_SECRET_HOST" not in r_prof.text
        assert "user_id" not in r_prof.json()
        assert engine.pool.checkedout() == 0
        monkeypatch.undo()

        # DB-REG-05: Membership Session.scalars OperationalError -> 503
        orig_scalars = Session.scalars
        membership_injected = []

        def _fail_membership(self, statement, *args, **kwargs):
            if "department_memberships" in str(statement):
                membership_injected.append(True)
                raise OperationalError("SELECT", {}, Exception("CANARY_MEMBERSHIP_SQL"))
            return orig_scalars(self, statement, *args, **kwargs)

        monkeypatch.setattr(Session, "scalars", _fail_membership)
        r_mem = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {staff_token}"})
        assert membership_injected == [True]
        assert r_mem.status_code == 503
        assert r_mem.json()["error"]["code"] == "SERVICE_UNAVAILABLE"
        assert "CANARY_MEMBERSHIP_SQL" not in r_mem.text
        assert "user_id" not in r_mem.json()
        assert rollback_count >= 2
        assert close_count >= 2
        assert engine.pool.checkedout() == 0
        monkeypatch.undo()

        # DB-REG-10: ProgrammingError remains HTTP 500 (distinct from 503)
        def _fail_prog(self, statement, *args, **kwargs):
            if "profiles" in str(statement):
                raise ProgrammingError("SELECT", {}, Exception("CANARY_BAD_SQL"))
            return orig_execute(self, statement, *args, **kwargs)

        monkeypatch.setattr(Session, "execute", _fail_prog)
        r_prog = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {staff_token}"})
        assert r_prog.status_code == 500
        assert r_prog.json()["error"]["code"] == "INTERNAL_SERVER_ERROR"
        assert "CANARY_BAD_SQL" not in r_prog.text
        assert engine.pool.checkedout() == 0
        monkeypatch.undo()

        # DB-REG-11 & DB-REG-15: After faults removed, valid staff & no-dept staff return 200
        r_ok = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {staff_token}"})
        assert r_ok.status_code == 200
        assert r_ok.json()["user_id"] == str(user_id)
        assert r_ok.json()["department_memberships"] == [
            {"department_id": "D001", "department_role": "OFFICER"}
        ]
        r_no_dept = client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {staff_no_dept_token}"},
        )
        assert r_no_dept.status_code == 200
        assert r_no_dept.json()["department_memberships"] == []
        assert engine.pool.checkedout() == 0

        # DB-REG-08: Pre-query database connection failure returns 503
        app.dependency_overrides.pop(get_identity_repository, None)

        def _connect_down():
            raise OperationalError("CONNECT", {}, Exception("CANARY_CONNECT_DOWN"))

        monkeypatch.setattr(api_dependencies, "get_session_factory", _connect_down)
        r_conn = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {staff_token}"})
        assert r_conn.status_code == 503
        assert r_conn.json()["error"]["code"] == "SERVICE_UNAVAILABLE"
        assert "CANARY_CONNECT_DOWN" not in r_conn.text

        # DB-REG-13: Public health endpoint still works
        assert client.get("/health").status_code == 200
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous)
        engine.dispose()
