from __future__ import annotations

from datetime import timedelta
import json
import uuid

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from backend.app.database.base import Base
from backend.app.models import (
    Department,
    DepartmentMembership,
    Grievance,
    GrievanceAssignment,
    GrievanceCategory,
    GrievanceEvent,
    GrievanceResolution,
    GrievanceWorkflowAudit,
    GrievanceWorkflowRequest,
    Profile,
    Taluka,
)
from backend.app.repositories import (
    CategoryRepository,
    DepartmentRepository,
    GrievanceEventRepository,
    GrievanceRepository,
    GrievanceWorkflowRepository,
    TalukaRepository,
)
from backend.app.repositories.profile import ProfileRepository
from backend.app.schemas.auth import AuthenticatedUserContext, DepartmentMembershipSummary
from backend.app.schemas.grievance import GrievanceCreateRequest, GrievanceStatus, WorkflowAction
from backend.app.schemas.grievance_workflow import (
    GrievanceAssignRequest,
    GrievanceReassignRequest,
    GrievanceResolveRequest,
    GrievanceStartWorkRequest,
)
from backend.app.schemas.identity import DepartmentRole, PlatformRole, PreferredLanguage
from backend.app.services.authorization import AuthorizationError
from backend.app.services.exceptions import (
    SensitiveWorkflowRestrictedError,
    WorkflowActionForbiddenError,
)
from backend.app.services.grievance import GrievanceService
from backend.app.services.grievance_workflow import GrievanceWorkflowService
from fastapi.testclient import TestClient
import backend.app.api.auth_dependencies as auth_dependencies
import backend.app.api.dependencies as api_dependencies
from backend.app.main import app
from scripts.verify_grievance_workflow import _make_jwks_and_signer, _seed_workflow_sqlite


