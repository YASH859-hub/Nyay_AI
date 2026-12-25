from __future__ import annotations

import json
import uuid

from fastapi.testclient import TestClient
from sqlalchemy import text

import backend.app.api.auth_dependencies as auth_dependencies
import backend.app.api.dependencies as api_dependencies
from backend.app.main import app
from scripts.verify_grievance_feedback import _seed_feedback_sqlite
from scripts.verify_grievance_workflow import _make_jwks_and_signer


def test_feedback_privacy_redaction_peer_isolation_and_sensitive_post_resolution():
    engine, SessionLocal, ids, mem_ids, repo_dep, db_dep, open_writable = _seed_feedback_sqlite()
    verifier, sign = _make_jwks_and_signer()
    prev = dict(app.dependency_overrides)
    app.dependency_overrides[auth_dependencies.get_jwt_verifier] = lambda: verifier
    app.dependency_overrides[auth_dependencies.get_identity_repository] = repo_dep
    app.dependency_overrides[api_dependencies.get_reference_db] = db_dep
    app.dependency_overrides[api_dependencies.get_writable_session_opener] = lambda: open_writable
    try:
        client = TestClient(app)
        c_h = {"Authorization": f"Bearer {sign(ids['citizen'])}"}
        s_h = {"Authorization": f"Bearer {sign(ids['supervisor_d001'])}"}
        oa_h = {"Authorization": f"Bearer {sign(ids['officer_d001_a'])}"}
        ob_h = {"Authorization": f"Bearer {sign(ids['officer_d001_b'])}"}

        sub = client.post(
            "/api/v1/grievances",
            headers=c_h | {"Idempotency-Key": str(uuid.uuid4())},
            json={
                "title": "Privacy test drainage overflow",
                "description": "Blocked culvert affecting school path.",
                "category_id": "C001",
                "taluka_name": "Nanded",
                "original_language": "en",
            },
        )
        gid = sub.json()["grievance_id"]
        client.post(f"/api/v1/staff/grievances/{gid}/assign", headers=s_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"officer_membership_id": str(mem_ids["off_d001_a"]), "expected_version": 1, "assignment_reason": "SUP_ASSIGN_CANARY"})
        client.post(f"/api/v1/staff/grievances/{gid}/start", headers=oa_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"expected_version": 2})
        r1 = client.post(
            f"/api/v1/staff/grievances/{gid}/resolve",
            headers=oa_h | {"Idempotency-Key": str(uuid.uuid4())},
            json={"expected_version": 3, "public_resolution_summary": "Desilted drain inlet thoroughly cleanly.", "internal_resolution_notes": "OFFICER_SECRET_NOTE_5C"},
        )
        rid1 = r1.json()["resolution"]["resolution_id"]

        # Citizen disputes resolution -> private dispute reason recorded
        assert client.post(
            f"/api/v1/grievances/{gid}/dispute",
            headers=c_h | {"Idempotency-Key": str(uuid.uuid4())},
            json={"resolution_id": rid1, "expected_version": 4, "reason": "CITIZEN_PRIVATE_DISPUTE_CANARY silt returned immediately."},
        ).status_code == 200

        # Public citizen timeline MUST NOT contain dispute reason, internal notes, or staff IDs
        tl = client.get(f"/api/v1/grievances/{gid}/timeline", headers=c_h)
        fb_h = client.get(f"/api/v1/grievances/{gid}/feedback", headers=c_h)
        assert tl.status_code == 200 and fb_h.status_code == 200
        assert "CITIZEN_PRIVATE_DISPUTE_CANARY" not in json.dumps(tl.json())
        assert "OFFICER_SECRET_NOTE_5C" not in json.dumps(fb_h.json())
        assert "SUP_ASSIGN_CANARY" not in json.dumps(fb_h.json())
        assert str(mem_ids["off_d001_a"]) not in json.dumps(fb_h.json())

        # Unassigned Officer B (DEPARTMENT_PEER) sees latest_reopening=None & NO dispute reason or internal notes
        ob_det = client.get(f"/api/v1/staff/grievances/{gid}", headers=ob_h)
        ob_wf = client.get(f"/api/v1/staff/grievances/{gid}/workflow", headers=ob_h)
        assert ob_det.status_code == 200 and ob_wf.status_code == 200
        assert ob_det.json()["latest_reopening"] is None
        assert ob_wf.json()["latest_reopening"] is None
        assert "CITIZEN_PRIVATE_DISPUTE_CANARY" not in json.dumps([ob_det.json(), ob_wf.json()])
        assert "OFFICER_SECRET_NOTE_5C" not in json.dumps([ob_det.json(), ob_wf.json()])

        # Supervisor assigns Officer B -> current assignee sees citizen's reopening reason (for cycle 2 context)
        # while STILL never seeing Officer A's internal resolution notes or supervisor assign reasons
        assert client.post(
            f"/api/v1/staff/grievances/{gid}/assign",
            headers=s_h | {"Idempotency-Key": str(uuid.uuid4())},
            json={"officer_membership_id": str(mem_ids["off_d001_b"]), "expected_version": 5},
        ).status_code == 200
        ob_assigned_det = client.get(f"/api/v1/staff/grievances/{gid}", headers=ob_h)
        assert ob_assigned_det.json()["latest_reopening"]["reason"].startswith("CITIZEN_PRIVATE_DISPUTE_CANARY")
        assert ob_assigned_det.json()["resolution"]["internal_resolution_notes"] is None

        # Post-resolution sensitivity escalation: category becomes sensitive -> masks everything in staff views
        # AND blocks Officer B start_work while preserving citizen's right to submit/view feedback
        with SessionLocal() as db:
            db.execute(text("UPDATE grievance_category_master SET sensitive = 1 WHERE category_id = 'C001'"))
            db.commit()

        sup_sens = client.get(f"/api/v1/staff/grievances/{gid}", headers=s_h)
        ob_sens = client.get(f"/api/v1/staff/grievances/{gid}/workflow", headers=ob_h)
        assert sup_sens.json()["content_redacted"] is True
        assert sup_sens.json()["resolution"] is None
        assert sup_sens.json()["latest_reopening"]["reason"] is None
        assert ob_sens.json()["latest_reopening"]["reason"] is None
        assert "CITIZEN_PRIVATE_DISPUTE_CANARY" not in json.dumps([sup_sens.json(), ob_sens.json()])
        assert client.post(
            f"/api/v1/staff/grievances/{gid}/start",
            headers=ob_h | {"Idempotency-Key": str(uuid.uuid4())},
            json={"expected_version": 6},
        ).status_code == 403
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(prev)
        engine.dispose()
