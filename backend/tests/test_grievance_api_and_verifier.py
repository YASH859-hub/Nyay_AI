from __future__ import annotations

from datetime import UTC, datetime, timedelta
import io
import json
import uuid

from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
import httpx
import jwt
from jwt.algorithms import ECAlgorithm
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import backend.app.api.auth_dependencies as auth_dependencies
import backend.app.api.dependencies as api_dependencies
from backend.app.core.config import Settings
from backend.app.core.exceptions import DatabaseNotConfiguredError
from backend.app.core.security import SupabaseJwksClient, SupabaseJwtVerifier
from backend.app.database.base import Base
from backend.app.main import app
from backend.app.models import (
    Department,
    DepartmentMembership,
    Grievance,
    GrievanceCategory,
    GrievanceEvent,
    Profile,
    Taluka,
)
from backend.app.repositories.identity import IdentityRepository
import scripts.verify_grievances as verify_grievances_module
from scripts.verify_grievances import (
    DOCKER_MANDATORY_CHECKS,
    HOSTED_MANDATORY_CHECKS,
    OFFLINE_MANDATORY_CHECKS,
    VerificationResults,
    verify_grievances,
)


def _setup_sqlite_api(monkeypatch):
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
        execution_options={"schema_translate_map": {"app": None}},
    )

    @event.listens_for(engine, "connect")
    def _sqlite_shims(dbapi_connection, _record):
        dbapi_connection.create_function("btrim", 1, lambda v: v.strip() if v is not None else None)
        dbapi_connection.create_function("gen_random_uuid", 0, lambda: uuid.uuid4().hex)

    Base.metadata.create_all(
        engine,
        tables=[
            Taluka.__table__,
            Department.__table__,
            GrievanceCategory.__table__,
            Profile.__table__,
            DepartmentMembership.__table__,
            Grievance.__table__,
            GrievanceEvent.__table__,
        ],
    )

    ids = {
        "citizen_a": uuid.uuid4(),
        "citizen_b": uuid.uuid4(),
        "citizen_incomplete": uuid.uuid4(),
        "citizen_inactive": uuid.uuid4(),
        "officer_d001": uuid.uuid4(),
        "supervisor_d001": uuid.uuid4(),
        "officer_d017": uuid.uuid4(),
        "staff_no_dept": uuid.uuid4(),
        "staff_inactive_membership": uuid.uuid4(),
        "admin": uuid.uuid4(),
    }
    now = datetime.now(UTC)
    with Session(engine) as seed:
        seed.add_all([Taluka(name="Nanded"), Taluka(name="Mukhed")])
        seed.add_all(
            [
                Department(
                    department_id="D001",
                    department_name="Public Works Department",
                    service_scope="District",
                    jurisdiction_type="District-wide",
                    jurisdiction_mapping="All 2 talukas: Nanded; Mukhed",
                    is_real_contact=False,
                ),
                Department(
                    department_id="D017",
                    department_name="District Women Support Cell",
                    service_scope="District",
                    jurisdiction_type="District-wide",
                    jurisdiction_mapping="All 2 talukas: Nanded; Mukhed",
                    is_real_contact=False,
                ),
            ]
        )
        seed.add_all(
            [
                GrievanceCategory(
                    category_id="C001",
                    category="Roads",
                    subcategory="Potholes",
                    responsible_department_id="D001",
                    responsible_department="Public Works Department",
                    default_assignee="Duty Officer",
                    sla_days=5,
                    sensitive=False,
                    identity_hiding=False,
                    default_priority="HIGH",
                    auto_resolution_allowed=True,
                    policy_note="Note",
                ),
                GrievanceCategory(
                    category_id="C017",
                    category="Women Safety",
                    subcategory="Harassment",
                    responsible_department_id="D017",
                    responsible_department="District Women Support Cell",
                    default_assignee="Duty Officer",
                    sla_days=1,
                    sensitive=True,
                    identity_hiding=True,
                    default_priority="CRITICAL",
                    auto_resolution_allowed=False,
                    policy_note="Mandatory review",
                ),
            ]
        )
        seed.add_all(
            [
                Profile(id=ids["citizen_a"], display_name="Cit A", platform_role="CITIZEN", preferred_language="mr", taluka_name="Nanded", is_active=True, created_at=now, updated_at=now),
                Profile(id=ids["citizen_b"], display_name="Cit B", platform_role="CITIZEN", preferred_language="en", taluka_name="Mukhed", is_active=True, created_at=now, updated_at=now),
                Profile(id=ids["citizen_incomplete"], display_name=None, platform_role="CITIZEN", preferred_language="mr", taluka_name=None, is_active=True, created_at=now, updated_at=now),
                Profile(id=ids["citizen_inactive"], display_name="Inact", platform_role="CITIZEN", preferred_language="en", taluka_name="Nanded", is_active=False, created_at=now, updated_at=now),
                Profile(id=ids["officer_d001"], display_name="Off 1", platform_role="STAFF", preferred_language="en", taluka_name=None, is_active=True, created_at=now, updated_at=now),
                Profile(id=ids["supervisor_d001"], display_name="Sup 1", platform_role="STAFF", preferred_language="en", taluka_name=None, is_active=True, created_at=now, updated_at=now),
                Profile(id=ids["officer_d017"], display_name="Off 17", platform_role="STAFF", preferred_language="en", taluka_name=None, is_active=True, created_at=now, updated_at=now),
                Profile(id=ids["staff_no_dept"], display_name="No Dept", platform_role="STAFF", preferred_language="en", taluka_name=None, is_active=True, created_at=now, updated_at=now),
                Profile(id=ids["staff_inactive_membership"], display_name="Inact Mem", platform_role="STAFF", preferred_language="en", taluka_name=None, is_active=True, created_at=now, updated_at=now),
                Profile(id=ids["admin"], display_name="Admin", platform_role="ADMIN", preferred_language="en", taluka_name=None, is_active=True, created_at=now, updated_at=now),
            ]
        )
        seed.add_all(
            [
                DepartmentMembership(user_id=ids["officer_d001"], department_id="D001", department_role="OFFICER", is_active=True, created_at=now, updated_at=now),
                DepartmentMembership(user_id=ids["supervisor_d001"], department_id="D001", department_role="SUPERVISOR", is_active=True, created_at=now, updated_at=now),
                DepartmentMembership(user_id=ids["officer_d017"], department_id="D017", department_role="OFFICER", is_active=True, created_at=now, updated_at=now),
                DepartmentMembership(user_id=ids["staff_inactive_membership"], department_id="D001", department_role="OFFICER", is_active=False, created_at=now, updated_at=now),
            ]
        )
        seed.commit()

    priv = ec.generate_private_key(ec.SECP256R1())
    pub_jwk = json.loads(ECAlgorithm.to_jwk(priv.public_key()))
    pub_jwk.update({"kid": "api-grievance-kid", "use": "sig", "alg": "ES256"})
    settings = Settings(
        _env_file=None,
        supabase_url="https://synthetic.supabase.co",
        supabase_auth_verification_mode="jwks",
        supabase_jwt_audience="authenticated",
        supabase_jwt_allowed_algorithms=["ES256", "RS256"],
    )
    verifier = SupabaseJwtVerifier(
        settings=settings,
        jwks_client=SupabaseJwksClient(
            jwks_url=settings.resolved_supabase_jwks_url,
            http_client_factory=lambda: httpx.Client(
                transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"keys": [pub_jwk]}))
            ),
        ),
    )

    def _sign(sub: uuid.UUID, *, expired: bool = False) -> str:
        ts = datetime.now(UTC)
        exp = ts - timedelta(seconds=120) if expired else ts + timedelta(seconds=300)
        return jwt.encode(
            {
                "iss": settings.resolved_supabase_jwt_issuer,
                "sub": str(sub),
                "aud": "authenticated",
                "role": "authenticated",
                "iat": int((ts - timedelta(seconds=60)).timestamp()),
                "exp": int(exp.timestamp()),
                "session_id": str(uuid.uuid4()),
            },
            priv,
            algorithm="ES256",
            headers={"kid": "api-grievance-kid"},
        )

    SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    def _repo_dep():
        s = SessionLocal()
        try:
            yield IdentityRepository(s)
        finally:
            s.close()

    def _db_dep():
        s = SessionLocal()
        try:
            yield s
        except BaseException:
            s.rollback()
            raise
        finally:
            s.close()

    return engine, ids, verifier, _sign, _repo_dep, _db_dep


