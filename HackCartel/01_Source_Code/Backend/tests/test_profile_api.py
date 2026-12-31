from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
import uuid

from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
import httpx
import jwt
from jwt.algorithms import ECAlgorithm
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import QueuePool

import backend.app.api.dependencies as api_dependencies
from backend.app.api.auth_dependencies import (
    get_identity_repository,
    get_jwt_verifier,
)
from backend.app.api.dependencies import get_reference_db, get_writable_db
from backend.app.core.config import Settings
from backend.app.core.exceptions import DatabaseNotConfiguredError
from backend.app.core.security import SupabaseJwksClient, SupabaseJwtVerifier
from backend.app.database.base import Base
from backend.app.main import app
from backend.app.models import Department, DepartmentMembership, Profile, Taluka
from backend.app.repositories.identity import IdentityRepository


def _setup_profile_api(tmp_path):
    priv = ec.generate_private_key(ec.SECP256R1())
    pub_jwk = json.loads(ECAlgorithm.to_jwk(priv.public_key()))
    pub_jwk.update({"kid": "prof-api-kid", "use": "sig", "alg": "ES256"})
    settings = Settings(
        _env_file=None,
        supabase_url="https://synthetic-project.supabase.co",
        supabase_jwt_issuer=None,
        supabase_jwks_url=None,
        supabase_auth_verification_mode="jwks",
        supabase_jwt_audience="authenticated",
        supabase_jwt_allowed_algorithms=["ES256", "RS256"],
    )
    verifier = SupabaseJwtVerifier(
        settings=settings,
        jwks_client=SupabaseJwksClient(
            jwks_url=settings.resolved_supabase_jwks_url,
            http_client_factory=lambda: httpx.Client(
                transport=httpx.MockTransport(
                    lambda _r: httpx.Response(200, json={"keys": [pub_jwk]})
                )
            ),
        ),
    )

    db_file = tmp_path / "profile_api_test.sqlite"
    engine = create_engine(
        f"sqlite+pysqlite:///{db_file.as_posix()}",
        poolclass=QueuePool,
        pool_size=2,
        max_overflow=0,
        execution_options={"schema_translate_map": {"app": None}},
    )

    @event.listens_for(engine, "connect")
    def _shims(dbapi_connection, _record):
        dbapi_connection.create_function(
            "btrim",
            1,
            lambda v: v.strip() if v is not None else None,
        )
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(
        engine,
        tables=[
            Department.__table__,
            Taluka.__table__,
            Profile.__table__,
            DepartmentMembership.__table__,
        ],
    )
    citizen_a = uuid.uuid4()
    citizen_b = uuid.uuid4()
    staff_id = uuid.uuid4()
    sup_id = uuid.uuid4()
    admin_id = uuid.uuid4()
    now = datetime.now(UTC)
    with Session(engine) as seed:
        seed.add_all([Taluka(name="Nanded"), Taluka(name="Mukhed")])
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
                Profile(id=citizen_a, display_name=None, platform_role="CITIZEN", preferred_language="mr", taluka_name=None, is_active=True, created_at=now, updated_at=now),
                Profile(id=citizen_b, display_name="Citizen B", platform_role="CITIZEN", preferred_language="en", taluka_name="Mukhed", is_active=True, created_at=now, updated_at=now),
                Profile(id=staff_id, display_name="Officer", platform_role="STAFF", preferred_language="mr", taluka_name=None, is_active=True, created_at=now, updated_at=now),
                Profile(id=sup_id, display_name="Supervisor", platform_role="STAFF", preferred_language="hi", taluka_name=None, is_active=True, created_at=now, updated_at=now),
                Profile(id=admin_id, display_name="Admin", platform_role="ADMIN", preferred_language="en", taluka_name=None, is_active=True, created_at=now, updated_at=now),
            ]
        )
        seed.commit()

    def _sign(sub: uuid.UUID, *, offset_exp: int = 300) -> str:
        now_ts = datetime.now(UTC)
        return jwt.encode(
            {
                "iss": settings.resolved_supabase_jwt_issuer,
                "sub": str(sub),
                "aud": "authenticated",
                "role": "authenticated",
                "iat": int((now_ts - timedelta(seconds=5)).timestamp()),
                "exp": int((now_ts + timedelta(seconds=offset_exp)).timestamp()),
                "session_id": str(uuid.uuid4()),
            },
            priv,
            algorithm="ES256",
            headers={"kid": "prof-api-kid"},
        )

    SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    return (
        engine,
        SessionLocal,
        verifier,
        _sign,
        {"citizen_a": citizen_a, "citizen_b": citizen_b, "staff": staff_id, "sup": sup_id, "admin": admin_id},
    )