def test_workflow_privacy_and_visibility_matrix_offline():
    engine, SessionLocal, ids, mem_ids, repo_dep, db_dep, open_writable = _seed_workflow_sqlite()
    verifier, sign = _make_jwks_and_signer()

    # Add a 3rd unassigned active officer C in D001 + reassign/resolve scenario
    off_c_id = uuid.UUID("cccccccc-cccc-4ccc-8ccc-ccccccccccc9")
    off_c_mem = uuid.UUID("22222222-2222-4222-8222-222222222229")
    with SessionLocal() as db:
        db.add(
            Profile(
                id=off_c_id,
                display_name="Officer C Peer",
                platform_role="STAFF",
                preferred_language="en",
                taluka_name=None,
                is_active=True,
            )
        )
        db.add(
            DepartmentMembership(
                id=off_c_mem,
                user_id=off_c_id,
                department_id="D001",
                department_role="OFFICER",
                is_active=True,
            )
        )
        db.commit()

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
        off_c_hdr = {"Authorization": f"Bearer {sign(off_c_id)}"}
        off_d2_hdr = {"Authorization": f"Bearer {sign(ids['officer_d002'])}"}
        admin_hdr = {"Authorization": f"Bearer {sign(ids['admin'])}"}

        # 1. Sensitive grievance assigned -> keeps free-text & content strictly redacted for staff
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
        client.post(
            f"/api/v1/staff/grievances/{sens_id}/assign",
            headers=sup_hdr | {"Idempotency-Key": str(uuid.uuid4())},
            json={
                "officer_membership_id": str(mem_ids["off_d001_a"]),
                "expected_version": 1,
                "assignment_reason": "CANARY_SENSITIVE_ASSIGN_REASON",
            },
        )
        for staff_hdr in (sup_hdr, off_a_hdr):
            detail = client.get(f"/api/v1/staff/grievances/{sens_id}", headers=staff_hdr)
            wf = client.get(f"/api/v1/staff/grievances/{sens_id}/workflow", headers=staff_hdr)
            assert detail.status_code == 200 and wf.status_code == 200
            raw = json.dumps([detail.json(), wf.json()])
            for secret in (
                "SENSITIVE_CANARY_TITLE_XYZ",
                "SENSITIVE_CANARY_DESCRIPTION_XYZ",
                "SENSITIVE_CANARY_LOCATION_XYZ",
                "CANARY_SENSITIVE_ASSIGN_REASON",
            ):
                assert secret not in raw

        # 2. Normal grievance assigned -> started by A -> reassigned to B -> resolved by B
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
                "assignment_reason": "CANARY_ASSIGN_REASON_882",
            },
        )
        client.post(
            f"/api/v1/staff/grievances/{reg_id}/start",
            headers=off_a_hdr | {"Idempotency-Key": str(uuid.uuid4())},
            json={"expected_version": 2},
        )
        re_resp = client.post(
            f"/api/v1/staff/grievances/{reg_id}/reassign",
            headers=sup_hdr | {"Idempotency-Key": str(uuid.uuid4())},
            json={
                "officer_membership_id": str(mem_ids["off_d001_b"]),
                "expected_version": 3,
                "reason": "CANARY_REASSIGN_REASON_773",
            },
        )
        # Reassignment preserves IN_PROGRESS!
        assert re_resp.status_code == 200
        assert re_resp.json()["status"] == "IN_PROGRESS"

        # Current assignee Officer B sees their active assignment, NOT A's assignment reason or reassignment reason
        off_b_wf = client.get(f"/api/v1/staff/grievances/{reg_id}/workflow", headers=off_b_hdr)
        assert off_b_wf.status_code == 200
        assert "CANARY_ASSIGN_REASON_882" not in json.dumps(off_b_wf.json())
        assert "CANARY_REASSIGN_REASON_773" not in json.dumps(off_b_wf.json())

        # Former Officer A cannot see reassignment reason even mid-work
        off_a_mid_wf = client.get(f"/api/v1/staff/grievances/{reg_id}/workflow", headers=off_a_hdr)
        assert off_a_mid_wf.status_code == 200
        assert "CANARY_REASSIGN_REASON_773" not in json.dumps(off_a_mid_wf.json())

        # Officer B resolves directly without calling /start
        res_resp = client.post(
            f"/api/v1/staff/grievances/{reg_id}/resolve",
            headers=off_b_hdr | {"Idempotency-Key": str(uuid.uuid4())},
            json={
                "expected_version": 4,
                "public_resolution_summary": "Secured footbridge planks with galvanized bolts.",
                "internal_resolution_notes": "CANARY_INTERNAL_NOTES_991",
            },
        )
        assert res_resp.status_code == 200 and res_resp.json()["status"] == "RESOLVED"

        # Former Officer A & Unassigned Peer Officer C see public summary only — ZERO internal notes or reasons
        for unauthorized_hdr in (off_a_hdr, off_c_hdr):
            d = client.get(f"/api/v1/staff/grievances/{reg_id}", headers=unauthorized_hdr)
            w = client.get(f"/api/v1/staff/grievances/{reg_id}/workflow", headers=unauthorized_hdr)
            assert d.status_code == 200 and w.status_code == 200
            assert d.json()["resolution"]["public_resolution_summary"] == "Secured footbridge planks with galvanized bolts."
            assert d.json()["resolution"]["internal_resolution_notes"] is None
            assert d.json()["allowed_actions"] == []
            assert w.json()["assignment_history"] == []
            assert w.json()["audit_trail"] == []
            raw_unauth = json.dumps([d.json(), w.json()])
            for secret in ("CANARY_INTERNAL_NOTES_991", "CANARY_REASSIGN_REASON_773", "CANARY_ASSIGN_REASON_882"):
                assert secret not in raw_unauth

        # Resolution author Officer B CAN see own internal notes, NOT supervisor reassignment reason
        b_detail = client.get(f"/api/v1/staff/grievances/{reg_id}", headers=off_b_hdr)
        b_wf = client.get(f"/api/v1/staff/grievances/{reg_id}/workflow", headers=off_b_hdr)
        assert b_detail.json()["resolution"]["internal_resolution_notes"] == "CANARY_INTERNAL_NOTES_991"
        assert "CANARY_REASSIGN_REASON_773" not in json.dumps(b_wf.json())

        # Supervisor sees all audit/notes
        s_wf = client.get(f"/api/v1/staff/grievances/{reg_id}/workflow", headers=sup_hdr)
        s_raw = json.dumps(s_wf.json())
        assert "CANARY_INTERNAL_NOTES_991" in s_raw
        assert "CANARY_REASSIGN_REASON_773" in s_raw
        assert "CANARY_ASSIGN_REASON_882" in s_raw

        # Cross-dept Officer D002 -> 404, Admin -> 403, Citizen non-owner -> 404
        assert client.get(f"/api/v1/staff/grievances/{reg_id}", headers=off_d2_hdr).status_code == 404
        assert client.get(f"/api/v1/staff/grievances/{reg_id}", headers=admin_hdr).status_code == 403
        assert client.get(f"/api/v1/grievances/{reg_id}", headers=c2_hdr).status_code == 404

        # Category becomes sensitive after submission -> content becomes redacted & notes suppressed
        with SessionLocal() as db:
            cat = db.query(GrievanceCategory).filter(GrievanceCategory.category_id == "C001").one()
            cat.sensitive = True
            db.commit()
        after_sens = client.get(f"/api/v1/staff/grievances/{reg_id}", headers=sup_hdr)
        assert after_sens.status_code == 200
        assert after_sens.json()["content_redacted"] is True
        assert after_sens.json()["title"] is None
        assert after_sens.json()["resolution"] is None
        assert "CANARY_INTERNAL_NOTES_991" not in json.dumps(after_sens.json())

        # Inactive membership & inactive profile blocked 403
        with SessionLocal() as db:
            mem = db.query(DepartmentMembership).filter(DepartmentMembership.user_id == ids["officer_d001_b"]).one()
            mem.is_active = False
            db.commit()
        assert client.get(f"/api/v1/staff/grievances/{reg_id}", headers=off_b_hdr).status_code == 403

        with SessionLocal() as db:
            prof = db.query(Profile).filter(Profile.id == ids["supervisor_d001"]).one()
            prof.is_active = False
            db.commit()
        assert client.get(f"/api/v1/staff/grievances/{reg_id}", headers=sup_hdr).status_code == 403

        # Citizen owner sees public resolution without internal notes or staff display names
        cit_d = client.get(f"/api/v1/grievances/{reg_id}", headers=c_hdr)
        cit_t = client.get(f"/api/v1/grievances/track/{reg_track}", headers=c_hdr)
        cit_tl = client.get(f"/api/v1/grievances/{reg_id}/timeline", headers=c_hdr)
        assert len(cit_tl.json()["items"]) == 4
        for forbidden in ("CANARY_INTERNAL_NOTES_991", "CANARY_REASSIGN_REASON_773", "Officer B", str(mem_ids["off_d001_b"])):
            assert forbidden not in json.dumps([cit_d.json(), cit_t.json(), cit_tl.json()])
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(prev)
        engine.dispose()
