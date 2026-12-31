from __future__ import annotations

from contextlib import contextmanager
import json
import os
import uuid

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

import backend.app.api.auth_dependencies as auth_dependencies
import backend.app.api.dependencies as api_dependencies
from backend.app.main import app
from backend.app.repositories.identity import IdentityRepository
from backend.tests.grievance_feedback_db_support import (
    apply_migration_008,
    capture_feedback_db_fingerprint,
    cleanup_isolated_grievance_database,
    provision_isolated_feedback_database,
    validate_disposable_grievance_bootstrap,
)
from scripts.verify_grievance_workflow import _make_jwks_and_signer

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def isolated_feedback_db():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip("Set RUN_DB_INTEGRATION_TESTS=true to run PostgreSQL 5C integration tests.")
    bootstrap = validate_disposable_grievance_bootstrap()
    before_parent = capture_feedback_db_fingerprint(bootstrap.engine)
    isolated = provision_isolated_feedback_database(bootstrap, apply_migration_008_flag=True)
    try:
        yield isolated
    finally:
        try:
            cleanup_isolated_grievance_database(bootstrap, isolated)
        finally:
            after_parent = capture_feedback_db_fingerprint(bootstrap.engine)
            bootstrap.engine.dispose()
            assert before_parent == after_parent


