from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
import os
import uuid

from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import APIRouter, Depends, FastAPI
from fastapi.testclient import TestClient
import httpx
import jwt
from jwt.algorithms import ECAlgorithm
import pytest
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

import backend.app.api.auth_dependencies as auth_dependencies
from backend.app.api.auth_dependencies import (
    get_identity_repository,
    get_jwt_verifier,
    require_admin,
    require_citizen,
    require_department_membership,
    require_department_officer,
    require_department_supervisor,
)
from backend.app.api.exception_handlers import register_auth_exception_handlers
from backend.app.core.config import Settings
from backend.app.core.security import SupabaseJwksClient, SupabaseJwtVerifier
from backend.app.main import app
from backend.app.repositories.identity import IdentityRepository
from backend.tests.auth_db_support import (
    cleanup_isolated_auth_database,
    provision_isolated_auth_database,
    validate_disposable_identity_bootstrap,
)
from scripts.verify_auth import build_unconfigured_auth_settings


@pytest.fixture(scope="module")
def isolated_auth_db():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip("Set RUN_DB_INTEGRATION_TESTS=true to run auth DB integration tests.")
    bootstrap = validate_disposable_identity_bootstrap()
    isolated = provision_isolated_auth_database(bootstrap)
    try:
        yield isolated
    finally:
        try:
            cleanup_isolated_auth_database(bootstrap, isolated)
        finally:
            bootstrap.engine.dispose()