def test_grievance_endpoints_rbac_cors_openapi_and_isolation(monkeypatch):
    engine, ids, verifier, _sign, _repo_dep, _db_dep = _setup_sqlite_api(monkeypatch)
    prev = dict(app.dependency_overrides)
    app.dependency_overrides[auth_dependencies.get_jwt_verifier] = lambda: verifier
    app.dependency_overrides[auth_dependencies.get_identity_repository] = _repo_dep
    app.dependency_overrides[api_dependencies.get_reference_db] = _db_dep
    app.dependency_overrides[api_dependencies.get_writable_db] = _db_dep

    try:
        client = TestClient(app)

        # CORS preflight allows Idempotency-Key
        cors = client.options(
            "/api/v1/grievances",
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Authorization,Content-Type,Idempotency-Key",
            },
        )
        assert cors.status_code == 200
        assert "idempotency-key" in cors.headers.get("access-control-allow-headers", "").lower()

        # Auth checks
        payload = {
            "title": "Damaged road near school",
            "description": "Large potholes on main road near school entrance.",
            "category_id": "C001",
            "taluka_name": "nanded",
            "original_language": "en",
            "location_description": "Main gate",
        }
        assert client.post("/api/v1/grievances", headers={"Idempotency-Key": str(uuid.uuid4())}, json=payload).status_code == 401
        assert client.post("/api/v1/grievances", headers={"Authorization": f"Bearer {_sign(ids['citizen_a'], expired=True)}", "Idempotency-Key": str(uuid.uuid4())}, json=payload).status_code == 401
        assert client.post("/api/v1/grievances", headers={"Authorization": f"Bearer {_sign(ids['citizen_a'])}"}, json=payload).status_code == 400
        assert client.post("/api/v1/grievances", headers={"Authorization": f"Bearer {_sign(ids['citizen_a'])}", "Idempotency-Key": "not-uuid"}, json=payload).status_code == 400
        assert client.post("/api/v1/grievances", headers={"Authorization": f"Bearer {_sign(ids['citizen_inactive'])}", "Idempotency-Key": str(uuid.uuid4())}, json=payload).status_code == 403
        assert client.post("/api/v1/grievances", headers={"Authorization": f"Bearer {_sign(ids['officer_d001'])}", "Idempotency-Key": str(uuid.uuid4())}, json=payload).status_code == 403
        assert client.post("/api/v1/grievances", headers={"Authorization": f"Bearer {_sign(ids['admin'])}", "Idempotency-Key": str(uuid.uuid4())}, json=payload).status_code == 403

        inc = client.post(
            "/api/v1/grievances",
            headers={"Authorization": f"Bearer {_sign(ids['citizen_incomplete'])}", "Idempotency-Key": str(uuid.uuid4())},
            json=payload,
        )
        assert inc.status_code == 409
        assert inc.json()["error"]["code"] == "PROFILE_INCOMPLETE"
        assert {f["field"] for f in inc.json()["error"]["fields"]} == {"display_name", "taluka_name"}

        # Invalid category and invalid taluka
        bad_cat = client.post(
            "/api/v1/grievances",
            headers={"Authorization": f"Bearer {_sign(ids['citizen_a'])}", "Idempotency-Key": str(uuid.uuid4())},
            json=payload | {"category_id": "C999"},
        )
        assert bad_cat.status_code == 422
        assert bad_cat.json()["error"]["code"] == "INVALID_CATEGORY"

        bad_tal = client.post(
            "/api/v1/grievances",
            headers={"Authorization": f"Bearer {_sign(ids['citizen_a'])}", "Idempotency-Key": str(uuid.uuid4())},
            json=payload | {"taluka_name": "UnknownCity"},
        )
        assert bad_tal.status_code == 422
        assert bad_tal.json()["error"]["code"] == "INVALID_TALUKA"

        # Successful submission + tracking + timeline + isolation
        idem = str(uuid.uuid4())
        created = client.post(
            "/api/v1/grievances",
            headers={"Authorization": f"Bearer {_sign(ids['citizen_a'])}", "Idempotency-Key": idem},
            json=payload,
        )
        assert created.status_code == 201
        body = created.json()
        gid = body["grievance_id"]
        trk = body["tracking_number"]
        assert body["taluka_name"] == "Nanded"
        assert client.get(f"/api/v1/grievances/track/{trk}", headers={"Authorization": f"Bearer {_sign(ids['citizen_a'])}"}).status_code == 200
        assert client.get(f"/api/v1/grievances/track/{trk}", headers={"Authorization": f"Bearer {_sign(ids['citizen_b'])}"}).status_code == 404
        assert client.get(f"/api/v1/grievances/{gid}/timeline", headers={"Authorization": f"Bearer {_sign(ids['citizen_b'])}"}).status_code == 404

        # Staff endpoints
        assert client.get("/api/v1/staff/grievances", headers={"Authorization": f"Bearer {_sign(ids['citizen_a'])}"}).status_code == 403
        assert client.get("/api/v1/staff/grievances", headers={"Authorization": f"Bearer {_sign(ids['staff_no_dept'])}"}).status_code == 403
        assert client.get("/api/v1/staff/grievances", headers={"Authorization": f"Bearer {_sign(ids['staff_inactive_membership'])}"}).status_code == 403
        assert client.get("/api/v1/staff/grievances", headers={"Authorization": f"Bearer {_sign(ids['admin'])}"}).status_code == 403

        q_d001 = client.get("/api/v1/staff/grievances", headers={"Authorization": f"Bearer {_sign(ids['officer_d001'])}"})
        assert q_d001.status_code == 200
        assert q_d001.json()["total_items"] == 1
        assert client.get(f"/api/v1/staff/grievances/{gid}", headers={"Authorization": f"Bearer {_sign(ids['supervisor_d001'])}"}).status_code == 200
        assert client.get(f"/api/v1/staff/grievances/{gid}", headers={"Authorization": f"Bearer {_sign(ids['officer_d017'])}"}).status_code == 404

        # OpenAPI route uniqueness & security schemes
        spec = client.get("/openapi.json").json()
        op_ids = [
            op["operationId"]
            for path_item in spec["paths"].values()
            for method, op in path_item.items()
            if method in {"get", "post", "patch", "delete"} and "operationId" in op
        ]
        assert len(op_ids) == len(set(op_ids))
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(prev)
        engine.dispose()


