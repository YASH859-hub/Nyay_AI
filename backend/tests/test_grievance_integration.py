from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
import json
import os
import uuid

from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
import httpx
import jwt
from jwt.algorithms import ECAlgorithm
import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

import backend.app.api.auth_dependencies as auth_dependencies
import backend.app.api.dependencies as api_dependencies
from backend.app.core.config import Settings
from backend.app.core.security import SupabaseJwksClient, SupabaseJwtVerifier
from backend.app.main import app
from backend.app.repositories import (
    CategoryRepository,
    DepartmentRepository,
    GrievanceEventRepository,
    GrievanceRepository,
    TalukaRepository,
)
from backend.app.repositories.identity import IdentityRepository
from backend.app.repositories.profile import ProfileRepository
from backend.app.schemas.auth import AuthenticatedUserContext
from backend.app.schemas.grievance import GrievanceCreateRequest
from backend.app.schemas.identity import PlatformRole, PreferredLanguage
from backend.app.services.grievance import GrievanceService
from backend.tests.grievance_db_support import (
    capture_grievance_db_fingerprint,
    cleanup_isolated_grievance_database,
    provision_isolated_grievance_database,
    validate_disposable_grievance_bootstrap,
)


@pytest.fixture(scope="module")
def isolated_grievance_db():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip("Set RUN_DB_INTEGRATION_TESTS=true to run Docker grievance integration tests.")
    bootstrap = validate_disposable_grievance_bootstrap()
    before_parent = capture_grievance_db_fingerprint(bootstrap.engine)
    isolated = provision_isolated_grievance_database(bootstrap, apply_migration_006=True)
    try:
        yield isolated
    finally:
        try:
            cleanup_isolated_grievance_database(bootstrap, isolated)
            after_parent = capture_grievance_db_fingerprint(bootstrap.engine)
            assert before_parent == after_parent
        finally:
            bootstrap.engine.dispose()


