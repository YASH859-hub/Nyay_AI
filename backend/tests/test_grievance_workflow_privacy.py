from __future__ import annotations

import json
import uuid

from fastapi.testclient import TestClient

import backend.app.api.auth_dependencies as auth_dependencies
import backend.app.api.dependencies as api_dependencies
from backend.app.main import app
from scripts.verify_grievance_workflow import _make_jwks_and_signer, _seed_workflow_sqlite


def test_workflow_privacy_masking_and_citizen_redaction():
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
        c2_hdr = {"Authorization": f"Bearer {sign(ids['citizen_other'])}"}
        sup_hdr = {"Authorization": f"Bearer {sign(ids['supervisor_d001'])}"}
        off_a_hdr = {"Authorization": f"Bearer {sign(ids['officer_d001_a'])}"}
        off_b_hdr = {"Authorization": f"Bearer {sign(ids['officer_d001_b'])}"}

        # 1. Sensitive grievance assigned to Officer A keeps content redacted everywhere for staff
        sens = client.post(
            "/api/v1/grievances",
            headers=c_hdr | {"Idempotency-Key": str(uuid.uuid4())},
            json={
                "title": "SENSITIVE_CANARY_TITLE_XYZ",
                "description": "SENSITIVE_CANARY_DESCRIPTION_XYZ confidential text",
                "category_id": "C020",
                "taluka_name": "Nanded",
                "original_language": "en",
                "location_description": "SENSITIVE_CANARY_LOCATION_XYZ",
            },
        )
        assert sens.status_code == 201
        sens_id = sens.json()["grievance_id"]

        assign_sens = client.post(
            f"/api/v1/staff/grievances/{sens_id}/assign",
            headers=sup_hdr | {"Idempotency-Key": str(uuid.uuid4())},
            json={
                "officer_membership_id": str(mem_ids["off_d001_a"]),
                "expected_version": 1,
                "assignment_reason": "Route sensitive item for triage.",
            },
        )
        assert assign_sens.status_code == 200
        assert assign_sens.json()["workflow_restricted"] is True

        for staff_hdr in (sup_hdr, off_a_hdr):
            detail = client.get(f"/api/v1/staff/grievances/{sens_id}", headers=staff_hdr)
            assert detail.status_code == 200
            body = detail.json()
            assert body["content_redacted"] is True
            assert body["title"] is None
            assert body["description"] is None
            assert body["location_description"] is None
            assert body["workflow_restricted"] is True
            raw = json.dumps(body)
            assert "SENSITIVE_CANARY_TITLE_XYZ" not in raw
            assert "SENSITIVE_CANARY_DESCRIPTION_XYZ" not in raw
            assert "SENSITIVE_CANARY_LOCATION_XYZ" not in raw

        # Officer A sees it in /assigned-to-me with redacted title, zero raw secrets
        queue_a = client.get("/api/v1/staff/grievances/assigned-to-me", headers=off_a_hdr)
        assert queue_a.status_code == 200
        assert queue_a.json()["total_items"] == 1
        assert queue_a.json()["items"][0]["content_redacted"] is True
        assert queue_a.json()["items"][0]["title"] is None

        # Start & resolve blocked for sensitive grievances
        start_sens = client.post(
            f"/api/v1/staff/grievances/{sens_id}/start",
            headers=off_a_hdr | {"Idempotency-Key": str(uuid.uuid4())},
            json={"expected_version": 2},
        )
        assert start_sens.status_code == 403
        assert start_sens.json()["error"]["code"] == "SENSITIVE_WORKFLOW_RESTRICTED"

        # 2. Normal grievance resolved: internal notes/reasons/staff IDs never leak to citizens
        reg = client.post(
            "/api/v1/grievances",
            headers=c_hdr | {"Idempotency-Key": str(uuid.uuid4())},
            json={
                "title": "Public footbridge loose plank",
                "description": "Two wooden planks loose on footbridge.",
                "category_id": "C001",
                "taluka_name": "Nanded",
                "original_language": "en",
            },
        )
        reg_id = reg.json()["grievance_id"]
        reg_track = reg.json()["tracking_number"]

        client.post(
            f"/api/v1/staff/grievances/{reg_id}/assign",
            headers=sup_hdr | {"Idempotency-Key": str(uuid.uuid4())},
            json={
                "officer_membership_id": str(mem_ids["off_d001_a"]),
                "expected_version": 1,
                "assignment_reason": "INTERNAL_ASSIGN_REASON_XYZ",
            },
        )
        client.post(
            f"/api/v1/staff/grievances/{reg_id}/reassign",
            headers=sup_hdr | {"Idempotency-Key": str(uuid.uuid4())},
            json={
                "officer_membership_id": str(mem_ids["off_d001_b"]),
                "expected_version": 2,
                "reason": "INTERNAL_REASSIGN_REASON_XYZ",
            },
        )
        client.post(
            f"/api/v1/staff/grievances/{reg_id}/start",
            headers=off_b_hdr | {"Idempotency-Key": str(uuid.uuid4())},
            json={"expected_version": 3},
        )
        client.post(
            f"/api/v1/staff/grievances/{reg_id}/resolve",
            headers=off_b_hdr | {"Idempotency-Key": str(uuid.uuid4())},
            json={
                "expected_version": 4,
                "public_resolution_summary": "Secured footbridge planks with galvanized bolts.",
                "internal_resolution_notes": "INTERNAL_NOTES_CANARY_XYZ contractor=Acme",
            },
        )

        # Citizen owner detail/track/timeline hide all internal strings and staff IDs
        cit_d = client.get(f"/api/v1/grievances/{reg_id}", headers=c_hdr)
        cit_t = client.get(f"/api/v1/grievances/track/{reg_track}", headers=c_hdr)
        cit_tl = client.get(f"/api/v1/grievances/{reg_id}/timeline", headers=c_hdr)
        assert cit_d.status_code == 200
        assert cit_t.status_code == 200
        assert cit_tl.status_code == 200

        combined_citizen = json.dumps([cit_d.json(), cit_t.json(), cit_tl.json()])
        for forbidden in (
            "INTERNAL_ASSIGN_REASON_XYZ",
            "INTERNAL_REASSIGN_REASON_XYZ",
            "INTERNAL_NOTES_CANARY_XYZ",
            "Officer A",
            "Officer B",
            "Supervisor D001",
            str(mem_ids["off_d001_a"]),
            str(mem_ids["off_d001_b"]),
            str(mem_ids["sup_d001"]),
            str(ids["officer_d001_a"]),
            str(ids["officer_d001_b"]),
        ):
            assert forbidden not in combined_citizen

        # Unrelated citizen cannot see resolved grievance
        assert client.get(f"/api/v1/grievances/{reg_id}", headers=c2_hdr).status_code == 404
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(prev)
        engine.dispose()