@pytest.mark.integration
def test_end_to_end_supabase_jwt_authentication_against_postgres(
    isolated_auth_db,
    monkeypatch,
):
    citizen_id = uuid.uuid4()
    staff_id = uuid.uuid4()
    admin_id = uuid.uuid4()
    inactive_id = uuid.uuid4()
    unprovisioned_id = uuid.uuid4()

    with isolated_auth_db.engine.begin() as conn:
        conn.execute(text("INSERT INTO app.talukas(name) VALUES ('Mukhed')"))
        conn.execute(
            text(
                """
                INSERT INTO app.department_directory(
                    department_id, department_name, service_scope,
                    jurisdiction_type, jurisdiction_mapping, is_real_contact
                ) VALUES
                ('D001', 'Synthetic Water Supply', 'District', 'District-wide', 'All 16 talukas: Mukhed', false),
                ('D002', 'Synthetic Roads', 'District', 'District-wide', 'All 16 talukas: Mukhed', false),
                ('D003', 'Synthetic Health', 'District', 'District-wide', 'All 16 talukas: Mukhed', false)
                """
            )
        )
        for uid, email in (
            (citizen_id, "citizen@example.invalid"),
            (staff_id, "staff@example.invalid"),
            (admin_id, "admin@example.invalid"),
            (inactive_id, "inactive@example.invalid"),
        ):
            conn.execute(
                text(
                    "INSERT INTO auth.users(id, email, raw_user_meta_data) "
                    "VALUES (:id, :email, '{\"platform_role\": \"ADMIN\"}'::jsonb)"
                ),
                {"id": uid, "email": email},
            )

        conn.execute(
            text(
                "UPDATE app.profiles SET platform_role = 'STAFF', display_name = 'Officer Synthetic', "
                "preferred_language = 'hi', taluka_name = 'Mukhed' WHERE id = :id"
            ),
            {"id": staff_id},
        )
        conn.execute(
            text(
                "UPDATE app.profiles SET platform_role = 'ADMIN', display_name = 'Admin Synthetic' "
                "WHERE id = :id"
            ),
            {"id": admin_id},
        )
        conn.execute(
            text(
                "UPDATE app.profiles SET is_active = false, display_name = 'Inactive Synthetic' "
                "WHERE id = :id"
            ),
            {"id": inactive_id},
        )
        conn.execute(
            text(
                """
                INSERT INTO app.department_memberships(user_id, department_id, department_role, is_active)
                VALUES
                (:staff_id, 'D001', 'OFFICER', true),
                (:staff_id, 'D002', 'SUPERVISOR', true),
                (:staff_id, 'D003', 'OFFICER', false)
                """
            ),
            {"staff_id": staff_id},
        )

    priv = ec.generate_private_key(ec.SECP256R1())
    pub_jwk = json.loads(ECAlgorithm.to_jwk(priv.public_key()))
    pub_jwk.update({"kid": "pg-test-kid", "use": "sig", "alg": "ES256"})
    settings = Settings(
        _env_file=None,
        supabase_url="https://synthetic-project.supabase.co",
        supabase_jwt_issuer=None,
        supabase_jwks_url=None,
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
    SessionLocal = sessionmaker(bind=isolated_auth_db.engine)

    def _override_repo():
        session = SessionLocal()
        try:
            session.execute(text("SET TRANSACTION READ ONLY"))
            yield IdentityRepository(session)
        except BaseException:
            session.rollback()
            raise
        finally:
            session.close()

    def _sign(sub: uuid.UUID, *, offset_exp: int = 300) -> str:
        now = datetime.now(UTC)
        return jwt.encode(
            {
                "iss": settings.resolved_supabase_jwt_issuer,
                "sub": str(sub),
                "aud": "authenticated",
                "role": "authenticated",
                "iat": int((now - timedelta(seconds=5)).timestamp()),
                "exp": int((now + timedelta(seconds=offset_exp)).timestamp()),
                "session_id": str(uuid.uuid4()),
                "user_metadata": {"platform_role": "ADMIN"},
            },
            priv,
            algorithm="ES256",
            headers={"kid": "pg-test-kid"},
        )

    previous = dict(app.dependency_overrides)
    app.dependency_overrides[get_jwt_verifier] = lambda: verifier
    app.dependency_overrides[get_identity_repository] = _override_repo
    try:
        client = TestClient(app)

        # Missing & expired tokens -> 401
        assert client.get("/api/v1/auth/me").status_code == 401
        assert (
            client.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {_sign(staff_id, offset_exp=-600)}"},
            ).status_code
            == 401
        )

        # Citizen defaults via trigger, never elevated by user_metadata
        r_citizen = client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {_sign(citizen_id)}"},
        )
        assert r_citizen.status_code == 200
        assert r_citizen.json()["platform_role"] == "CITIZEN"
        assert r_citizen.json()["preferred_language"] == "mr"
        assert r_citizen.json()["department_memberships"] == []

        # Staff user returns active D001 OFFICER and D002 SUPERVISOR, excludes inactive D003
        r_staff = client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {_sign(staff_id)}"},
        )
        assert r_staff.status_code == 200
        staff_body = r_staff.json()
        assert staff_body["platform_role"] == "STAFF"
        assert staff_body["taluka_name"] == "Mukhed"
        assert staff_body["department_memberships"] == [
            {"department_id": "D001", "department_role": "OFFICER"},
            {"department_id": "D002", "department_role": "SUPERVISOR"},
        ]

        # Admin user resolves ADMIN role from DB
        r_admin = client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {_sign(admin_id)}"},
        )
        assert r_admin.status_code == 200
        assert r_admin.json()["platform_role"] == "ADMIN"

        # Inactive and unprovisioned users fail closed with 403
        assert (
            client.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {_sign(inactive_id)}"},
            ).status_code
            == 403
        )
        assert (
            client.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {_sign(unprovisioned_id)}"},
            ).status_code
            == 403
        )

        # Real PostgreSQL RBAC guard enforcement across departments & roles
        rbac_app = FastAPI()
        register_auth_exception_handlers(rbac_app)
        rbac_router = APIRouter(prefix="/pg-rbac")

        @rbac_router.get("/citizen")
        def _c(u=Depends(require_citizen)):
            return {"ok": str(u.user_id)}

        @rbac_router.get("/admin")
        def _a(u=Depends(require_admin)):
            return {"ok": str(u.user_id)}

        @rbac_router.get("/departments/{department_id}/officer")
        def _o(department_id: str, u=Depends(require_department_officer())):
            return {"dept": department_id}

        @rbac_router.get("/departments/{department_id}/supervisor")
        def _s(department_id: str, u=Depends(require_department_supervisor())):
            return {"dept": department_id}

        @rbac_router.get("/departments/{department_id}/member")
        def _m(department_id: str, u=Depends(require_department_membership())):
            return {"dept": department_id}

        rbac_app.include_router(rbac_router)
        rbac_app.dependency_overrides[get_jwt_verifier] = lambda: verifier
        rbac_app.dependency_overrides[get_identity_repository] = _override_repo
        rbac_client = TestClient(rbac_app)

        staff_headers = {"Authorization": f"Bearer {_sign(staff_id)}"}
        admin_headers = {"Authorization": f"Bearer {_sign(admin_id)}"}
        citizen_headers = {"Authorization": f"Bearer {_sign(citizen_id)}"}

        assert rbac_client.get("/pg-rbac/citizen", headers=citizen_headers).status_code == 200
        assert rbac_client.get("/pg-rbac/admin", headers=admin_headers).status_code == 200
        assert rbac_client.get("/pg-rbac/admin", headers=staff_headers).status_code == 403
        assert rbac_client.get("/pg-rbac/departments/D001/officer", headers=staff_headers).status_code == 200
        assert rbac_client.get("/pg-rbac/departments/D002/supervisor", headers=staff_headers).status_code == 200
        # Inactive membership D003 rejected
        assert rbac_client.get("/pg-rbac/departments/D003/member", headers=staff_headers).status_code == 403
        # Admin without department membership is rejected on department route
        assert rbac_client.get("/pg-rbac/departments/D001/member", headers=admin_headers).status_code == 403

        # Docker fault injection 1: OperationalError during PostgreSQL profile query -> 503 + recovery
        from sqlalchemy.exc import OperationalError
        from sqlalchemy.orm import Session

        orig_execute = Session.execute
        prof_fault_hits = []

        def _fail_pg_profile(self, statement, *args, **kwargs):
            if "profiles" in str(statement):
                prof_fault_hits.append(True)
                raise OperationalError(
                    "SELECT",
                    {},
                    Exception("CANARY_PG_PROFILE_ERR"),
                )
            return orig_execute(self, statement, *args, **kwargs)

        monkeypatch.setattr(Session, "execute", _fail_pg_profile)
        r_pg_prof_err = client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {_sign(staff_id)}"},
        )
        assert prof_fault_hits == [True]
        assert r_pg_prof_err.status_code == 503
        assert r_pg_prof_err.json()["error"]["code"] == "SERVICE_UNAVAILABLE"
        assert "CANARY_PG_PROFILE_ERR" not in r_pg_prof_err.text
        assert isolated_auth_db.engine.pool.checkedout() == 0
        monkeypatch.undo()

        # Docker fault injection 2: OperationalError during PostgreSQL membership query -> 503 + recovery
        orig_scalars = Session.scalars
        mem_fault_hits = []

        def _fail_pg_membership(self, statement, *args, **kwargs):
            if "department_memberships" in str(statement):
                mem_fault_hits.append(True)
                raise OperationalError(
                    "SELECT",
                    {},
                    Exception("CANARY_PG_MEMBERSHIP_ERR"),
                )
            return orig_scalars(self, statement, *args, **kwargs)

        monkeypatch.setattr(Session, "scalars", _fail_pg_membership)
        r_pg_mem_err = client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {_sign(staff_id)}"},
        )
        assert mem_fault_hits == [True]
        assert r_pg_mem_err.status_code == 503
        assert r_pg_mem_err.json()["error"]["code"] == "SERVICE_UNAVAILABLE"
        assert "CANARY_PG_MEMBERSHIP_ERR" not in r_pg_mem_err.text
        assert isolated_auth_db.engine.pool.checkedout() == 0
        monkeypatch.undo()

        # Subsequent authenticated request succeeds with exact user_id & sanitized repr
        recovered = client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {_sign(staff_id)}"},
        )
        assert recovered.status_code == 200
        assert recovered.json()["user_id"] == str(staff_id)
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous)

    # Missing authentication configuration fails closed 503 even during integration run
    auth_dependencies.reset_jwt_verifier_cache()
    monkeypatch.setattr(
        auth_dependencies,
        "get_settings",
        build_unconfigured_auth_settings,
    )
    try:
        res_unconf = TestClient(app).get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {_sign(staff_id)}"},
        )
        assert res_unconf.status_code == 503
        assert res_unconf.json()["error"]["code"] == "AUTH_SERVICE_UNAVAILABLE"
    finally:
        auth_dependencies.reset_jwt_verifier_cache()

    assert isolated_auth_db.engine.pool.checkedout() == 0