@pytest.mark.integration
def test_phase5a_grievance_end_to_end_lifecycle_concurrency_and_isolation(
    isolated_grievance_db,
):
    engine = isolated_grievance_db.engine
    ids = {
        "citizen_a": uuid.uuid4(),
        "citizen_b": uuid.uuid4(),
        "citizen_c_incomplete": uuid.uuid4(),
        "citizen_d_inactive": uuid.uuid4(),
        "officer_a_d001": uuid.uuid4(),
        "officer_b_d002": uuid.uuid4(),
        "supervisor_a_d001": uuid.uuid4(),
        "supervisor_b_d017": uuid.uuid4(),
        "staff_inactive": uuid.uuid4(),
        "staff_inactive_membership": uuid.uuid4(),
        "staff_no_dept": uuid.uuid4(),
        "staff_multi_dept": uuid.uuid4(),
        "admin": uuid.uuid4(),
    }

    with engine.begin() as conn:
        for label, uid in ids.items():
            conn.execute(
                text("INSERT INTO auth.users(id, email) VALUES (:id, :email)"),
                {"id": uid, "email": f"{label}@example.invalid"},
            )
        conn.execute(
            text(
                "UPDATE app.profiles SET display_name = 'Citizen Alpha', taluka_name = 'Nanded', preferred_language = 'mr' "
                "WHERE id = :id"
            ),
            {"id": ids["citizen_a"]},
        )
        conn.execute(
            text(
                "UPDATE app.profiles SET display_name = 'Citizen Beta', taluka_name = 'Mukhed', preferred_language = 'hi' "
                "WHERE id = :id"
            ),
            {"id": ids["citizen_b"]},
        )
        # citizen_c_incomplete retains NULL display_name and NULL taluka_name
        conn.execute(
            text(
                "UPDATE app.profiles SET display_name = 'Citizen Delta', taluka_name = 'Nanded', is_active = false "
                "WHERE id = :id"
            ),
            {"id": ids["citizen_d_inactive"]},
        )
        for staff_key in (
            "officer_a_d001",
            "officer_b_d002",
            "supervisor_a_d001",
            "supervisor_b_d017",
            "staff_inactive_membership",
            "staff_no_dept",
            "staff_multi_dept",
        ):
            conn.execute(
                text(
                    "UPDATE app.profiles SET platform_role = 'STAFF', display_name = :dname "
                    "WHERE id = :id"
                ),
                {"id": ids[staff_key], "dname": f"Staff {staff_key}"},
            )
        conn.execute(
            text(
                "UPDATE app.profiles SET platform_role = 'STAFF', display_name = 'Inactive Staff', is_active = false "
                "WHERE id = :id"
            ),
            {"id": ids["staff_inactive"]},
        )
        conn.execute(
            text(
                "UPDATE app.profiles SET platform_role = 'ADMIN', display_name = 'Admin User' "
                "WHERE id = :id"
            ),
            {"id": ids["admin"]},
        )
        conn.execute(
            text(
                "INSERT INTO app.department_memberships(user_id, department_id, department_role, is_active) VALUES "
                "(:oa, 'D001', 'OFFICER', true), "
                "(:ob, 'D002', 'OFFICER', true), "
                "(:sa, 'D001', 'SUPERVISOR', true), "
                "(:sb, 'D017', 'SUPERVISOR', true), "
                "(:sim, 'D001', 'OFFICER', false), "
                "(:smd, 'D001', 'OFFICER', true), "
                "(:smd, 'D002', 'SUPERVISOR', true)"
            ),
            {
                "oa": ids["officer_a_d001"],
                "ob": ids["officer_b_d002"],
                "sa": ids["supervisor_a_d001"],
                "sb": ids["supervisor_b_d017"],
                "sim": ids["staff_inactive_membership"],
                "smd": ids["staff_multi_dept"],
            },
        )

    priv = ec.generate_private_key(ec.SECP256R1())
    pub_jwk = json.loads(ECAlgorithm.to_jwk(priv.public_key()))
    pub_jwk.update({"kid": "pg-grievance-kid", "use": "sig", "alg": "ES256"})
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
        now = datetime.now(UTC)
        exp = now - timedelta(seconds=120) if expired else now + timedelta(seconds=300)
        return jwt.encode(
            {
                "iss": settings.resolved_supabase_jwt_issuer,
                "sub": str(sub),
                "aud": "authenticated",
                "role": "authenticated",
                "iat": int((now - timedelta(seconds=60)).timestamp()),
                "exp": int(exp.timestamp()),
                "session_id": str(uuid.uuid4()),
            },
            priv,
            algorithm="ES256",
            headers={"kid": "pg-grievance-kid"},
        )

    SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    def _repo_dep():
        s = SessionLocal()
        try:
            s.execute(text("SET TRANSACTION READ ONLY"))
            yield IdentityRepository(s)
        finally:
            s.close()

    def _read_dep():
        s = SessionLocal()
        try:
            s.execute(text("SET TRANSACTION READ ONLY"))
            yield s
        finally:
            s.close()

    def _write_dep():
        s = SessionLocal()
        try:
            yield s
        except BaseException:
            s.rollback()
            raise
        finally:
            s.close()

    prev = dict(app.dependency_overrides)
    app.dependency_overrides[auth_dependencies.get_jwt_verifier] = lambda: verifier
    app.dependency_overrides[auth_dependencies.get_identity_repository] = _repo_dep
    app.dependency_overrides[api_dependencies.get_reference_db] = _read_dep
    app.dependency_overrides[api_dependencies.get_writable_db] = _write_dep

    try:
        client = TestClient(app)
        hdr_a = {"Authorization": f"Bearer {_sign(ids['citizen_a'])}"}
        hdr_b = {"Authorization": f"Bearer {_sign(ids['citizen_b'])}"}

        # 1-11: Citizen A creates Marathi Unicode grievance -> ownership, routing, priority, SLA, event, list, detail, timeline, track
        idem_mr = str(uuid.uuid4())
        mr_payload = {
            "title": "रस्त्यावर मोठे खड्डे पडले आहेत",
            "description": "शाळेजवळील मुख्य रस्त्यावर मोठे खड्डे आहेत.\nकृपया त्वरित दुरुस्ती करावी.",
            "category_id": "C001",
            "taluka_name": "nanded",
            "original_language": "mr",
            "location_description": "जि. प. शाळेसमोर, नांदेड",
        }
        res_mr = client.post(
            "/api/v1/grievances",
            headers=hdr_a | {"Idempotency-Key": idem_mr},
            json=mr_payload,
        )
        assert res_mr.status_code == 201
        receipt = res_mr.json()
        g1_id = receipt["grievance_id"]
        g1_trk = receipt["tracking_number"]
        assert g1_trk.startswith("NYAY-")
        assert receipt["department_id"] == "D001"
        assert receipt["priority"] == "HIGH"
        assert receipt["sla_days"] == 5
        assert receipt["taluka_name"] == "Nanded"
        assert receipt["status"] == "SUBMITTED"
        assert "citizen_id" not in receipt

        list_a = client.get("/api/v1/grievances/me", headers=hdr_a)
        assert list_a.status_code == 200
        assert list_a.json()["total_items"] == 1
        assert list_a.json()["items"][0]["grievance_id"] == g1_id

        detail_a = client.get(f"/api/v1/grievances/{g1_id}", headers=hdr_a)
        assert detail_a.status_code == 200
        assert detail_a.json()["title"] == mr_payload["title"]
        assert detail_a.json()["description"] == mr_payload["description"]
        assert detail_a.json()["location_description"] == mr_payload["location_description"]

        track_a = client.get(f"/api/v1/grievances/track/{g1_trk}", headers=hdr_a)
        assert track_a.status_code == 200
        assert track_a.json()["grievance_id"] == g1_id

        timeline_a = client.get(f"/api/v1/grievances/{g1_id}/timeline", headers=hdr_a)
        assert timeline_a.status_code == 200
        assert timeline_a.json()["total_items"] == 1
        assert timeline_a.json()["items"][0]["event_type"] == "SUBMITTED"

        # 12-15: Citizen B isolation (404 across detail/track/timeline, total_items == 0)
        assert client.get(f"/api/v1/grievances/{g1_id}", headers=hdr_b).status_code == 404
        assert client.get(f"/api/v1/grievances/track/{g1_trk}", headers=hdr_b).status_code == 404
        assert client.get(f"/api/v1/grievances/{g1_id}/timeline", headers=hdr_b).status_code == 404
        assert client.get("/api/v1/grievances/me", headers=hdr_b).json()["total_items"] == 0

        # 16-22: Incomplete, inactive, missing/invalid/expired tokens, STAFF & ADMIN rejection
        assert client.post(
            "/api/v1/grievances",
            headers={"Authorization": f"Bearer {_sign(ids['citizen_c_incomplete'])}", "Idempotency-Key": str(uuid.uuid4())},
            json=mr_payload,
        ).status_code == 409
        assert client.post(
            "/api/v1/grievances",
            headers={"Authorization": f"Bearer {_sign(ids['citizen_d_inactive'])}", "Idempotency-Key": str(uuid.uuid4())},
            json=mr_payload,
        ).status_code == 403
        assert client.post("/api/v1/grievances", headers={"Idempotency-Key": str(uuid.uuid4())}, json=mr_payload).status_code == 401
        assert client.post(
            "/api/v1/grievances",
            headers={"Authorization": "Bearer malformed.jwt.token", "Idempotency-Key": str(uuid.uuid4())},
            json=mr_payload,
        ).status_code == 401
        assert client.post(
            "/api/v1/grievances",
            headers={"Authorization": f"Bearer {_sign(ids['citizen_a'], expired=True)}", "Idempotency-Key": str(uuid.uuid4())},
            json=mr_payload,
        ).status_code == 401
        assert client.post(
            "/api/v1/grievances",
            headers={"Authorization": f"Bearer {_sign(ids['officer_a_d001'])}", "Idempotency-Key": str(uuid.uuid4())},
            json=mr_payload,
        ).status_code == 403
        assert client.post(
            "/api/v1/grievances",
            headers={"Authorization": f"Bearer {_sign(ids['admin'])}", "Idempotency-Key": str(uuid.uuid4())},
            json=mr_payload,
        ).status_code == 403

        # 23-28: Staff access, department isolation, inactive membership, sensitive masking
        assert client.get(f"/api/v1/staff/grievances/{g1_id}", headers={"Authorization": f"Bearer {_sign(ids['officer_a_d001'])}"}).status_code == 200
        assert client.get(f"/api/v1/staff/grievances/{g1_id}", headers={"Authorization": f"Bearer {_sign(ids['supervisor_a_d001'])}"}).status_code == 200
        assert client.get(f"/api/v1/staff/grievances/{g1_id}", headers={"Authorization": f"Bearer {_sign(ids['officer_b_d002'])}"}).status_code == 404
        assert client.get("/api/v1/staff/grievances", headers={"Authorization": f"Bearer {_sign(ids['staff_inactive_membership'])}"}).status_code == 403
        assert client.get("/api/v1/staff/grievances", headers={"Authorization": f"Bearer {_sign(ids['staff_inactive'])}"}).status_code == 403
        assert client.get("/api/v1/staff/grievances", headers={"Authorization": f"Bearer {_sign(ids['staff_no_dept'])}"}).status_code == 403
        assert client.get("/api/v1/staff/grievances?department_id=D002", headers={"Authorization": f"Bearer {_sign(ids['officer_a_d001'])}"}).status_code == 403

        # Multi-department staff sees D001 and can filter down to D001 or D002 without expanding
        multi_q = client.get("/api/v1/staff/grievances?department_id=D002", headers={"Authorization": f"Bearer {_sign(ids['staff_multi_dept'])}"})
        assert multi_q.status_code == 200
        assert multi_q.json()["total_items"] == 0

        # Sensitive grievance (C017 -> D017) hides title, description, location from staff
        sens_res = client.post(
            "/api/v1/grievances",
            headers=hdr_a | {"Idempotency-Key": str(uuid.uuid4())},
            json={
                "title": "SENSITIVE_CANARY_TITLE",
                "description": "SENSITIVE_CANARY_DESCRIPTION_PRIVATE",
                "category_id": "C017",
                "taluka_name": "Nanded",
                "original_language": "en",
                "location_description": "SENSITIVE_CANARY_LOCATION",
            },
        )
        assert sens_res.status_code == 201
        sens_id = sens_res.json()["grievance_id"]
        sup_sens = client.get(
            f"/api/v1/staff/grievances/{sens_id}",
            headers={"Authorization": f"Bearer {_sign(ids['supervisor_b_d017'])}"},
        )
        assert sup_sens.status_code == 200
        assert sup_sens.json()["content_redacted"] is True
        assert sup_sens.json()["title"] is None
        assert sup_sens.json()["description"] is None
        assert sup_sens.json()["location_description"] is None
        assert "SENSITIVE_CANARY" not in sup_sens.text

        # 29-30 & 37: Replay after category policy change preserves original receipt, conflict returns 409, stricter policy protects existing regular grievance
        with engine.begin() as conn:
            conn.execute(
                text(
                    "UPDATE app.grievance_category_master "
                    "SET sla_days = 15, sensitive = true, identity_hiding = true, auto_resolution_allowed = false "
                    "WHERE category_id = 'C001'"
                )
            )
        replay_after_change = client.post(
            "/api/v1/grievances",
            headers=hdr_a | {"Idempotency-Key": idem_mr},
            json=mr_payload,
        )
        assert replay_after_change.status_code == 200
        assert replay_after_change.json()["grievance_id"] == g1_id
        assert replay_after_change.json()["sla_days"] == 5

        # Previously regular grievance g1 is now masked for staff because C001 became sensitive!
        masked_now = client.get(
            f"/api/v1/staff/grievances/{g1_id}",
            headers={"Authorization": f"Bearer {_sign(ids['officer_a_d001'])}"},
        )
        assert masked_now.status_code == 200
        assert masked_now.json()["content_redacted"] is True
        assert masked_now.json()["description"] is None

        # Same key + different body -> 409
        assert client.post(
            "/api/v1/grievances",
            headers=hdr_a | {"Idempotency-Key": idem_mr},
            json=mr_payload | {"title": "Changed title completely"},
        ).status_code == 409

        # Restore C001 policy
        with engine.begin() as conn:
            conn.execute(
                text(
                    "UPDATE app.grievance_category_master "
                    "SET sla_days = 5, sensitive = false, identity_hiding = false, auto_resolution_allowed = true "
                    "WHERE category_id = 'C001'"
                )
            )

        # 31: Concurrent identical submissions across independent DB sessions create exactly one grievance
        concurrent_key = uuid.uuid4()
        ctx_a = AuthenticatedUserContext(
            user_id=ids["citizen_a"],
            platform_role=PlatformRole.CITIZEN,
            preferred_language=PreferredLanguage.HINDI,
            is_active=True,
            department_memberships=(),
        )
        concurrent_payload = GrievanceCreateRequest(
            title="हैंडपंप खराब है कृपया ठीक कराएं",
            description="वार्ड 4 में मुख्य हैंडपंप तीन दिन से बंद है, पानी की समस्या हो रही है।",
            category_id="C003",
            taluka_name="Nanded",
            original_language="hi",
        )

        def _submit_worker(_idx: int):
            with SessionLocal() as sess:
                svc = GrievanceService(
                    GrievanceRepository(sess),
                    GrievanceEventRepository(sess),
                    ProfileRepository(sess),
                    CategoryRepository(sess),
                    DepartmentRepository(sess),
                    TalukaRepository(sess),
                )
                return svc.submit_grievance(
                    ctx_a,
                    concurrent_payload,
                    idempotency_key=concurrent_key,
                )

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_submit_worker, 1)
            f2 = pool.submit(_submit_worker, 2)
            r_c1, rep1 = f1.result()
            r_c2, rep2 = f2.result()

        assert r_c1.grievance_id == r_c2.grievance_id
        assert r_c1.tracking_number == r_c2.tracking_number
        assert sorted([rep1, rep2]) == [False, True]
        with engine.connect() as conn:
            row_cnt = conn.execute(
                text("SELECT count(*) FROM app.grievances WHERE citizen_id = :cid AND idempotency_key = :k"),
                {"cid": ids["citizen_a"], "k": concurrent_key},
            ).scalar_one()
            assert row_cnt == 1

        # 32 & 38: Failure after grievance insert before event insert rolls back completely, and same key can retry cleanly
        retry_key = uuid.uuid4()
        retry_payload = GrievanceCreateRequest(
            title="Failed retry test grievance",
            description="Ensuring failed transaction does not consume idempotency key.",
            category_id="C001",
            taluka_name="Nanded",
            original_language="en",
        )

        class _FailingEventRepo(GrievanceEventRepository):
            def append_event(self, **kwargs):
                raise RuntimeError("Simulated failure before event commit")

        with pytest.raises(RuntimeError, match="Simulated failure"):
            with SessionLocal() as fail_sess:
                try:
                    GrievanceService(
                        GrievanceRepository(fail_sess),
                        _FailingEventRepo(fail_sess),
                        ProfileRepository(fail_sess),
                        CategoryRepository(fail_sess),
                        DepartmentRepository(fail_sess),
                        TalukaRepository(fail_sess),
                    ).submit_grievance(ctx_a, retry_payload, idempotency_key=retry_key)
                except BaseException:
                    fail_sess.rollback()
                    raise

        # Same key succeeds cleanly on retry
        with SessionLocal() as retry_sess:
            retried_receipt, was_replayed = GrievanceService(
                GrievanceRepository(retry_sess),
                GrievanceEventRepository(retry_sess),
                ProfileRepository(retry_sess),
                CategoryRepository(retry_sess),
                DepartmentRepository(retry_sess),
                TalukaRepository(retry_sess),
            ).submit_grievance(ctx_a, retry_payload, idempotency_key=retry_key)
        assert was_replayed is False
        assert retried_receipt.grievance_id is not None

        # 34: Direct client grants remain zero
        with engine.connect() as conn:
            exposed = conn.execute(
                text(
                    "SELECT count(*) FROM pg_catalog.pg_roles pr "
                    "CROSS JOIN (VALUES ('app.grievances'), ('app.grievance_events')) tt(tbl) "
                    "CROSS JOIN (VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('DELETE')) p(priv) "
                    "WHERE pr.rolname IN ('anon', 'authenticated') "
                    "AND pg_catalog.has_table_privilege(pr.rolname, tt.tbl, p.priv)"
                )
            ).scalar_one()
            assert exposed == 0
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(prev)
