from __future__ import annotations

import uuid

from fastapi.testclient import TestClient
from sqlalchemy import text

import backend.app.api.auth_dependencies as auth_dependencies
import backend.app.api.dependencies as api_dependencies
from backend.app.main import app
from scripts.verify_grievance_feedback import _seed_feedback_sqlite
from scripts.verify_grievance_workflow import _make_jwks_and_signer


def test_feedback_authorization_ownership_and_inactive_guards():
    engine, SessionLocal, ids, mem_ids, repo_dep, db_dep, open_writable = _seed_feedback_sqlite()
    verifier, sign = _make_jwks_and_signer()
    prev = dict(app.dependency_overrides)
    app.dependency_overrides[auth_dependencies.get_jwt_verifier] = lambda: verifier
    app.dependency_overrides[auth_dependencies.get_identity_repository] = repo_dep
    app.dependency_overrides[api_dependencies.get_reference_db] = db_dep
    app.dependency_overrides[api_dependencies.get_writable_session_opener] = lambda: open_writable
    try:
        client = TestClient(app)
        c1_h = {"Authorization": f"Bearer {sign(ids['citizen'])}"}
        c2_h = {"Authorization": f"Bearer {sign(ids['citizen_other'])}"}
        sup_h = {"Authorization": f"Bearer {sign(ids['supervisor_d001'])}"}
        off_h = {"Authorization": f"Bearer {sign(ids['officer_d001_a'])}"}
        adm_h = {"Authorization": f"Bearer {sign(ids['admin'])}"}

        sub = client.post(
            "/api/v1/grievances",
            headers=c1_h | {"Idempotency-Key": str(uuid.uuid4())},
            json={
                "title": "Authorization test road safety hazard",
                "description": "Missing barrier on curved flyover ramp.",
                "category_id": "C001",
                "taluka_name": "Nanded",
                "original_language": "en",
            },
        )
        gid = sub.json()["grievance_id"]
        client.post(f"/api/v1/staff/grievances/{gid}/assign", headers=sup_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"officer_membership_id": str(mem_ids["off_d001_a"]), "expected_version": 1})
        client.post(f"/api/v1/staff/grievances/{gid}/start", headers=off_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"expected_version": 2})
        r1 = client.post(
            f"/api/v1/staff/grievances/{gid}/resolve",
            headers=off_h | {"Idempotency-Key": str(uuid.uuid4())},
            json={"expected_version": 3, "public_resolution_summary": "Installed concrete Jersey barrier along ramp."},
        )
        rid1 = r1.json()["resolution"]["resolution_id"]

        # Unauthenticated rejected with 401
        for method, path in (
            ("POST", f"/api/v1/grievances/{gid}/confirm-resolution"),
            ("POST", f"/api/v1/grievances/{gid}/dispute"),
            ("POST", f"/api/v1/grievances/{gid}/reopen"),
            ("GET", f"/api/v1/grievances/{gid}/feedback"),
        ):
            assert client.request(method, path).status_code == 401

        # Foreign citizen gets ownership-safe 404 across all 4 endpoints
        assert client.post(
            f"/api/v1/grievances/{gid}/confirm-resolution",
            headers=c2_h | {"Idempotency-Key": str(uuid.uuid4())},
            json={"resolution_id": rid1, "expected_version": 4},
        ).status_code == 404
        assert client.post(
            f"/api/v1/grievances/{gid}/dispute",
            headers=c2_h | {"Idempotency-Key": str(uuid.uuid4())},
            json={"resolution_id": rid1, "expected_version": 4, "reason": "Foreign citizen dispute attempt"},
        ).status_code == 404
        assert client.post(
            f"/api/v1/grievances/{gid}/reopen",
            headers=c2_h | {"Idempotency-Key": str(uuid.uuid4())},
            json={"resolution_id": rid1, "expected_version": 4, "reason": "Foreign citizen reopen attempt"},
        ).status_code == 404
        assert client.get(f"/api/v1/grievances/{gid}/feedback", headers=c2_h).status_code == 404

        # Unknown grievance UUID returns 404 for citizen
        unk = uuid.uuid4()
        assert client.post(
            f"/api/v1/grievances/{unk}/confirm-resolution",
            headers=c1_h | {"Idempotency-Key": str(uuid.uuid4())},
            json={"resolution_id": rid1, "expected_version": 4},
        ).status_code == 404

        # Officer, Supervisor, and ADMIN strictly get 403
        for bad_hdr in (off_h, sup_h, adm_h):
            assert client.post(
                f"/api/v1/grievances/{gid}/confirm-resolution",
                headers=bad_hdr | {"Idempotency-Key": str(uuid.uuid4())},
                json={"resolution_id": rid1, "expected_version": 4},
            ).status_code == 403
            assert client.post(
                f"/api/v1/grievances/{gid}/dispute",
                headers=bad_hdr | {"Idempotency-Key": str(uuid.uuid4())},
                json={"resolution_id": rid1, "expected_version": 4, "reason": "Staff impersonation test"},
            ).status_code == 403
            assert client.get(f"/api/v1/grievances/{gid}/feedback", headers=bad_hdr).status_code == 403

        # Inactive citizen profile gets 403 on write and replay
        k_conf = str(uuid.uuid4())
        assert client.post(
            f"/api/v1/grievances/{gid}/confirm-resolution",
            headers=c1_h | {"Idempotency-Key": k_conf},
            json={"resolution_id": rid1, "expected_version": 4, "rating": 5},
        ).status_code == 200

        with SessionLocal() as db:
            db.execute(text("UPDATE profiles SET is_active = 0 WHERE id = :cid"), {"cid": ids["citizen"].hex})
            db.commit()

        assert client.post(
            f"/api/v1/grievances/{gid}/confirm-resolution",
            headers=c1_h | {"Idempotency-Key": k_conf},
            json={"resolution_id": rid1, "expected_version": 4, "rating": 5},
        ).status_code == 403
        assert client.post(
            f"/api/v1/grievances/{gid}/reopen",
            headers=c1_h | {"Idempotency-Key": str(uuid.uuid4())},
            json={"resolution_id": rid1, "expected_version": 5, "reason": "Inactive citizen reopen blocked"},
        ).status_code == 403
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(prev)
        engine.dispose()
