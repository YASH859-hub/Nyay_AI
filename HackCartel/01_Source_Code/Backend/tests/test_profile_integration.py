from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
import os
import threading
import uuid

from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
import httpx
import jwt
from jwt.algorithms import ECAlgorithm
import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

import backend.app.api.auth_dependencies as auth_dependencies
import backend.app.api.dependencies as api_dependencies
from backend.app.core.config import Settings
from backend.app.core.security import SupabaseJwksClient, SupabaseJwtVerifier
from backend.app.main import app
from backend.app.repositories.identity import IdentityRepository
from backend.app.repositories.profile import ProfileRepository
from backend.tests.auth_db_support import (
    cleanup_isolated_auth_database,
    provision_isolated_auth_database,
    validate_disposable_identity_bootstrap,
)


@pytest.fixture(scope="module")
def isolated_profile_db():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip("Set RUN_DB_INTEGRATION_TESTS=true to run Docker profile integration tests.")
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
def test_citizen_profile_lifecycle_isolation_triggers_and_concurrency_in_postgres(
    isolated_profile_db,
    monkeypatch,
):
    citizen_a = uuid.uuid4()
    citizen_b = uuid.uuid4()
    staff_id = uuid.uuid4()
    inactive_citizen = uuid.uuid4()

    with isolated_profile_db.engine.begin() as conn:
        conn.execute(text("INSERT INTO app.talukas(name) VALUES ('Nanded'), ('Mukhed')"))
        conn.execute(
            text(
                "INSERT INTO app.department_directory("
                "department_id, department_name, service_scope, jurisdiction_type, "
                "jurisdiction_mapping, is_real_contact) VALUES "
                "('D001', 'Synthetic Water', 'District', 'District-wide', 'All 16 talukas: Nanded', false)"
            )
        )
        for uid, email in (
            (citizen_a, "cit_a@example.invalid"),
            (citizen_b, "cit_b@example.invalid"),
            (staff_id, "staff@example.invalid"),
            (inactive_citizen, "inact@example.invalid"),
        ):
            conn.execute(
                text("INSERT INTO auth.users(id, email) VALUES (:id, :email)"),
                {"id": uid, "email": email},
            )
        conn.execute(
            text("UPDATE app.profiles SET platform_role = 'STAFF', display_name = 'Officer' WHERE id = :id"),
            {"id": staff_id},
        )
        conn.execute(
            text("UPDATE app.profiles SET is_active = false WHERE id = :id"),
            {"id": inactive_citizen},
        )

    priv = ec.generate_private_key(ec.SECP256R1())
    pub_jwk = json.loads(ECAlgorithm.to_jwk(priv.public_key()))
    pub_jwk.update({"kid": "pg-prof-kid", "use": "sig", "alg": "ES256"})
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

    SessionLocal = sessionmaker(bind=isolated_profile_db.engine, autoflush=False, expire_on_commit=False)

    def _repo_dep():
        session = SessionLocal()
        try:
            session.execute(text("SET TRANSACTION READ ONLY"))
            yield IdentityRepository(session)
        finally:
            session.close()

    def _read_dep():
        session = SessionLocal()
        try:
            session.execute(text("SET TRANSACTION READ ONLY"))
            yield session
        finally:
            session.close()

    def _write_dep():
        session = SessionLocal()
        try:
            yield session
        except BaseException:
            session.rollback()
            raise
        finally:
            session.close()

    def _sign(sub: uuid.UUID) -> str:
        now = datetime.now(UTC)
        return jwt.encode(
            {
                "iss": settings.resolved_supabase_jwt_issuer,
                "sub": str(sub),
                "aud": "authenticated",
                "role": "authenticated",
                "iat": int((now - timedelta(seconds=5)).timestamp()),
                "exp": int((now + timedelta(seconds=300)).timestamp()),
                "session_id": str(uuid.uuid4()),
            },
            priv,
            algorithm="ES256",
            headers={"kid": "pg-prof-kid"},
        )

    prev = dict(app.dependency_overrides)
    app.dependency_overrides[auth_dependencies.get_jwt_verifier] = lambda: verifier
    app.dependency_overrides[auth_dependencies.get_identity_repository] = _repo_dep
    app.dependency_overrides[api_dependencies.get_reference_db] = _read_dep
    app.dependency_overrides[api_dependencies.get_writable_db] = _write_dep

    try:
        client = TestClient(app, raise_server_exceptions=False)
        hdr_a = {"Authorization": f"Bearer {_sign(citizen_a)}"}
        hdr_b = {"Authorization": f"Bearer {_sign(citizen_b)}"}
        hdr_staff = {"Authorization": f"Bearer {_sign(staff_id)}"}
        hdr_inact = {"Authorization": f"Bearer {_sign(inactive_citizen)}"}

        # 1-4: Trigger auto-created profile defaults: CITIZEN, mr, incomplete=false
        g1 = client.get("/api/v1/profiles/me", headers=hdr_a)
        assert g1.status_code == 200
        assert g1.json()["preferred_language"] == "mr"
        assert g1.json()["profile_complete"] is False
        assert g1.json()["missing_fields"] == ["display_name", "taluka_name"]

        with isolated_profile_db.engine.connect() as conn:
            created_ts_1, updated_ts_1 = conn.execute(
                text("SELECT created_at, updated_at FROM app.profiles WHERE id = :id"),
                {"id": citizen_a},
            ).one()

        # 5-8 & 13-14: Partial update, canonical taluka resolution, timestamps maintained
        p1 = client.patch(
            "/api/v1/profiles/me",
            headers=hdr_a,
            json={"display_name": "  संजय पाटील  ", "taluka_name": "  nanded  "},
        )
        assert p1.status_code == 200
        assert p1.json()["display_name"] == "संजय पाटील"
        assert p1.json()["taluka_name"] == "Nanded"
        assert p1.json()["profile_complete"] is True

        p2 = client.patch(
            "/api/v1/profiles/me",
            headers=hdr_a,
            json={"preferred_language": "hi"},
        )
        assert p2.status_code == 200
        assert p2.json()["display_name"] == "संजय पाटील"
        assert p2.json()["preferred_language"] == "hi"
        assert p2.json()["taluka_name"] == "Nanded"

        with isolated_profile_db.engine.connect() as conn:
            created_ts_2, updated_ts_2 = conn.execute(
                text("SELECT created_at, updated_at FROM app.profiles WHERE id = :id"),
                {"id": citizen_a},
            ).one()
        assert created_ts_2 == created_ts_1
        assert updated_ts_2 >= updated_ts_1

        # 9-12: Invalid taluka, role injection, failed commit -> no mutation & clean rollback
        assert client.patch("/api/v1/profiles/me", headers=hdr_a, json={"taluka_name": "InvalidTaluka"}).status_code == 422
        assert client.patch("/api/v1/profiles/me", headers=hdr_a, json={"display_name": "Hack", "platform_role": "ADMIN"}).status_code == 422
        assert client.get("/api/v1/profiles/me", headers=hdr_b).json()["display_name"] is None

        # Inject commit failure -> 503 and partial update rolled back
        orig_commit = ProfileRepository.commit
        monkeypatch.setattr(
            ProfileRepository,
            "commit",
            lambda _self: (_ for _ in ()).throw(OperationalError("COMMIT", {}, Exception("down"))),
        )
        # Note: ProfileService wraps OperationalError in RepositoryUnavailableError if raised inside repository.commit
        from backend.app.repositories.pagination import RepositoryUnavailableError
        monkeypatch.setattr(
            ProfileRepository,
            "commit",
            lambda _self: (_ for _ in ()).throw(RepositoryUnavailableError("commit failed")),
        )
        r_commit_fail = client.patch(
            "/api/v1/profiles/me",
            headers=hdr_a,
            json={"display_name": "Rolled Back Name"},
        )
        assert r_commit_fail.status_code == 503
        monkeypatch.undo()
        assert client.get("/api/v1/profiles/me", headers=hdr_a).json()["display_name"] == "संजय पाटील"

        # 15-16: Inactive citizen & staff denied 403
        assert client.get("/api/v1/profiles/me", headers=hdr_inact).status_code == 403
        assert client.patch("/api/v1/profiles/me", headers=hdr_inact, json={"display_name": "X"}).status_code == 403
        assert client.get("/api/v1/profiles/me", headers=hdr_staff).status_code == 403
        assert client.patch("/api/v1/profiles/me", headers=hdr_staff, json={"display_name": "X"}).status_code == 403

        # 17-18: Concurrent role promotion & concurrent deactivation while updating under FOR UPDATE lock
        with Session(isolated_profile_db.engine) as lock_sess:
            with lock_sess.begin():
                lock_sess.execute(
                    text("SELECT id FROM app.profiles WHERE id = :id FOR UPDATE"),
                    {"id": citizen_b},
                )
                errors = []

                def _worker_update():
                    with Session(isolated_profile_db.engine) as worker_sess:
                        repo = ProfileRepository(worker_sess)
                        res = repo.update_citizen_profile(
                            citizen_b,
                            updates={"display_name": "Should Not Bypass"},
                        )
                        errors.append(res.status)

                t = threading.Thread(target=_worker_update)
                t.start()
                lock_sess.execute(
                    text("UPDATE app.profiles SET platform_role = 'STAFF' WHERE id = :id"),
                    {"id": citizen_b},
                )
            t.join(timeout=5.0)
            assert errors == ["forbidden"]

        with isolated_profile_db.engine.connect() as conn:
            row_b = conn.execute(
                text("SELECT display_name, platform_role FROM app.profiles WHERE id = :id"),
                {"id": citizen_b},
            ).one()
            assert row_b == (None, "STAFF")

        # Concurrent deactivation case
        citizen_c = uuid.uuid4()
        with isolated_profile_db.engine.begin() as conn:
            conn.execute(text("INSERT INTO auth.users(id, email) VALUES (:id, 'c@example.invalid')"), {"id": citizen_c})
        with Session(isolated_profile_db.engine) as lock_sess2:
            with lock_sess2.begin():
                lock_sess2.execute(
                    text("SELECT id FROM app.profiles WHERE id = :id FOR UPDATE"),
                    {"id": citizen_c},
                )
                statuses = []

                def _worker_update_2():
                    with Session(isolated_profile_db.engine) as worker_sess:
                        repo = ProfileRepository(worker_sess)
                        res = repo.update_citizen_profile(
                            citizen_c,
                            updates={"display_name": "Should Fail Inactive"},
                        )
                        statuses.append(res.status)

                t2 = threading.Thread(target=_worker_update_2)
                t2.start()
                lock_sess2.execute(
                    text("UPDATE app.profiles SET is_active = false WHERE id = :id"),
                    {"id": citizen_c},
                )
            t2.join(timeout=5.0)
            assert statuses == ["forbidden"]
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(prev)
        assert isolated_profile_db.engine.pool.checkedout() == 0