def test_postgres_feedback_scenarios_1_through_6_e2e(isolated_feedback_db):
    apply_migration_008(isolated_feedback_db.engine)

    cit1_id = uuid.uuid4()
    cit2_id = uuid.uuid4()
    sup_id = uuid.uuid4()
    off_a_id = uuid.uuid4()
    off_b_id = uuid.uuid4()
    sup_mem = uuid.uuid4()
    off_a_mem = uuid.uuid4()
    off_b_mem = uuid.uuid4()
    other_dept_sup_id = uuid.uuid4()
    other_dept_mem = uuid.uuid4()

    with isolated_feedback_db.engine.begin() as tx:
        for uid in (cit1_id, cit2_id, sup_id, off_a_id, off_b_id, other_dept_sup_id):
            tx.execute(text("INSERT INTO auth.users(id) VALUES (:id)"), {"id": uid})
        for uid, name, role, lang, taluka in (
            (cit1_id, "PG5C Cit 1", "CITIZEN", "en", "Nanded"),
            (cit2_id, "PG5C Cit 2", "CITIZEN", "mr", "Nanded"),
            (sup_id, "PG5C Sup", "STAFF", "en", None),
            (off_a_id, "PG5C Off A", "STAFF", "en", None),
            (off_b_id, "PG5C Off B", "STAFF", "hi", None),
            (other_dept_sup_id, "PG5C Sup D002", "STAFF", "en", None),
        ):
            tx.execute(
                text(
                    "UPDATE app.profiles SET display_name = :n, platform_role = :r, "
                    "preferred_language = :l, taluka_name = :t, is_active = true WHERE id = :id"
                ),
                {"id": uid, "n": name, "r": role, "l": lang, "t": taluka},
            )
        tx.execute(
            text(
                "INSERT INTO app.department_memberships(id, user_id, department_id, department_role, is_active) "
                "VALUES (:sm, :s, 'D001', 'SUPERVISOR', true), (:am, :a, 'D001', 'OFFICER', true), "
                "(:bm, :b, 'D001', 'OFFICER', true), (:om, :o, 'D002', 'SUPERVISOR', true)"
            ),
            {
                "sm": sup_mem, "s": sup_id, "am": off_a_mem, "a": off_a_id,
                "bm": off_b_mem, "b": off_b_id, "om": other_dept_mem, "o": other_dept_sup_id,
            },
        )

    SessionPG = sessionmaker(bind=isolated_feedback_db.engine, autoflush=False, autocommit=False)
    verifier, sign = _make_jwks_and_signer()

    def _repo_dep():
        db = SessionPG()
        try:
            yield IdentityRepository(db)
        finally:
            db.close()

    def _db_dep():
        db = SessionPG()
        try:
            yield db
        finally:
            db.close()

    @contextmanager
    def _open_w():
        db: Session = SessionPG()
        try:
            yield db
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    prev = dict(app.dependency_overrides)
    app.dependency_overrides[auth_dependencies.get_jwt_verifier] = lambda: verifier
    app.dependency_overrides[auth_dependencies.get_identity_repository] = _repo_dep
    app.dependency_overrides[api_dependencies.get_reference_db] = _db_dep
    app.dependency_overrides[api_dependencies.get_writable_session_opener] = lambda: _open_w
    try:
        client = TestClient(app)
        c1_h = {"Authorization": f"Bearer {sign(cit1_id)}"}
        c2_h = {"Authorization": f"Bearer {sign(cit2_id)}"}
        s_h = {"Authorization": f"Bearer {sign(sup_id)}"}
        oa_h = {"Authorization": f"Bearer {sign(off_a_id)}"}
        ob_h = {"Authorization": f"Bearer {sign(off_b_id)}"}
        s2_h = {"Authorization": f"Bearer {sign(other_dept_sup_id)}"}

        # SCENARIO 1 — Successful confirmation (v1 -> v2 -> v3 -> v4 -> CLOSED v5)
        g1 = client.post(
            "/api/v1/grievances",
            headers=c1_h | {"Idempotency-Key": str(uuid.uuid4())},
            json={
                "title": "Scenario 1 water tap leak",
                "description": "Public standpost tap leaking near market entrance.",
                "category_id": "C001",
                "taluka_name": "Nanded",
                "original_language": "en",
            },
        ).json()
        g1_id, g1_sla = g1["grievance_id"], g1["sla_due_at"]
        assert client.post(f"/api/v1/staff/grievances/{g1_id}/assign", headers=s_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"officer_membership_id": str(off_a_mem), "expected_version": 1}).status_code == 200
        assert client.post(f"/api/v1/staff/grievances/{g1_id}/start", headers=oa_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"expected_version": 2}).status_code == 200
        r1 = client.post(f"/api/v1/staff/grievances/{g1_id}/resolve", headers=oa_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"expected_version": 3, "public_resolution_summary": "Replaced standpost tap washer cleanly."}).json()
        assert client.post(f"/api/v1/grievances/{g1_id}/confirm-resolution", headers=c1_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"resolution_id": r1["resolution"]["resolution_id"], "expected_version": 4, "rating": 5}).json()["status"] == "CLOSED"
        tl1 = client.get(f"/api/v1/grievances/{g1_id}/timeline", headers=c1_h).json()
        assert len(tl1["items"]) == 5 and client.get(f"/api/v1/grievances/{g1_id}", headers=c1_h).json()["sla_due_at"] == g1_sla

        # SCENARIO 2 & 5 — Dispute + Reassignment before Resolution + Cycle 2 Confirmation (v1..v10)
        g2 = client.post(
            "/api/v1/grievances",
            headers=c1_h | {"Idempotency-Key": str(uuid.uuid4())},
            json={
                "title": "Scenario 2 road culvert repair",
                "description": "Blocked stormwater culvert flooded lane.",
                "category_id": "C001",
                "taluka_name": "Nanded",
                "original_language": "en",
            },
        ).json()
        g2_id, g2_sla = g2["grievance_id"], g2["sla_due_at"]
        k_sub_a = str(uuid.uuid4())
        assert client.post(f"/api/v1/staff/grievances/{g2_id}/assign", headers=s_h | {"Idempotency-Key": k_sub_a}, json={"officer_membership_id": str(off_a_mem), "expected_version": 1}).status_code == 200
        assert client.post(f"/api/v1/staff/grievances/{g2_id}/start", headers=oa_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"expected_version": 2}).status_code == 200
        r2_c1 = client.post(f"/api/v1/staff/grievances/{g2_id}/resolve", headers=oa_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"expected_version": 3, "public_resolution_summary": "Cleaned silt from culvert grates."}).json()
        k_disp = str(uuid.uuid4())
        d2 = client.post(f"/api/v1/grievances/{g2_id}/dispute", headers=c1_h | {"Idempotency-Key": k_disp}, json={"resolution_id": r2_c1["resolution"]["resolution_id"], "expected_version": 4, "reason": "Culvert flooded again after light drizzle."})
        assert d2.status_code == 200 and d2.json()["status"] == "REOPENED" and d2.json()["version"] == 5

        k_reopen_a = str(uuid.uuid4())
        assert client.post(f"/api/v1/staff/grievances/{g2_id}/assign", headers=s_h | {"Idempotency-Key": k_reopen_a}, json={"officer_membership_id": str(off_a_mem), "expected_version": 5}).status_code == 200
        # Reassign BEFORE resolution emits zero duplicate citizen timeline event
        assert client.post(f"/api/v1/staff/grievances/{g2_id}/reassign", headers=s_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"officer_membership_id": str(off_b_mem), "expected_version": 6, "reason": "Structural engineering specialist takeover."}).status_code == 200
        assert client.post(f"/api/v1/staff/grievances/{g2_id}/start", headers=ob_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"expected_version": 7}).status_code == 200
        r2_c2 = client.post(f"/api/v1/staff/grievances/{g2_id}/resolve", headers=ob_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"expected_version": 8, "public_resolution_summary": "Rebuilt culvert concrete mouth and grate."}).json()
        c2_conf = client.post(f"/api/v1/grievances/{g2_id}/confirm-resolution", headers=c1_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"resolution_id": r2_c2["resolution"]["resolution_id"], "expected_version": 9, "rating": 5})
        assert c2_conf.status_code == 200 and c2_conf.json()["status"] == "CLOSED" and c2_conf.json()["version"] == 10
        tl2 = client.get(f"/api/v1/grievances/{g2_id}/timeline", headers=c1_h).json()
        assert [ev["event_sequence"] for ev in tl2["items"]] == list(range(1, 10))
        assert client.get(f"/api/v1/grievances/{g2_id}", headers=c1_h).json()["sla_due_at"] == g2_sla

        # Verify ASSIGN replay previous_status distinction (SUBMITTED vs REOPENED) & DISPUTE replay
        assert client.post(f"/api/v1/staff/grievances/{g2_id}/assign", headers=s_h | {"Idempotency-Key": k_sub_a}, json={"officer_membership_id": str(off_a_mem), "expected_version": 1}).json()["previous_status"] == "SUBMITTED"
        assert client.post(f"/api/v1/staff/grievances/{g2_id}/assign", headers=s_h | {"Idempotency-Key": k_reopen_a}, json={"officer_membership_id": str(off_a_mem), "expected_version": 5}).json()["previous_status"] == "REOPENED"
        assert client.post(f"/api/v1/grievances/{g2_id}/dispute", headers=c1_h | {"Idempotency-Key": k_disp}, json={"resolution_id": r2_c1["resolution"]["resolution_id"], "expected_version": 4, "reason": "Culvert flooded again after light drizzle."}).json()["version"] == 5

        # SCENARIO 3 & 4 — Confirmed CLOSED -> Reopen -> Cycle 2 Dispute -> Cycle 3 Confirm (3 cycles!)
        g3 = client.post(
            "/api/v1/grievances",
            headers=c1_h | {"Idempotency-Key": str(uuid.uuid4())},
            json={
                "title": "Scenario 3 & 4 three-cycle lamp post",
                "description": "Faulty feeder line along ward bridge.",
                "category_id": "C001",
                "taluka_name": "Nanded",
                "original_language": "en",
            },
        ).json()
        g3_id, g3_trk = g3["grievance_id"], g3["tracking_number"]
        # Cycle 1 -> Confirm -> Reopen
        client.post(f"/api/v1/staff/grievances/{g3_id}/assign", headers=s_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"officer_membership_id": str(off_a_mem), "expected_version": 1})
        client.post(f"/api/v1/staff/grievances/{g3_id}/start", headers=oa_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"expected_version": 2})
        r3_1 = client.post(f"/api/v1/staff/grievances/{g3_id}/resolve", headers=oa_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"expected_version": 3, "public_resolution_summary": "Cycle 1 tightened overhead clamp."}).json()
        r3_1_id = r3_1["resolution"]["resolution_id"]
        assert client.post(f"/api/v1/grievances/{g3_id}/confirm-resolution", headers=c1_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"resolution_id": r3_1_id, "expected_version": 4, "rating": 4}).json()["version"] == 5
        ro3 = client.post(f"/api/v1/grievances/{g3_id}/reopen", headers=c1_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"resolution_id": r3_1_id, "expected_version": 5, "reason": "Bridge lamps went dark again two nights later."})
        assert ro3.status_code == 200 and ro3.json()["status"] == "REOPENED" and ro3.json()["version"] == 6
        # Cycle 2 -> Dispute
        client.post(f"/api/v1/staff/grievances/{g3_id}/assign", headers=s_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"officer_membership_id": str(off_b_mem), "expected_version": 6})
        client.post(f"/api/v1/staff/grievances/{g3_id}/start", headers=ob_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"expected_version": 7})
        r3_2 = client.post(f"/api/v1/staff/grievances/{g3_id}/resolve", headers=ob_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"expected_version": 8, "public_resolution_summary": "Cycle 2 replaced fuse box."}).json()
        r3_2_id = r3_2["resolution"]["resolution_id"]
        assert client.post(f"/api/v1/grievances/{g3_id}/dispute", headers=c1_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"resolution_id": r3_2_id, "expected_version": 9, "reason": "West lamp span still unlit on bridge."}).json()["version"] == 10
        # Cycle 3 -> Confirm
        client.post(f"/api/v1/staff/grievances/{g3_id}/assign", headers=s_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"officer_membership_id": str(off_a_mem), "expected_version": 10})
        client.post(f"/api/v1/staff/grievances/{g3_id}/start", headers=oa_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"expected_version": 11})
        r3_3 = client.post(f"/api/v1/staff/grievances/{g3_id}/resolve", headers=oa_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"expected_version": 12, "public_resolution_summary": "Cycle 3 replaced underground cable section."}).json()
        r3_3_id = r3_3["resolution"]["resolution_id"]
        assert client.post(f"/api/v1/grievances/{g3_id}/confirm-resolution", headers=c1_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"resolution_id": r3_3_id, "expected_version": 13, "rating": 5}).json()["version"] == 14
        assert client.get(f"/api/v1/grievances/track/{g3_trk}", headers=c1_h).json()["tracking_number"] == g3_trk
        fb_h3 = client.get(f"/api/v1/grievances/{g3_id}/feedback", headers=c1_h).json()
        assert fb_h3["total_items"] == 3 and fb_h3["reopening_count"] == 2 and fb_h3["cycles"][0]["feedback"]["decision"] == "CONFIRM"

        # SCENARIO 6 — Cross-citizen, cross-dept, inactive membership/profile, sensitive policy escalation & historic replay after revocation
        assert client.get(f"/api/v1/grievances/{g3_id}/feedback", headers=c2_h).status_code == 404
        assert client.get(f"/api/v1/staff/grievances/{g3_id}", headers=s2_h).status_code == 404

        with isolated_feedback_db.engine.begin() as tx:
            tx.execute(text("UPDATE app.profiles SET is_active = false WHERE id = :c"), {"c": cit1_id})
        assert client.post(f"/api/v1/grievances/{g2_id}/dispute", headers=c1_h | {"Idempotency-Key": k_disp}, json={"resolution_id": r2_c1["resolution"]["resolution_id"], "expected_version": 4, "reason": "Culvert flooded again after light drizzle."}).status_code == 403
        with isolated_feedback_db.engine.begin() as tx:
            tx.execute(text("UPDATE app.profiles SET is_active = true WHERE id = :c"), {"c": cit1_id})
            tx.execute(text("UPDATE app.grievance_category_master SET sensitive = true WHERE category_id = 'C001'"))
        assert client.get(f"/api/v1/staff/grievances/{g3_id}", headers=s_h).json()["content_redacted"] is True
        assert client.get(f"/api/v1/staff/grievances/{g3_id}", headers=s_h).json()["latest_reopening"]["reason"] is None
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(prev)
