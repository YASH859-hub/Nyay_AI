from __future__ import annotations

import uuid

from fastapi.testclient import TestClient

import backend.app.api.auth_dependencies as auth_dependencies
import backend.app.api.dependencies as api_dependencies
from backend.app.main import app
from scripts.verify_grievance_workflow import _make_jwks_and_signer, _seed_workflow_sqlite


def test_workflow_rbac_and_cross_department_and_officer_ownership():
    engine, _sl, ids, mem_ids, repo_dep, db_dep, open_writable = _seed_workflow_sqlite()
    verifier, sign = _make_jwks_and_signer()
    prev = dict(app.dependency_overrides)
    app.dependency_overrides[auth_dependencies.get_jwt_verifier] = lambda: verifier
    app.dependency_overrides[auth_dependencies.get_identity_repository] = repo_dep
    app.dependency_overrides[api_dependencies.get_reference_db] = db_dep
    app.dependency_overrides[api_dependencies.get_writable_session_opener] = (
        lambda: open_writable
    )
    try:
        client = TestClient(app)
        c_hdr = {"Authorization": f"Bearer {sign(ids['citizen'])}"}
        sup1_hdr = {"Authorization": f"Bearer {sign(ids['supervisor_d001'])}"}
        off1_a_hdr = {"Authorization": f"Bearer {sign(ids['officer_d001_a'])}"}
        off1_b_hdr = {"Authorization": f"Bearer {sign(ids['officer_d001_b'])}"}
        sup2_hdr = {"Authorization": f"Bearer {sign(ids['supervisor_d002'])}"}
        off2_hdr = {"Authorization": f"Bearer {sign(ids['officer_d002'])}"}
        admin_hdr = {"Authorization": f"Bearer {sign(ids['admin'])}"}

        sub = client.post(
            "/api/v1/grievances",
            headers=c_hdr | {"Idempotency-Key": str(uuid.uuid4())},
            json={
                "title": "Blocked storm drain on Link Road",
                "description": "Heavy blockage causing road flooding near bus stop.",
                "category_id": "C001",
                "taluka_name": "Nanded",
                "original_language": "en",
            },
        )
        gid = sub.json()["grievance_id"]

        # Only D001 supervisor may view D001 officers & workload
        for forbidden_hdr in (c_hdr, off1_a_hdr, sup2_hdr, off2_hdr, admin_hdr):
            assert client.get("/api/v1/departments/D001/officers", headers=forbidden_hdr).status_code == 403
            assert client.get("/api/v1/departments/D001/workload", headers=forbidden_hdr).status_code == 403

        # Supervisors / citizens / admins cannot call officer /assigned-to-me
        for non_officer in (c_hdr, sup1_hdr, admin_hdr):
            assert client.get("/api/v1/staff/grievances/assigned-to-me", headers=non_officer).status_code == 403

        # Non-supervisors in D001 get 403 on assign; cross-dept staff get 404 (prevents enumeration)
        assert (
            client.post(
                f"/api/v1/staff/grievances/{gid}/assign",
                headers=off1_a_hdr | {"Idempotency-Key": str(uuid.uuid4())},
                json={"officer_membership_id": str(mem_ids["off_d001_a"]), "expected_version": 1},
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/v1/staff/grievances/{gid}/assign",
                headers=sup2_hdr | {"Idempotency-Key": str(uuid.uuid4())},
                json={"officer_membership_id": str(mem_ids["off_d001_a"]), "expected_version": 1},
            ).status_code
            == 404
        )
        assert (
            client.post(
                f"/api/v1/staff/grievances/{gid}/assign",
                headers=c_hdr | {"Idempotency-Key": str(uuid.uuid4())},
                json={"officer_membership_id": str(mem_ids["off_d001_a"]), "expected_version": 1},
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/v1/staff/grievances/{gid}/assign",
                headers=admin_hdr | {"Idempotency-Key": str(uuid.uuid4())},
                json={"officer_membership_id": str(mem_ids["off_d001_a"]), "expected_version": 1},
            ).status_code
            == 403
        )

        # Supervisor assigns D001 grievance to Officer A
        assert (
            client.post(
                f"/api/v1/staff/grievances/{gid}/assign",
                headers=sup1_hdr | {"Idempotency-Key": str(uuid.uuid4())},
                json={"officer_membership_id": str(mem_ids["off_d001_a"]), "expected_version": 1},
            ).status_code
            == 200
        )

        # Supervisor CANNOT start or resolve work directly; Officer B (wrong assignee) CANNOT start work
        assert (
            client.post(
                f"/api/v1/staff/grievances/{gid}/start",
                headers=sup1_hdr | {"Idempotency-Key": str(uuid.uuid4())},
                json={"expected_version": 2},
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/v1/staff/grievances/{gid}/start",
                headers=off1_b_hdr | {"Idempotency-Key": str(uuid.uuid4())},
                json={"expected_version": 2},
            ).status_code
            == 403
        )

        # Inactive department officer / wrong dept officer cannot be assigned
        for bad_mem in ("off_d001_inactive", "off_d002", "sup_d001"):
            resp = client.post(
                f"/api/v1/staff/grievances/{gid}/reassign",
                headers=sup1_hdr | {"Idempotency-Key": str(uuid.uuid4())},
                json={
                    "officer_membership_id": str(mem_ids[bad_mem]),
                    "expected_version": 2,
                    "reason": "Testing ineligible officer target rejection.",
                },
            )
            assert resp.status_code == 409
            assert resp.json()["error"]["code"] == "OFFICER_NOT_ELIGIBLE"
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(prev)
        engine.dispose()
