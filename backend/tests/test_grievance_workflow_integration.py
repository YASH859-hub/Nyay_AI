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


def test_postgres_workflow_e2e_concurrency_and_privacy(isolated_workflow_db):
    # Reapply migration 007 to verify strict idempotency on live PostgreSQL 17
    apply_migration_007(isolated_workflow_db.engine)

    cit_id = uuid.uuid4()
    sup_id = uuid.uuid4()
    off_a_id = uuid.uuid4()
    off_b_id = uuid.uuid4()
    sup_mem = uuid.uuid4()
    off_a_mem = uuid.uuid4()
    off_b_mem = uuid.uuid4()

    with isolated_workflow_db.engine.begin() as tx:
        sens_cat, sens_dept = tx.execute(
            text(
                "SELECT category_id, responsible_department_id "
                "FROM app.grievance_category_master "
                "WHERE sensitive IS TRUE ORDER BY category_id LIMIT 1"
            )
        ).one()

        for uid in (cit_id, sup_id, off_a_id, off_b_id):
            tx.execute(text("INSERT INTO auth.users(id) VALUES (:id)"), {"id": uid})

        for uid, name, role, lang, taluka in (
            (cit_id, "PG Cit", "CITIZEN", "en", "Nanded"),
            (sup_id, "PG Sup", "STAFF", "en", None),
            (off_a_id, "PG Off A", "STAFF", "en", None),
            (off_b_id, "PG Off B", "STAFF", "mr", None),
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
                "(:obm, :ob, 'D001', 'OFFICER', true)"
            ),
            {
                "sm": sup_mem,
                "sup": sup_id,
                "oam": off_a_mem,
                "oa": off_a_id,
                "obm": off_b_mem,
                "ob": off_b_id,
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

        sub = client.post(
            "/api/v1/grievances",
            headers=c_hdr | {"Idempotency-Key": str(uuid.uuid4())},
            json={
                "title": "PostgreSQL integration grievance",
                "description": "Live PG17 workflow test case for assign reassign resolve.",
                "category_id": "C001",
                "taluka_name": "Nanded",
                "original_language": "en",
            },
        )
        assert sub.status_code == 201
        gid = sub.json()["grievance_id"]

        # Concurrent assign race: one succeeds (200), one sees version conflict (409)
        def _attempt_assign(officer_mem: uuid.UUID):
            return client.post(
                f"/api/v1/staff/grievances/{gid}/assign",
                headers=s_hdr | {"Idempotency-Key": str(uuid.uuid4())},
                json={"officer_membership_id": str(officer_mem), "expected_version": 1},
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_attempt_assign, off_a_mem)
            f2 = pool.submit(_attempt_assign, off_b_mem)
            r1, r2 = f1.result(), f2.result()

        statuses = sorted((r1.status_code, r2.status_code))
        assert statuses == [200, 409]
        winner = r1 if r1.status_code == 200 else r2
        next_officer = off_b_mem if winner.json()["active_assignment"]["officer_membership_id"] == str(off_a_mem) else off_a_mem
        next_hdr = ob_hdr if next_officer == off_b_mem else oa_hdr

        r_re = client.post(
            f"/api/v1/staff/grievances/{gid}/reassign",
            headers=s_hdr | {"Idempotency-Key": str(uuid.uuid4())},
            json={"officer_membership_id": str(next_officer), "expected_version": 2, "reason": "Handoff"},
        )
        assert r_re.status_code == 200 and r_re.json()["version"] == 3

        r_st = client.post(
            f"/api/v1/staff/grievances/{gid}/start",
            headers=next_hdr | {"Idempotency-Key": str(uuid.uuid4())},
            json={"expected_version": 3},
        )
        assert r_st.status_code == 200 and r_st.json()["version"] == 4

        r_res = client.post(
            f"/api/v1/staff/grievances/{gid}/resolve",
            headers=next_hdr | {"Idempotency-Key": str(uuid.uuid4())},
            json={
                "expected_version": 4,
                "public_resolution_summary": "PG17 integration verification repair completed cleanly.",
                "internal_resolution_notes": "PG17 confidential notes never shown to citizen.",
            },
        )
        assert r_res.status_code == 200 and r_res.json()["status"] == "RESOLVED"

        cit_detail = client.get(f"/api/v1/grievances/{gid}", headers=c_hdr)
        assert cit_detail.status_code == 200
        assert cit_detail.json()["resolution"]["public_resolution_summary"].startswith("PG17 integration verification")
        assert "PG17 confidential notes" not in json.dumps(cit_detail.json())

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