def test_grievance_unavailable_db_returns_503(monkeypatch):
    engine, ids, verifier, _sign, _repo_dep, _ = _setup_sqlite_api(monkeypatch)
    prev = dict(app.dependency_overrides)
    app.dependency_overrides[auth_dependencies.get_jwt_verifier] = lambda: verifier
    app.dependency_overrides[auth_dependencies.get_identity_repository] = _repo_dep

    def _fail_db():
        raise DatabaseNotConfiguredError("DB down")

    monkeypatch.setattr(api_dependencies, "get_session_factory", lambda: _fail_db)
    try:
        client = TestClient(app)
        res = client.post(
            "/api/v1/grievances",
            headers={"Authorization": f"Bearer {_sign(ids['citizen_a'])}", "Idempotency-Key": str(uuid.uuid4())},
            json={
                "title": "Valid road title here",
                "description": "Valid grievance description for outage check.",
                "category_id": "C001",
                "taluka_name": "Nanded",
                "original_language": "en",
            },
        )
        assert res.status_code == 503
        assert res.json()["error"]["code"] == "SERVICE_UNAVAILABLE"
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(prev)
        engine.dispose()


def test_grievance_verifier_offline_and_registries(monkeypatch):
    buf = io.StringIO()
    assert verify_grievances(mode="offline", output=buf) == 0
    assert f"{len(OFFLINE_MANDATORY_CHECKS)}/{len(OFFLINE_MANDATORY_CHECKS)}" in buf.getvalue()
    assert "FINAL RESULT: PASS" in buf.getvalue()

    partial = VerificationResults(DOCKER_MANDATORY_CHECKS)
    for chk in OFFLINE_MANDATORY_CHECKS:
        partial.record(chk, True)
    assert not partial.complete()

    hosted_partial = VerificationResults(HOSTED_MANDATORY_CHECKS)
    hosted_partial.record("hosted_opt_in_verified", True)
    assert not hosted_partial.complete()

    monkeypatch.delenv("RUN_HOSTED_GRIEVANCE_VERIFICATION", raising=False)
    err_buf = io.StringIO()
    assert verify_grievances(mode="hosted", output=err_buf) == 1
    assert "FINAL RESULT: FAIL" in err_buf.getvalue()

    def _boom(*_a, **_k):
        raise RuntimeError("CANARY_SECRET_DETAIL")

    monkeypatch.setattr(verify_grievances_module, "_run_offline_checks", _boom)
    diag_buf = io.StringIO()
    assert verify_grievances(mode="offline", output=diag_buf) == 1
    assert "CANARY_SECRET_DETAIL" not in diag_buf.getvalue()


def test_exported_openapi_artifact_matches_runtime():
    from pathlib import Path

    artifact = Path(__file__).resolve().parents[2] / "artifacts" / "openapi.json"
    assert artifact.is_file()
    exported = json.loads(artifact.read_text(encoding="utf-8"))
    assert exported == app.openapi()
