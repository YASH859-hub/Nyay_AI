from __future__ import annotations

import json
import uuid

from fastapi.testclient import TestClient

import backend.app.api.auth_dependencies as auth_dependencies
import backend.app.api.dependencies as api_dependencies
from backend.app.main import app
from scripts.verify_grievance_feedback import _seed_feedback_sqlite
from scripts.verify_grievance_workflow import _make_jwks_and_signer


def test_feedback_api_routes_headers_pagination_and_replay():
    engine, _sl, ids, mem_ids, repo_dep, db_dep, open_writable = _seed_feedback_sqlite()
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

        # 400 on missing/invalid Idempotency-Key & 422 on unexpected query param
        gid_tmp = uuid.uuid4()
        assert client.post(
            f"/api/v1/grievances/{gid_tmp}/confirm-resolution",
            headers=c_h,
            json={"resolution_id": str(uuid.uuid4()), "expected_version": 4},
        ).status_code == 400
        assert client.get(f"/api/v1/grievances/{gid_tmp}/feedback?extra=1", headers=c_h).status_code == 422

        # Submit -> Assign -> Start -> Resolve -> Dispute -> Assign -> Start -> Resolve -> Confirm
        sub = client.post(
            "/api/v1/grievances",
            headers=c_h | {"Idempotency-Key": str(uuid.uuid4())},
            json={
                "title": "API Phase 5C streetlight wiring",
                "description": "Pole 14 spark hazard reported in Marathi / हिंदी.",
                "category_id": "C001",
                "taluka_name": "Nanded",
                "original_language": "mr",
            },
        )
        assert sub.status_code == 201
        gid = sub.json()["grievance_id"]
        tracking = sub.json()["tracking_number"]

        client.post(f"/api/v1/staff/grievances/{gid}/assign", headers=s_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"officer_membership_id": str(mem_ids["off_d001_a"]), "expected_version": 1})
        client.post(f"/api/v1/staff/grievances/{gid}/start", headers=oa_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"expected_version": 2})
        r1 = client.post(
            f"/api/v1/staff/grievances/{gid}/resolve",
            headers=oa_h | {"Idempotency-Key": str(uuid.uuid4())},
            json={"expected_version": 3, "public_resolution_summary": "Tightened pole junction terminals cleanly.", "internal_resolution_notes": "API_SECRET_INTERNAL"},
        )
        rid1 = r1.json()["resolution"]["resolution_id"]

        # Citizen detail & tracking both expose available_actions
        d1 = client.get(f"/api/v1/grievances/{gid}", headers=c_h)
        t1 = client.get(f"/api/v1/grievances/track/{tracking}", headers=c_h)
        assert d1.status_code == 200 and t1.status_code == 200
        assert d1.json()["available_actions"] == ["CONFIRM_RESOLUTION", "DISPUTE_RESOLUTION"]
        assert d1.json()["has_pending_resolution_review"] is True
        assert t1.json()["available_actions"] == ["CONFIRM_RESOLUTION", "DISPUTE_RESOLUTION"]

        # Dispute (Hindi Unicode reason) -> REOPENED v5
        k_disp = str(uuid.uuid4())
        disp = client.post(
            f"/api/v1/grievances/{gid}/dispute",
            headers=c_h | {"Idempotency-Key": k_disp},
            json={"resolution_id": rid1, "expected_version": 4, "reason": "खंभे पर अभी भी बिजली नहीं आ रही है।"},
        )
        assert disp.status_code == 200
        assert "no-store" in disp.headers.get("cache-control", "")
        assert disp.json()["status"] == "REOPENED" and disp.json()["version"] == 5

        # Supervisor reopened queue shows grievance + reopening context + workload reopened_count=1
        rq = client.get("/api/v1/staff/grievances?department_id=D001&status=REOPENED", headers=s_h)
        assert rq.status_code == 200 and rq.json()["total_items"] == 1
        sd = client.get(f"/api/v1/staff/grievances/{gid}", headers=s_h)
        assert sd.json()["allowed_actions"] == ["ASSIGN"]
        assert sd.json()["latest_reopening"]["reopening_source"] == "RESOLUTION_DISPUTE"
        wl = client.get("/api/v1/departments/D001/workload", headers=s_h)
        assert wl.json()["reopened_count"] == 1 and wl.json()["open_total"] == 1

        # Fresh assignment on REOPENED + Start + Cycle 2 Resolve -> Confirm
        client.post(f"/api/v1/staff/grievances/{gid}/assign", headers=s_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"officer_membership_id": str(mem_ids["off_d001_a"]), "expected_version": 5})
        client.post(f"/api/v1/staff/grievances/{gid}/start", headers=oa_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"expected_version": 6})
        r2 = client.post(
            f"/api/v1/staff/grievances/{gid}/resolve",
            headers=oa_h | {"Idempotency-Key": str(uuid.uuid4())},
            json={"expected_version": 7, "public_resolution_summary": "Replaced burnt feeder fuse and tested voltage."},
        )
        rid2 = r2.json()["resolution"]["resolution_id"]

        conf = client.post(
            f"/api/v1/grievances/{gid}/confirm-resolution",
            headers=c_h | {"Idempotency-Key": str(uuid.uuid4())},
            json={"resolution_id": rid2, "expected_version": 8, "rating": 5},
        )
        assert conf.status_code == 200 and conf.json()["status"] == "CLOSED" and conf.json()["version"] == 9

        # Replay of DISPUTE returns v5 REOPENED with Idempotency-Replayed header
        disp_rep = client.post(
            f"/api/v1/grievances/{gid}/dispute",
            headers=c_h | {"Idempotency-Key": k_disp},
            json={"resolution_id": rid1, "expected_version": 4, "reason": "खंभे पर अभी भी बिजली नहीं आ रही है।"},
        )
        assert disp_rep.status_code == 200
        assert disp_rep.headers.get("Idempotency-Replayed") == "true"
        assert disp_rep.json()["idempotent_replay"] is True and disp_rep.json()["version"] == 5

        # Paginated feedback history (page_size=1) exposes cycles 1 & 2 cleanly without internal staff notes
        p1 = client.get(f"/api/v1/grievances/{gid}/feedback?page=1&page_size=1", headers=c_h)
        p2 = client.get(f"/api/v1/grievances/{gid}/feedback?page=2&page_size=1", headers=c_h)
        p3 = client.get(f"/api/v1/grievances/{gid}/feedback?page=3&page_size=1", headers=c_h)
        assert p1.status_code == 200 and p1.json()["has_next"] is True and p1.json()["cycles"][0]["resolution_cycle"] == 1
        assert p2.status_code == 200 and p2.json()["has_next"] is False and p2.json()["cycles"][0]["resolution_cycle"] == 2
        assert p3.status_code == 200 and p3.json()["cycles"] == [] and p3.json()["total_items"] == 2
        assert p3.json()["latest_resolution_cycle"] == 2
        assert p3.json()["available_actions"] == ["REOPEN_CLOSED_GRIEVANCE"]
        assert p3.json()["latest_feedback_decision"] == "CONFIRM"
        assert "API_SECRET_INTERNAL" not in json.dumps([p1.json(), p2.json(), p3.json()])
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(prev)
        engine.dispose()