def test_profile_get_patch_permissions_and_validation(tmp_path):
    engine, SessionLocal, verifier, _sign, ids = _setup_profile_api(tmp_path)

    def _repo():
        session = SessionLocal()
        try:
            yield IdentityRepository(session)
        finally:
            session.close()

    def _db():
        session = SessionLocal()
        try:
            yield session
        except BaseException:
            session.rollback()
            raise
        finally:
            session.close()

    prev = dict(app.dependency_overrides)
    app.dependency_overrides[get_jwt_verifier] = lambda: verifier
    app.dependency_overrides[get_identity_repository] = _repo
    app.dependency_overrides[get_reference_db] = _db
    app.dependency_overrides[get_writable_db] = _db
    try:
        client = TestClient(app)

        # Unauthenticated / invalid / expired / non-bearer -> 401
        assert client.get("/api/v1/profiles/me").status_code == 401
        assert client.patch("/api/v1/profiles/me", json={"display_name": "Rahul"}).status_code == 401
        assert (
            client.get(
                "/api/v1/profiles/me",
                headers={"Authorization": f"Bearer {_sign(ids['citizen_a'], offset_exp=-600)}"},
            ).status_code
            == 401
        )
        assert client.get("/api/v1/profiles/me", headers={"Authorization": "Basic abc"}).status_code == 401

        # Non-citizen roles denied 403
        for role_key in ("staff", "sup", "admin"):
            hdr = {"Authorization": f"Bearer {_sign(ids[role_key])}"}
            assert client.get("/api/v1/profiles/me", headers=hdr).status_code == 403
            assert client.patch("/api/v1/profiles/me", headers=hdr, json={"display_name": "X"}).status_code == 403

        # Citizen A lifecycle: GET incomplete -> PATCH partial -> PATCH taluka -> GET complete
        hdr_a = {"Authorization": f"Bearer {_sign(ids['citizen_a'])}", "Origin": "http://localhost:5173"}
        r_g1 = client.get("/api/v1/profiles/me", headers=hdr_a)
        assert r_g1.status_code == 200
        assert r_g1.headers.get("cache-control") == "no-store, private"
        assert r_g1.headers.get("access-control-allow-origin") == "http://localhost:5173"
        assert r_g1.json()["profile_complete"] is False
        assert r_g1.json()["missing_fields"] == ["display_name", "taluka_name"]

        # Reject invalid body, unauthorized fields, query overrides
        assert client.patch("/api/v1/profiles/me", headers=hdr_a, json={}).status_code == 422
        assert client.patch("/api/v1/profiles/me", headers=hdr_a, json={"display_name": "Rahul", "platform_role": "ADMIN"}).status_code == 422
        assert client.patch("/api/v1/profiles/me", headers=hdr_a, json={"taluka_name": "Unknown"}).status_code == 422
        assert client.get(f"/api/v1/profiles/me?user_id={ids['citizen_b']}", headers=hdr_a).status_code == 422

        # Citizen B remained untouched
        hdr_b = {"Authorization": f"Bearer {_sign(ids['citizen_b'])}"}
        assert client.get("/api/v1/profiles/me", headers=hdr_b).json()["display_name"] == "Citizen B"

        r_p1 = client.patch(
            "/api/v1/profiles/me",
            headers=hdr_a,
            json={"display_name": "  संजय पाटील  ", "taluka_name": "  nanded  "},
        )
        assert r_p1.status_code == 200
        body = r_p1.json()
        assert body["user_id"] == str(ids["citizen_a"])
        assert body["display_name"] == "संजय पाटील"
        assert body["taluka_name"] == "Nanded"
        assert body["profile_complete"] is True
        assert body["missing_fields"] == []

        # CORS preflight supports PATCH
        pre = client.options(
            "/api/v1/profiles/me",
            headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "PATCH"},
        )
        assert pre.status_code == 200
        assert "PATCH" in pre.headers.get("access-control-allow-methods", "")

        # Existing /auth/me remains functional
        r_auth_me = client.get("/api/v1/auth/me", headers=hdr_a)
        assert r_auth_me.status_code == 200
        assert r_auth_me.json()["user_id"] == str(ids["citizen_a"])
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(prev)
        engine.dispose()


def test_profile_db_unavailable_and_422_never_acquires_writable_db(tmp_path, monkeypatch):
    engine, SessionLocal, verifier, _sign, ids = _setup_profile_api(tmp_path)
    write_calls = []

    def _repo():
        session = SessionLocal()
        try:
            yield IdentityRepository(session)
        finally:
            session.close()

    def _fail_db():
        write_calls.append(True)
        raise DatabaseNotConfiguredError("DATABASE_URL missing")

    prev = dict(app.dependency_overrides)
    app.dependency_overrides[get_jwt_verifier] = lambda: verifier
    app.dependency_overrides[get_identity_repository] = _repo
    monkeypatch.setattr(api_dependencies, "get_session_factory", _fail_db)
    try:
        client = TestClient(app)
        hdr_a = {"Authorization": f"Bearer {_sign(ids['citizen_a'])}"}
        # Schema 422 rejects BEFORE writable DB acquisition
        r_bad = client.patch("/api/v1/profiles/me", headers=hdr_a, json={"platform_role": "ADMIN"})
        assert r_bad.status_code == 422
        assert write_calls == []

        # Valid request against unavailable DB -> 503
        r_503 = client.patch("/api/v1/profiles/me", headers=hdr_a, json={"display_name": "Rahul"})
        assert r_503.status_code == 503
        assert len(write_calls) == 1
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(prev)
        engine.dispose()


def test_openapi_documents_citizen_profiles_and_preserves_existing_routes():
    client = TestClient(app)
    spec = client.get("/openapi.json").json()
    for method in ("get", "patch"):
        op = spec["paths"]["/api/v1/profiles/me"][method]
        assert "Citizen Profiles" in op["tags"]
        assert {"HTTPBearer": []} in op["security"]
    assert spec["paths"]["/api/v1/profiles/me"]["get"]["operationId"] == "getCitizenProfile"
    assert spec["paths"]["/api/v1/profiles/me"]["patch"]["operationId"] == "updateCitizenProfile"
    assert "/api/v1/auth/me" in spec["paths"]
    assert "/api/v1/categories" in spec["paths"]
