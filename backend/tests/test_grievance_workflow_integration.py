from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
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
from backend.tests.grievance_workflow_db_support import (
    apply_migration_007,
    capture_workflow_db_fingerprint,
    cleanup_isolated_grievance_database,
    provision_isolated_workflow_database,
    validate_disposable_grievance_bootstrap,
)
from scripts.verify_grievance_workflow import _make_jwks_and_signer

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def isolated_workflow_db():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip("Set RUN_DB_INTEGRATION_TESTS=true to run PostgreSQL workflow integration tests.")
    bootstrap = validate_disposable_grievance_bootstrap()
    before_parent = capture_workflow_db_fingerprint(bootstrap.engine)
    isolated = provision_isolated_workflow_database(bootstrap, apply_migration_007_flag=True)
    try:
        yield isolated
    finally:
        try:
            cleanup_isolated_grievance_database(bootstrap, isolated)
        finally:
            after_parent = capture_workflow_db_fingerprint(bootstrap.engine)
            bootstrap.engine.dispose()
            assert before_parent == after_parent


def test_postgres_workflow_e2e_privacy_replay_and_reassignment_continuity(isolated_workflow_db):
    apply_migration_007(isolated_workflow_db.engine)

    cit_id = uuid.uuid4()
    sup_id = uuid.uuid4()
    off_a_id = uuid.uuid4()
    off_b_id = uuid.uuid4()
    off_c_id = uuid.uuid4()
    sup_mem = uuid.uuid4()
    off_a_mem = uuid.uuid4()
    off_b_mem = uuid.uuid4()
    off_c_mem = uuid.uuid4()

    with isolated_workflow_db.engine.begin() as tx:
        sens_cat, sens_dept = tx.execute(
            text(
                "SELECT category_id, responsible_department_id "
                "FROM app.grievance_category_master "
                "WHERE sensitive IS TRUE ORDER BY category_id LIMIT 1"
            )
        ).one()

        for uid in (cit_id, sup_id, off_a_id, off_b_id, off_c_id):
            tx.execute(text("INSERT INTO auth.users(id) VALUES (:id)"), {"id": uid})

        for uid, name, role, lang, taluka in (
            (cit_id, "PG Cit", "CITIZEN", "en", "Nanded"),
            (sup_id, "PG Sup", "STAFF", "en", None),
            (off_a_id, "PG Off A", "STAFF", "en", None),
            (off_b_id, "PG Off B", "STAFF", "mr", None),
            (off_c_id, "PG Off C", "STAFF", "hi", None),
        ):
            tx.execute(
                text(
                    "UPDATE app.profiles "
                    "SET display_name = :name, platform_role = :role, "
                    "preferred_language = :lang, taluka_name = :taluka, is_active = true "
                    "WHERE id = :uid"
                ),
                {"uid": uid, "name": name, "role": role, "lang": lang, "taluka": taluka},
            )

        tx.execute(
            text(
                "INSERT INTO app.department_memberships(id, user_id, department_id, department_role, is_active) "
                "VALUES (:sm, :sup, 'D001', 'SUPERVISOR', true), "
                "(:oam, :oa, 'D001', 'OFFICER', true), "
                "(:obm, :ob, 'D001', 'OFFICER', true), "
                "(:ocm, :oc, 'D001', 'OFFICER', true)"
            ),
            {
                "sm": sup_mem,
                "sup": sup_id,
                "oam": off_a_mem,
                "oa": off_a_id,
                "obm": off_b_mem,
                "ob": off_b_id,
                "ocm": off_c_mem,
                "oc": off_c_id,
            },
        )
        tx.execute(
            text(
                "INSERT INTO app.department_memberships(id, user_id, department_id, department_role, is_active) "
                "VALUES (:mid, :uid, :dept, 'SUPERVISOR', true) "
                "ON CONFLICT (user_id, department_id) DO UPDATE "
                "SET department_role = 'SUPERVISOR', is_active = true"
            ),
            {"mid": uuid.uuid4(), "uid": sup_id, "dept": sens_dept},
        )
        sens_off_mem = tx.execute(
            text(
                "INSERT INTO app.department_memberships(id, user_id, department_id, department_role, is_active) "
                "VALUES (:mid, :uid, :dept, 'OFFICER', true) "
                "ON CONFLICT (user_id, department_id) DO UPDATE "
                "SET department_role = 'OFFICER', is_active = true "
                "RETURNING id"
            ),
            {"mid": uuid.uuid4(), "uid": off_a_id, "dept": sens_dept},
        ).scalar_one()

    SessionPG = sessionmaker(bind=isolated_workflow_db.engine, autoflush=False, autocommit=False)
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
    def _open_writable():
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
    app.dependency_overrides[api_dependencies.get_writable_session_opener] = (
        lambda: _open_writable
    )
    try:
        client = TestClient(app)
        c_hdr = {"Authorization": f"Bearer {sign(cit_id)}"}
        s_hdr = {"Authorization": f"Bearer {sign(sup_id)}"}
        oa_hdr = {"Authorization": f"Bearer {sign(off_a_id)}"}
        ob_hdr = {"Authorization": f"Bearer {sign(off_b_id)}"}
        oc_hdr = {"Authorization": f"Bearer {sign(off_c_id)}"}

        sub = client.post(
            "/api/v1/grievances",
            headers=c_hdr | {"Idempotency-Key": str(uuid.uuid4())},
            json={
                "title": "PostgreSQL integration grievance",
                "description": "Live PG17 workflow test case for Scenarios A, B, and C.",
                "category_id": "C001",
                "taluka_name": "Nanded",
                "original_language": "en",
            },
        )
        assert sub.status_code == 201
        gid = sub.json()["grievance_id"]
        orig_sla = sub.json()["sla_due_at"]

        # Concurrent assign race
        k_assign_a = str(uuid.uuid4())
        k_assign_b = str(uuid.uuid4())

        def _attempt_assign(officer_mem: uuid.UUID, key: str):
            return client.post(
                f"/api/v1/staff/grievances/{gid}/assign",
                headers=s_hdr | {"Idempotency-Key": key},
                json={
                    "officer_membership_id": str(officer_mem),
                    "expected_version": 1,
                    "assignment_reason": "PG17_CANARY_ASSIGN_REASON",
                },
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_attempt_assign, off_a_mem, k_assign_a)
            f2 = pool.submit(_attempt_assign, off_b_mem, k_assign_b)
            r1, r2 = f1.result(), f2.result()

        assert sorted((r1.status_code, r2.status_code)) == [200, 409]
        winner = r1 if r1.status_code == 200 else r2
        win_key = k_assign_a if winner is r1 else k_assign_b
        win_off_mem = uuid.UUID(winner.json()["active_assignment"]["officer_membership_id"])
        first_hdr = oa_hdr if win_off_mem == off_a_mem else ob_hdr
        second_mem = off_b_mem if win_off_mem == off_a_mem else off_a_mem
        second_hdr = ob_hdr if second_mem == off_b_mem else oa_hdr

        # First assignee starts work (IN_PROGRESS, v3)
        k_start = str(uuid.uuid4())
        r_st = client.post(
            f"/api/v1/staff/grievances/{gid}/start",
            headers=first_hdr | {"Idempotency-Key": k_start},
            json={"expected_version": 2},
        )
        assert r_st.status_code == 200 and r_st.json()["status"] == "IN_PROGRESS" and r_st.json()["version"] == 3

        # Scenario C: Reassign IN_PROGRESS grievance with mandatory Marathi reason -> stays IN_PROGRESS
        k_reassign = str(uuid.uuid4())
        r_re = client.post(
            f"/api/v1/staff/grievances/{gid}/reassign",
            headers=s_hdr | {"Idempotency-Key": k_reassign},
            json={
                "officer_membership_id": str(second_mem),
                "expected_version": 3,
                "reason": "PG17_CANARY_REASSIGN_REASON क्षेत्रीय कार्यभार संतुलन",
            },
        )
        assert r_re.status_code == 200
        assert r_re.json()["status"] == "IN_PROGRESS"
        assert r_re.json()["version"] == 4
        assert r_re.json()["allowed_actions"] == ["REASSIGN"]

        # Scenario B (R03): Assign replay after reassignment returns ORIGINAL v2 ASSIGNED without leaking v4 or ended_at
        r_assign_replay = client.post(
            f"/api/v1/staff/grievances/{gid}/assign",
            headers=s_hdr | {"Idempotency-Key": win_key},
            json={
                "officer_membership_id": str(win_off_mem),
                "expected_version": 1,
                "assignment_reason": "PG17_CANARY_ASSIGN_REASON",
            },
        )
        assert r_assign_replay.status_code == 200
        assert r_assign_replay.json()["idempotent_replay"] is True
        assert r_assign_replay.json()["status"] == winner.json()["status"] == "ASSIGNED"
        assert r_assign_replay.json()["version"] == winner.json()["version"] == 2
        assert r_assign_replay.json()["active_assignment"] is not None
        assert r_assign_replay.json()["active_assignment"]["assignment_id"] == winner.json()["active_assignment"]["assignment_id"]
        assert r_assign_replay.json()["active_assignment"]["officer_membership_id"] == winner.json()["active_assignment"]["officer_membership_id"]
        assert r_assign_replay.json()["active_assignment"]["is_active"] is True
        assert r_assign_replay.json()["active_assignment"]["ended_at"] is None
        assert r_assign_replay.json()["resolution"] is None
        assert r_assign_replay.json()["allowed_actions"] == []
        assert r_assign_replay.headers.get("Idempotency-Replayed") == "true"

        # R08: Reassign back from second -> first (Officer A -> B -> A). Returning under a DIFFERENT
        # active assignment must NOT allow first officer to replay original k_start!
        k_re_back = str(uuid.uuid4())
        r_re_back = client.post(
            f"/api/v1/staff/grievances/{gid}/reassign",
            headers=s_hdr | {"Idempotency-Key": k_re_back},
            json={
                "officer_membership_id": str(win_off_mem),
                "expected_version": 4,
                "reason": "PG17_CANARY_RETURN_HANDOFF वापस कार्यभार हस्तांतरण",
            },
        )
        assert r_re_back.status_code == 200 and r_re_back.json()["status"] == "IN_PROGRESS" and r_re_back.json()["version"] == 5

        r_st_reassigned_back = client.post(
            f"/api/v1/staff/grievances/{gid}/start",
            headers=first_hdr | {"Idempotency-Key": k_start},
            json={"expected_version": 2},
        )
        assert r_st_reassigned_back.status_code == 403

        # Returning assignee resolves directly without restarting!
        k_res = str(uuid.uuid4())
        r_res = client.post(
            f"/api/v1/staff/grievances/{gid}/resolve",
            headers=first_hdr | {"Idempotency-Key": k_res},
            json={
                "expected_version": 5,
                "public_resolution_summary": "PG17 integration verification repair completed cleanly.",
                "internal_resolution_notes": "PG17_CANARY_CONFIDENTIAL_NOTES",
            },
        )
        assert r_res.status_code == 200 and r_res.json()["status"] == "RESOLVED" and r_res.json()["version"] == 6

        # R04 & R16: Assign replay AFTER resolution still returns ORIGINAL v2 ASSIGNED active state without resolution leak
        r_assign_replay_final = client.post(
            f"/api/v1/staff/grievances/{gid}/assign",
            headers=s_hdr | {"Idempotency-Key": win_key},
            json={
                "officer_membership_id": str(win_off_mem),
                "expected_version": 1,
                "assignment_reason": "PG17_CANARY_ASSIGN_REASON",
            },
        )
        assert r_assign_replay_final.status_code == 200
        arf = r_assign_replay_final.json()
        assert arf["idempotent_replay"] is True
        assert arf["status"] == winner.json()["status"] == "ASSIGNED"
        assert arf["version"] == winner.json()["version"] == 2
        assert arf["active_assignment"]["assignment_id"] == winner.json()["active_assignment"]["assignment_id"]
        assert arf["active_assignment"]["is_active"] is True
        assert arf["active_assignment"]["ended_at"] is None
        assert arf["resolution"] is None
        assert arf["allowed_actions"] == []

        # R05 & R06: IN_PROGRESS Reassignment replay after subsequent reassignment & resolution preserves IN_PROGRESS & v4
        r_re_replay = client.post(
            f"/api/v1/staff/grievances/{gid}/reassign",
            headers=s_hdr | {"Idempotency-Key": k_reassign},
            json={
                "officer_membership_id": str(second_mem),
                "expected_version": 3,
                "reason": "PG17_CANARY_REASSIGN_REASON क्षेत्रीय कार्यभार संतुलन",
            },
        )
        assert r_re_replay.status_code == 200
        rrj = r_re_replay.json()
        assert rrj["idempotent_replay"] is True
        assert rrj["status"] == r_re.json()["status"] == "IN_PROGRESS"
        assert rrj["version"] == r_re.json()["version"] == 4
        assert rrj["active_assignment"]["assignment_id"] == r_re.json()["active_assignment"]["assignment_id"]
        assert rrj["active_assignment"]["is_active"] is True
        assert rrj["active_assignment"]["ended_at"] is None
        assert rrj["resolution"] is None
        assert rrj["allowed_actions"] == []

        # Scenario B: Former assignee retrying START_WORK after reassignment + resolution -> DENIED (403)
        r_st_replay = client.post(
            f"/api/v1/staff/grievances/{gid}/start",
            headers=first_hdr | {"Idempotency-Key": k_start},
            json={"expected_version": 2},
        )
        assert r_st_replay.status_code == 403
        assert "PG17_CANARY_CONFIDENTIAL_NOTES" not in json.dumps(r_st_replay.json())

        # Legitimate resolution author replay succeeds safely
        r_res_replay = client.post(
            f"/api/v1/staff/grievances/{gid}/resolve",
            headers=first_hdr | {"Idempotency-Key": k_res},
            json={
                "expected_version": 5,
                "public_resolution_summary": "PG17 integration verification repair completed cleanly.",
                "internal_resolution_notes": "PG17_CANARY_CONFIDENTIAL_NOTES",
            },
        )
        assert r_res_replay.status_code == 200 and r_res_replay.json()["idempotent_replay"] is True
        assert r_res_replay.json()["allowed_actions"] == []

        # Scenario A: Unassigned peer sees ZERO confidential notes/reasons; SLA unchanged; timeline has 4 events; no duplicate rows
        d_peer = client.get(f"/api/v1/staff/grievances/{gid}", headers=oc_hdr)
        w_peer = client.get(f"/api/v1/staff/grievances/{gid}/workflow", headers=oc_hdr)
        assert d_peer.status_code == 200 and w_peer.status_code == 200
        raw_peer = json.dumps([d_peer.json(), w_peer.json()])
        for secret in ("PG17_CANARY_CONFIDENTIAL_NOTES", "PG17_CANARY_REASSIGN_REASON", "PG17_CANARY_ASSIGN_REASON", "PG17_CANARY_RETURN_HANDOFF"):
            assert secret not in raw_peer

        # Former intermediate officer (second_hdr, not the resolution author!) also sees ZERO confidential notes/reasons
        d_prev = client.get(f"/api/v1/staff/grievances/{gid}", headers=second_hdr)
        w_prev = client.get(f"/api/v1/staff/grievances/{gid}/workflow", headers=second_hdr)
        assert d_prev.status_code == 200 and w_prev.status_code == 200
        raw_prev = json.dumps([d_prev.json(), w_prev.json()])
        for secret in ("PG17_CANARY_CONFIDENTIAL_NOTES", "PG17_CANARY_REASSIGN_REASON", "PG17_CANARY_ASSIGN_REASON", "PG17_CANARY_RETURN_HANDOFF"):
            assert secret not in raw_prev

        # Author sees own internal notes; Supervisor sees all; replay wrote ZERO duplicates (3 assignments, 5 audits, 5 requests, 1 resolution)
        d_author = client.get(f"/api/v1/staff/grievances/{gid}", headers=first_hdr)
        assert d_author.json()["resolution"]["internal_resolution_notes"] == "PG17_CANARY_CONFIDENTIAL_NOTES"
        w_sup = client.get(f"/api/v1/staff/grievances/{gid}/workflow", headers=s_hdr)
        assert "PG17_CANARY_REASSIGN_REASON" in json.dumps(w_sup.json())
        assert len(w_sup.json()["assignment_history"]) == 3
        assert len(w_sup.json()["audit_trail"]) == 5

        with isolated_workflow_db.engine.connect() as conn:
            cnts = conn.execute(
                text(
                    "SELECT "
                    "(SELECT count(*) FROM app.grievance_assignments WHERE grievance_id = :g), "
                    "(SELECT count(*) FROM app.grievance_resolutions WHERE grievance_id = :g), "
                    "(SELECT count(*) FROM app.grievance_workflow_audit WHERE grievance_id = :g), "
                    "(SELECT count(*) FROM app.grievance_workflow_requests WHERE grievance_id = :g), "
                    "(SELECT count(*) FROM app.grievance_events WHERE grievance_id = :g)"
                ),
                {"g": gid},
            ).one()
        assert tuple(cnts) == (3, 1, 5, 5, 4)

        cit_detail = client.get(f"/api/v1/grievances/{gid}", headers=c_hdr)
        cit_tl = client.get(f"/api/v1/grievances/{gid}/timeline", headers=c_hdr)
        assert cit_detail.status_code == 200
        assert cit_detail.json()["sla_due_at"] == orig_sla
        assert cit_detail.json()["resolution"]["public_resolution_summary"].startswith("PG17 integration verification")
        assert "PG17_CANARY_CONFIDENTIAL_NOTES" not in json.dumps(cit_detail.json())
        assert [ev["event_type"] for ev in cit_tl.json()["items"]] == ["SUBMITTED", "ASSIGNED", "IN_PROGRESS", "RESOLVED"]

        # Sensitive grievance fail closed on PG17
        sens = client.post(
            "/api/v1/grievances",
            headers=c_hdr | {"Idempotency-Key": str(uuid.uuid4())},
            json={
                "title": "PG17 sensitive protection case",
                "description": "Confidential report content never shown.",
                "category_id": sens_cat,
                "taluka_name": "Nanded",
                "original_language": "en",
            },
        )
        sgid = sens.json()["grievance_id"]
        sens_assign = client.post(
            f"/api/v1/staff/grievances/{sgid}/assign",
            headers=s_hdr | {"Idempotency-Key": str(uuid.uuid4())},
            json={"officer_membership_id": str(sens_off_mem), "expected_version": 1},
        )
        assert sens_assign.status_code == 200
        sens_start = client.post(
            f"/api/v1/staff/grievances/{sgid}/start",
            headers=oa_hdr | {"Idempotency-Key": str(uuid.uuid4())},
            json={"expected_version": 2},
        )
        assert sens_start.status_code == 403
        assert sens_start.json()["error"]["code"] == "SENSITIVE_WORKFLOW_RESTRICTED"
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(prev)
