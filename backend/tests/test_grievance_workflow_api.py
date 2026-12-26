from __future__ import annotations

import json
import uuid

from fastapi.testclient import TestClient

import backend.app.api.auth_dependencies as auth_dependencies
import backend.app.api.dependencies as api_dependencies
from backend.app.main import app
from scripts.verify_grievance_workflow import _make_jwks_and_signer, _seed_workflow_sqlite


def test_workflow_api_full_lifecycle_headers_filters_and_openapi():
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
        sup_hdr = {"Authorization": f"Bearer {sign(ids['supervisor_d001'])}"}
        off_a_hdr = {"Authorization": f"Bearer {sign(ids['officer_d001_a'])}"}
        off_b_hdr = {"Authorization": f"Bearer {sign(ids['officer_d001_b'])}"}

        # 400 invalid Idempotency-Key
        no_idem = client.post(
            f"/api/v1/staff/grievances/{uuid.uuid4()}/assign",
            headers=sup_hdr,
            json={"officer_membership_id": str(mem_ids["off_d001_a"]), "expected_version": 1},
        )
        assert no_idem.status_code == 400
        assert no_idem.json()["error"]["code"] == "INVALID_IDEMPOTENCY_KEY"

        # 422 unexpected query param on workflow endpoints
        bad_q = client.get(
            "/api/v1/departments/D001/officers?extra=1",
            headers=sup_hdr,
        )
        assert bad_q.status_code == 422
        assert bad_q.json()["error"]["code"] == "VALIDATION_ERROR"

        # Submit two grievances
        sub1 = client.post(
            "/api/v1/grievances",
            headers=c_hdr | {"Idempotency-Key": str(uuid.uuid4())},
            json={
                "title": "Water tank overflow in Ward 1",
                "description": "Overhead water tank valve stuck open since morning.",
                "category_id": "C001",
                "taluka_name": "Nanded",
                "original_language": "en",
            },
        )
        assert sub1.status_code == 201
        gid1 = sub1.json()["grievance_id"]
        track1 = sub1.json()["tracking_number"]

        # Assign to Officer A -> reassign to Officer B -> start -> resolve
        k_assign_api = str(uuid.uuid4())
        assign_resp = client.post(
            f"/api/v1/staff/grievances/{gid1}/assign",
            headers=sup_hdr | {"Idempotency-Key": k_assign_api},
            json={
                "officer_membership_id": str(mem_ids["off_d001_a"]),
                "expected_version": 1,
                "assignment_reason": "Primary ward engineer",
            },
        )
        assert assign_resp.status_code == 200
        assert "no-store" in assign_resp.headers.get("cache-control", "")

        k_reassign_api = str(uuid.uuid4())
        reassign_resp = client.post(
            f"/api/v1/staff/grievances/{gid1}/reassign",
            headers=sup_hdr | {"Idempotency-Key": k_reassign_api},
            json={
                "officer_membership_id": str(mem_ids["off_d001_b"]),
                "expected_version": 2,
                "reason": "Escalated priority handoff",
            },
        )
        assert reassign_resp.status_code == 200

        # Officer B sees it on /assigned-to-me with status filter
        queue_b = client.get(
            "/api/v1/staff/grievances/assigned-to-me?status=ASSIGNED&department_id=D001",
            headers=off_b_hdr,
        )
        assert queue_b.status_code == 200
        assert queue_b.json()["total_items"] == 1
        assert queue_b.json()["items"][0]["is_assigned"] is True

        # Start work & resolve
        k_start_api = str(uuid.uuid4())
        start_resp = client.post(
            f"/api/v1/staff/grievances/{gid1}/start",
            headers=off_b_hdr | {"Idempotency-Key": k_start_api},
            json={"expected_version": 3},
        )
        assert start_resp.status_code == 200
        assert start_resp.json()["allowed_actions"] == ["RESOLVE"]

        resolve_resp = client.post(
            f"/api/v1/staff/grievances/{gid1}/resolve",
            headers=off_b_hdr | {"Idempotency-Key": str(uuid.uuid4())},
            json={
                "expected_version": 4,
                "public_resolution_summary": "Replaced faulty overhead tank float valve and verified.",
                "internal_resolution_notes": "Checked telemetry pressure log.",
            },
        )
        assert resolve_resp.status_code == 200
        assert resolve_resp.json()["status"] == "RESOLVED"
        assert resolve_resp.json()["allowed_actions"] == []

        # Historically consistent HTTP idempotent replays after resolution
        assign_replay_http = client.post(
            f"/api/v1/staff/grievances/{gid1}/assign",
            headers=sup_hdr | {"Idempotency-Key": k_assign_api},
            json={
                "officer_membership_id": str(mem_ids["off_d001_a"]),
                "expected_version": 1,
                "assignment_reason": "Primary ward engineer",
            },
        )
        assert assign_replay_http.status_code == 200
        assert assign_replay_http.headers.get("Idempotency-Replayed") == "true"
        r_body = assign_replay_http.json()
        o_body = assign_resp.json()
        assert r_body["status"] == o_body["status"] == "ASSIGNED"
        assert r_body["version"] == o_body["version"] == 2
        assert r_body["active_assignment"]["assignment_id"] == o_body["active_assignment"]["assignment_id"]
        assert r_body["active_assignment"]["officer_membership_id"] == o_body["active_assignment"]["officer_membership_id"]
        assert r_body["active_assignment"]["is_active"] is True
        assert r_body["active_assignment"]["ended_at"] is None
        assert r_body["resolution"] is None
        assert r_body["allowed_actions"] == []
        assert r_body["idempotent_replay"] is True

        reassign_replay_http = client.post(
            f"/api/v1/staff/grievances/{gid1}/reassign",
            headers=sup_hdr | {"Idempotency-Key": k_reassign_api},
            json={
                "officer_membership_id": str(mem_ids["off_d001_b"]),
                "expected_version": 2,
                "reason": "Escalated priority handoff",
            },
        )
        assert reassign_replay_http.status_code == 200
        assert reassign_replay_http.headers.get("Idempotency-Replayed") == "true"
        rr_body = reassign_replay_http.json()
        or_body = reassign_resp.json()
        assert rr_body["status"] == or_body["status"] == "ASSIGNED"
        assert rr_body["version"] == or_body["version"] == 3
        assert rr_body["active_assignment"]["assignment_id"] == or_body["active_assignment"]["assignment_id"]
        assert rr_body["active_assignment"]["is_active"] is True
        assert rr_body["active_assignment"]["ended_at"] is None
        assert rr_body["resolution"] is None
        assert rr_body["allowed_actions"] == []

        # Former assignee Officer B cannot replay START_WORK after resolution (403)
        stale_start_http = client.post(
            f"/api/v1/staff/grievances/{gid1}/start",
            headers=off_b_hdr | {"Idempotency-Key": k_start_api},
            json={"expected_version": 3},
        )
        assert stale_start_http.status_code == 403

        # Track endpoint & citizen detail expose public resolution without internal notes
        track_resp = client.get(f"/api/v1/grievances/track/{track1}", headers=c_hdr)
        assert track_resp.status_code == 200
        assert track_resp.json()["resolution"]["resolved_within_sla"] is True
        assert "telemetry pressure" not in json.dumps(track_resp.json())

        # Mandatory reassignment reason rejected cleanly when missing or < 10 chars
        for bad_payload in (
            {"officer_membership_id": str(mem_ids["off_d001_a"]), "expected_version": 2},
            {"officer_membership_id": str(mem_ids["off_d001_a"]), "expected_version": 2, "reason": "   "},
            {"officer_membership_id": str(mem_ids["off_d001_a"]), "expected_version": 2, "reason": "Short"},
        ):
            bad_re = client.post(
                f"/api/v1/staff/grievances/{gid1}/reassign",
                headers=sup_hdr | {"Idempotency-Key": str(uuid.uuid4())},
                json=bad_payload,
            )
            assert bad_re.status_code == 422
            assert bad_re.json()["error"]["code"] == "VALIDATION_ERROR"

        # Supervisor workflow history contains full audit + both assignments
        hist = client.get(f"/api/v1/staff/grievances/{gid1}/workflow", headers=sup_hdr)
        assert hist.status_code == 200
        assert len(hist.json()["assignment_history"]) == 2
        assert len(hist.json()["audit_trail"]) == 4
        assert hist.json()["resolution"]["internal_resolution_notes"] == "Checked telemetry pressure log."

        # Check static artifacts/openapi.json matches runtime
        with open("artifacts/openapi.json", encoding="utf-8") as fh:
            static_spec = json.load(fh)
        runtime_spec = app.openapi()
        for path in (
            "/api/v1/departments/{department_id}/officers",
            "/api/v1/departments/{department_id}/workload",
            "/api/v1/staff/grievances/assigned-to-me",
            "/api/v1/staff/grievances/{grievance_id}/assign",
            "/api/v1/staff/grievances/{grievance_id}/reassign",
            "/api/v1/staff/grievances/{grievance_id}/start",
            "/api/v1/staff/grievances/{grievance_id}/resolve",
            "/api/v1/staff/grievances/{grievance_id}/workflow",
        ):
            assert path in static_spec["paths"]
            assert path in runtime_spec["paths"]
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(prev)
        engine.dispose()
