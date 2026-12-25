from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
import json
import os
import sys
from typing import TextIO
import uuid

from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import backend.app.api.auth_dependencies as auth_dependencies
import backend.app.api.dependencies as api_dependencies
from backend.app.core.config import Settings
from backend.app.database.base import Base
from backend.app.database.connection import dispose_engine
from backend.app.database.session import get_session_factory
from backend.app.main import app
from backend.app.models import (
    Department,
    DepartmentMembership,
    Grievance,
    GrievanceAssignment,
    GrievanceCategory,
    GrievanceEvent,
    GrievanceFeedback,
    GrievanceFeedbackRequest,
    GrievanceReopening,
    GrievanceResolution,
    GrievanceWorkflowAudit,
    GrievanceWorkflowRequest,
    Profile,
    Taluka,
)
from backend.app.repositories.identity import IdentityRepository
from backend.app.schemas.grievance import (
    CitizenFeedbackAction,
    CitizenGrievanceDetail,
    GrievanceStatus,
    WorkflowAction,
)
from backend.app.schemas.grievance_feedback import (
    CitizenGrievanceFeedbackHistoryResponse,
    GrievanceConfirmResolutionRequest,
    GrievanceDisputeResolutionRequest,
    GrievanceReopenRequest,
)
from scripts.verify_grievance_workflow import _make_jwks_and_signer
from scripts.verify_identity import sanitized_exception_diagnostic

OFFLINE_MANDATORY_CHECKS = frozenset(
    {
        "application_import",
        "model_registration",
        "schema_validation",
        "api_routes_registered",
        "openapi_contract",
        "authentication_enforced_401",
        "citizen_confirm_dispute_reopen_lifecycle",
        "citizen_ownership_and_role_isolation",
        "cycle_history_and_sla_preservation",
        "feedback_idempotency_and_replay",
        "reopen_to_supervisor_assign_replay",
        "optimistic_concurrency_version_guard",
        "sensitive_grievance_dispute_and_redaction",
        "credential_and_feedback_redaction",
    }
)

DOCKER_MANDATORY_CHECKS = OFFLINE_MANDATORY_CHECKS | frozenset(
    {
        "docker_disposable_db_validated",
        "docker_migration_008_reapplication_and_verification",
        "docker_e2e_confirm_dispute_reopen_and_cycles",
        "docker_optimistic_concurrency_and_idempotency",
        "docker_db_trigger_and_constraint_guards",
        "docker_sensitive_dispute_and_redaction",
        "docker_schema_constraints_and_fks",
        "docker_indexes_and_triggers",
        "docker_rls_and_privileges",
        "docker_feedback_data_integrity",
        "docker_parent_preserved_and_cleaned_up",
    }
)

HOSTED_MANDATORY_CHECKS = frozenset(
    {
        "hosted_opt_in_verified",
        "hosted_db_connection",
        "hosted_read_only_transaction",
        "hosted_schema_constraints_and_fks",
        "hosted_indexes_and_triggers",
        "hosted_rls_and_privileges",
        "hosted_feedback_data_integrity",
        "hosted_reference_data_preserved",
    }
)


class VerificationResults:
    def __init__(self, expected: frozenset[str]) -> None:
        self.expected = expected
        self.statuses: dict[str, str] = {name: "SKIPPED" for name in expected}
        self.diagnostics: dict[str, str] = {}

    def record(self, name: str, passed: bool, *, diagnostic: str | None = None) -> None:
        self.statuses[name] = "PASS" if passed else "FAIL"
        if diagnostic:
            self.diagnostics[name] = diagnostic

    def summary(self) -> tuple[int, int, int, int]:
        total = len(self.expected)
        passed = sum(1 for n in self.expected if self.statuses.get(n) == "PASS")
        failed = sum(1 for n in self.expected if self.statuses.get(n) == "FAIL")
        skipped = sum(1 for n in self.expected if self.statuses.get(n) == "SKIPPED")
        return passed, failed, skipped, total

    @property
    def all_passed(self) -> bool:
        passed, failed, skipped, total = self.summary()
        return passed == total and failed == 0 and skipped == 0


def _seed_feedback_sqlite():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        execution_options={"schema_translate_map": {"app": None}},
    )

    @event.listens_for(engine, "connect")
    def _fk_on(dbapi_connection, _record):
        cur = dbapi_connection.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()
        dbapi_connection.create_function("btrim", 1, lambda v: v.strip() if v is not None else None)
        dbapi_connection.create_function("gen_random_uuid", 0, lambda: uuid.uuid4().hex)

    Base.metadata.create_all(
        bind=engine,
        tables=[
            Department.__table__,
            GrievanceCategory.__table__,
            Taluka.__table__,
            Profile.__table__,
            DepartmentMembership.__table__,
            Grievance.__table__,
            GrievanceEvent.__table__,
            GrievanceAssignment.__table__,
            GrievanceResolution.__table__,
            GrievanceWorkflowAudit.__table__,
            GrievanceWorkflowRequest.__table__,
            GrievanceFeedback.__table__,
            GrievanceReopening.__table__,
            GrievanceFeedbackRequest.__table__,
        ],
    )
    ids = {
        "citizen": uuid.UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1"),
        "citizen_other": uuid.UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa2"),
        "supervisor_d001": uuid.UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb1"),
        "officer_d001_a": uuid.UUID("cccccccc-cccc-4ccc-8ccc-ccccccccccc1"),
        "officer_d001_b": uuid.UUID("cccccccc-cccc-4ccc-8ccc-ccccccccccc2"),
        "admin": uuid.UUID("ffffffff-ffff-4fff-8fff-fffffffffff1"),
    }
    mem_ids = {
        "sup_d001": uuid.UUID("11111111-1111-4111-8111-111111111111"),
        "off_d001_a": uuid.UUID("22222222-2222-4222-8222-222222222221"),
        "off_d001_b": uuid.UUID("22222222-2222-4222-8222-222222222222"),
    }
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    with SessionLocal() as db:
        db.add_all(
            [
                Department(
                    department_id="D001",
                    department_name="Public Works",
                    service_scope="District",
                    jurisdiction_type="District-wide",
                    jurisdiction_mapping="All 1 talukas: Nanded",
                    is_real_contact=False,
                ),
                Department(
                    department_id="D002",
                    department_name="Protected Cell",
                    service_scope="District",
                    jurisdiction_type="District-wide",
                    jurisdiction_mapping="All 1 talukas: Nanded",
                    is_real_contact=False,
                ),
                GrievanceCategory(
                    category_id="C001",
                    category="Roads",
                    subcategory="Pothole",
                    responsible_department_id="D001",
                    responsible_department="Public Works",
                    default_assignee="Section Engineer",
                    sla_days=5,
                    sensitive=False,
                    identity_hiding=False,
                    default_priority="HIGH",
                    auto_resolution_allowed=True,
                    policy_note="Standard road repair SLA.",
                ),
                GrievanceCategory(
                    category_id="C002",
                    category="Harassment",
                    subcategory="Protected Report",
                    responsible_department_id="D001",
                    responsible_department="Public Works",
                    default_assignee="Designated Grievance Cell",
                    sla_days=1,
                    sensitive=True,
                    identity_hiding=True,
                    default_priority="CRITICAL",
                    auto_resolution_allowed=False,
                    policy_note="Sensitive intake protected.",
                ),
                Taluka(name="Nanded"),
                Profile(
                    id=ids["citizen"],
                    display_name="Citizen One",
                    platform_role="CITIZEN",
                    preferred_language="en",
                    taluka_name="Nanded",
                    is_active=True,
                ),
                Profile(
                    id=ids["citizen_other"],
                    display_name="Citizen Two",
                    platform_role="CITIZEN",
                    preferred_language="mr",
                    taluka_name="Nanded",
                    is_active=True,
                ),
                Profile(
                    id=ids["supervisor_d001"],
                    display_name="Supervisor D001",
                    platform_role="STAFF",
                    preferred_language="en",
                    taluka_name=None,
                    is_active=True,
                ),
                Profile(
                    id=ids["officer_d001_a"],
                    display_name="Officer Alpha",
                    platform_role="STAFF",
                    preferred_language="en",
                    taluka_name=None,
                    is_active=True,
                ),
                Profile(
                    id=ids["officer_d001_b"],
                    display_name="Officer Beta",
                    platform_role="STAFF",
                    preferred_language="hi",
                    taluka_name=None,
                    is_active=True,
                ),
                Profile(
                    id=ids["admin"],
                    display_name="Admin User",
                    platform_role="ADMIN",
                    preferred_language="en",
                    taluka_name=None,
                    is_active=True,
                ),
                DepartmentMembership(
                    id=mem_ids["sup_d001"],
                    user_id=ids["supervisor_d001"],
                    department_id="D001",
                    department_role="SUPERVISOR",
                    is_active=True,
                ),
                DepartmentMembership(
                    id=mem_ids["off_d001_a"],
                    user_id=ids["officer_d001_a"],
                    department_id="D001",
                    department_role="OFFICER",
                    is_active=True,
                ),
                DepartmentMembership(
                    id=mem_ids["off_d001_b"],
                    user_id=ids["officer_d001_b"],
                    department_id="D001",
                    department_role="OFFICER",
                    is_active=True,
                ),
            ]
        )
        db.commit()

    def _repo_dep():
        db = SessionLocal()
        try:
            yield IdentityRepository(db)
        finally:
            db.close()

    def _db_dep():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    @contextmanager
    def _open_writable():
        db: Session = SessionLocal()
        try:
            yield db
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    return engine, SessionLocal, ids, mem_ids, _repo_dep, _db_dep, _open_writable


def _run_offline_checks(results: VerificationResults) -> None:
    results.record("application_import", callable(getattr(app, "openapi", None)))

    registered_tables = set(Base.metadata.tables.keys())
    model_ok = {
        "app.grievance_feedback",
        "app.grievance_reopenings",
        "app.grievance_feedback_requests",
    }.issubset(registered_tables)
    results.record("model_registration", model_ok)

    schema_ok = True
    try:
        uid = uuid.uuid4()
        valid_c = GrievanceConfirmResolutionRequest(
            resolution_id=uid,
            expected_version=4,
            rating=5,
            comment="  Repaired properly.  ",
        )
        assert valid_c.comment == "Repaired properly."
        for bad_rating in (0, 6, True, 4.5):
            try:
                GrievanceConfirmResolutionRequest(resolution_id=uid, expected_version=4, rating=bad_rating)  # type: ignore[arg-type]
                schema_ok = False
            except ValidationError:
                pass
        for req_cls in (GrievanceDisputeResolutionRequest, GrievanceReopenRequest):
            try:
                req_cls(resolution_id=uid, expected_version=4, reason="short")
                schema_ok = False
            except ValidationError:
                pass
        assert CitizenGrievanceDetail.model_fields["available_actions"].default_factory is list
        assert CitizenGrievanceFeedbackHistoryResponse.model_fields["cycles"] is not None
    except Exception as exc:
        schema_ok = False
        results.record(
            "schema_validation",
            False,
            diagnostic=sanitized_exception_diagnostic("schema_validation", exc),
        )
    if schema_ok:
        results.record("schema_validation", True)

    expected_routes = {
        ("/api/v1/grievances/{grievance_id}/confirm-resolution", "POST"),
        ("/api/v1/grievances/{grievance_id}/dispute", "POST"),
        ("/api/v1/grievances/{grievance_id}/reopen", "POST"),
        ("/api/v1/grievances/{grievance_id}/feedback", "GET"),
    }

    spec = app.openapi()
    spec_paths = spec.get("paths", {})
    routes_ok = all(
        path in spec_paths and method.lower() in spec_paths[path]
        for path, method in expected_routes
    )
    results.record("api_routes_registered", routes_ok)

    with open("artifacts/openapi.json", encoding="utf-8") as fh:
        artifact_spec = json.load(fh)
    artifact_paths = artifact_spec.get("paths", {})
    openapi_ok = (
        spec == artifact_spec
        and all(
            path in spec_paths
            and method.lower() in spec_paths[path]
            and path in artifact_paths
            and method.lower() in artifact_paths[path]
            for path, method in expected_routes
        )
    )
    results.record("openapi_contract", openapi_ok)

    engine, SessionLocal, ids, mem_ids, repo_dep, db_dep, open_writable = _seed_feedback_sqlite()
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
        c1_h = {"Authorization": f"Bearer {sign(ids['citizen'])}"}
        c2_h = {"Authorization": f"Bearer {sign(ids['citizen_other'])}"}
        sup_h = {"Authorization": f"Bearer {sign(ids['supervisor_d001'])}"}
        off_a_h = {"Authorization": f"Bearer {sign(ids['officer_d001_a'])}"}
        off_b_h = {"Authorization": f"Bearer {sign(ids['officer_d001_b'])}"}
        adm_h = {"Authorization": f"Bearer {sign(ids['admin'])}"}

        sample_id = uuid.uuid4()
        results.record(
            "authentication_enforced_401",
            all(
                r.status_code == 401
                for r in (
                    client.post(f"/api/v1/grievances/{sample_id}/confirm-resolution"),
                    client.post(f"/api/v1/grievances/{sample_id}/dispute"),
                    client.post(f"/api/v1/grievances/{sample_id}/reopen"),
                    client.get(f"/api/v1/grievances/{sample_id}/feedback"),
                )
            ),
        )

        # Submit -> Assign -> Start -> Resolve (Cycle 1)
        sub = client.post(
            "/api/v1/grievances",
            headers=c1_h | {"Idempotency-Key": str(uuid.uuid4())},
            json={
                "title": "Road drain collapsed near Ward 4",
                "description": "Concrete slab cracked leaving an open drain hazard.",
                "category_id": "C001",
                "taluka_name": "Nanded",
                "original_language": "en",
            },
        )
        assert sub.status_code == 201
        gid = sub.json()["grievance_id"]
        orig_sla = sub.json()["sla_due_at"]

        k_assign_sub = str(uuid.uuid4())
        r_a1 = client.post(
            f"/api/v1/staff/grievances/{gid}/assign",
            headers=sup_h | {"Idempotency-Key": k_assign_sub},
            json={"officer_membership_id": str(mem_ids["off_d001_a"]), "expected_version": 1},
        )
        assert r_a1.status_code == 200
        assert client.post(
            f"/api/v1/staff/grievances/{gid}/start",
            headers=off_a_h | {"Idempotency-Key": str(uuid.uuid4())},
            json={"expected_version": 2},
        ).status_code == 200
        r_res1 = client.post(
            f"/api/v1/staff/grievances/{gid}/resolve",
            headers=off_a_h | {"Idempotency-Key": str(uuid.uuid4())},
            json={
                "expected_version": 3,
                "public_resolution_summary": "Replaced concrete slab and leveled pavement.",
                "internal_resolution_notes": "SECRET_CREW_NOTE_5C",
            },
        )
        assert r_res1.status_code == 200
        res1_id = r_res1.json()["resolution"]["resolution_id"]

        # Ownership & role isolation
        results.record(
            "citizen_ownership_and_role_isolation",
            all(
                r.status_code in (403, 404)
                for r in (
                    client.post(
                        f"/api/v1/grievances/{gid}/confirm-resolution",
                        headers=c2_h | {"Idempotency-Key": str(uuid.uuid4())},
                        json={"resolution_id": res1_id, "expected_version": 4},
                    ),
                    client.post(
                        f"/api/v1/grievances/{gid}/confirm-resolution",
                        headers=off_a_h | {"Idempotency-Key": str(uuid.uuid4())},
                        json={"resolution_id": res1_id, "expected_version": 4},
                    ),
                    client.post(
                        f"/api/v1/grievances/{gid}/dispute",
                        headers=sup_h | {"Idempotency-Key": str(uuid.uuid4())},
                        json={"resolution_id": res1_id, "expected_version": 4, "reason": "Unauthorized supervisor"},
                    ),
                    client.post(
                        f"/api/v1/grievances/{gid}/reopen",
                        headers=adm_h | {"Idempotency-Key": str(uuid.uuid4())},
                        json={"resolution_id": res1_id, "expected_version": 4, "reason": "Unauthorized admin"},
                    ),
                    client.get(f"/api/v1/grievances/{gid}/feedback", headers=c2_h),
                )
            ),
        )

        # Optimistic concurrency guard
        stale = client.post(
            f"/api/v1/grievances/{gid}/confirm-resolution",
            headers=c1_h | {"Idempotency-Key": str(uuid.uuid4())},
            json={"resolution_id": res1_id, "expected_version": 1},
        )
        results.record(
            "optimistic_concurrency_version_guard",
            stale.status_code == 409 and stale.json()["error"]["code"] == "GRIEVANCE_VERSION_CONFLICT",
        )

        # Confirm (v4 -> CLOSED v5) -> Reopen (v5 -> REOPENED v6) -> Assign (v6 -> ASSIGNED v7) -> Start (v8) -> Resolve Cycle 2 (v9) -> Dispute (v9 -> REOPENED v10)
        k_conf1 = str(uuid.uuid4())
        conf1 = client.post(
            f"/api/v1/grievances/{gid}/confirm-resolution",
            headers=c1_h | {"Idempotency-Key": k_conf1},
            json={"resolution_id": res1_id, "expected_version": 4, "rating": 5, "comment": "Initial repair looked solid."},
        )
        reopen1 = client.post(
            f"/api/v1/grievances/{gid}/reopen",
            headers=c1_h | {"Idempotency-Key": str(uuid.uuid4())},
            json={"resolution_id": res1_id, "expected_version": 5, "reason": "CANARY_REOPEN_REASON slab cracked again"},
        )
        detail_reopened = client.get(f"/api/v1/grievances/{gid}", headers=c1_h)

        k_assign_reopened = str(uuid.uuid4())
        r_a2 = client.post(
            f"/api/v1/staff/grievances/{gid}/assign",
            headers=sup_h | {"Idempotency-Key": k_assign_reopened},
            json={"officer_membership_id": str(mem_ids["off_d001_b"]), "expected_version": 6},
        )
        assert r_a2.status_code == 200 and r_a2.json()["previous_status"] == "REOPENED"
        assert client.post(
            f"/api/v1/staff/grievances/{gid}/start",
            headers=off_b_h | {"Idempotency-Key": str(uuid.uuid4())},
            json={"expected_version": 7},
        ).status_code == 200
        r_res2 = client.post(
            f"/api/v1/staff/grievances/{gid}/resolve",
            headers=off_b_h | {"Idempotency-Key": str(uuid.uuid4())},
            json={
                "expected_version": 8,
                "public_resolution_summary": "Installed reinforced steel rebar slab over drain.",
                "internal_resolution_notes": "SECRET_CYCLE2_NOTE",
            },
        )
        assert r_res2.status_code == 200 and r_res2.json()["resolution"]["resolution_cycle"] == 2
        res2_id = r_res2.json()["resolution"]["resolution_id"]

        k_disp2 = str(uuid.uuid4())
        disp2 = client.post(
            f"/api/v1/grievances/{gid}/dispute",
            headers=c1_h | {"Idempotency-Key": k_disp2},
            json={"resolution_id": res2_id, "expected_version": 9, "reason": "CANARY_DISPUTE_REASON edge still uneven"},
        )
        results.record(
            "citizen_confirm_dispute_reopen_lifecycle",
            conf1.status_code == 200
            and conf1.json()["status"] == "CLOSED"
            and reopen1.status_code == 200
            and reopen1.json()["status"] == "REOPENED"
            and detail_reopened.json()["has_pending_resolution_review"] is False
            and detail_reopened.json()["available_actions"] == []
            and disp2.status_code == 200
            and disp2.json()["status"] == "REOPENED"
            and disp2.json()["resolution_cycle"] == 2,
        )

        # Replay of CONFIRM_RESOLUTION and DISPUTE_RESOLUTION + conflict check
        conf_rep = client.post(
            f"/api/v1/grievances/{gid}/confirm-resolution",
            headers=c1_h | {"Idempotency-Key": k_conf1},
            json={"resolution_id": res1_id, "expected_version": 4, "rating": 5, "comment": "Initial repair looked solid."},
        )
        disp_rep = client.post(
            f"/api/v1/grievances/{gid}/dispute",
            headers=c1_h | {"Idempotency-Key": k_disp2},
            json={"resolution_id": res2_id, "expected_version": 9, "reason": "CANARY_DISPUTE_REASON edge still uneven"},
        )
        conf_conflict = client.post(
            f"/api/v1/grievances/{gid}/confirm-resolution",
            headers=c1_h | {"Idempotency-Key": k_conf1},
            json={"resolution_id": res1_id, "expected_version": 4, "rating": 1},
        )
        results.record(
            "feedback_idempotency_and_replay",
            conf_rep.status_code == 200
            and conf_rep.json()["idempotent_replay"] is True
            and conf_rep.json()["status"] == "CLOSED"
            and conf_rep.json()["version"] == 5
            and disp_rep.status_code == 200
            and disp_rep.json()["idempotent_replay"] is True
            and disp_rep.json()["status"] == "REOPENED"
            and disp_rep.json()["version"] == 10
            and conf_conflict.status_code == 409
            and conf_conflict.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT",
        )

        # Replay of SUBMITTED assign vs REOPENED assign
        sub_assign_rep = client.post(
            f"/api/v1/staff/grievances/{gid}/assign",
            headers=sup_h | {"Idempotency-Key": k_assign_sub},
            json={"officer_membership_id": str(mem_ids["off_d001_a"]), "expected_version": 1},
        )
        reopen_assign_rep = client.post(
            f"/api/v1/staff/grievances/{gid}/assign",
            headers=sup_h | {"Idempotency-Key": k_assign_reopened},
            json={"officer_membership_id": str(mem_ids["off_d001_b"]), "expected_version": 6},
        )
        results.record(
            "reopen_to_supervisor_assign_replay",
            sub_assign_rep.status_code == 200
            and sub_assign_rep.json()["previous_status"] == "SUBMITTED"
            and sub_assign_rep.json()["status"] == "ASSIGNED"
            and reopen_assign_rep.status_code == 200
            and reopen_assign_rep.json()["previous_status"] == "REOPENED"
            and reopen_assign_rep.json()["status"] == "ASSIGNED",
        )

        # Cycle history & SLA preservation + citizen redaction
        fb_hist = client.get(f"/api/v1/grievances/{gid}/feedback", headers=c1_h)
        cit_det = client.get(f"/api/v1/grievances/{gid}", headers=c1_h)
        fb_json = json.dumps(fb_hist.json())
        results.record(
            "cycle_history_and_sla_preservation",
            fb_hist.status_code == 200
            and fb_hist.json()["total_items"] == 2
            and fb_hist.json()["reopening_count"] == 2
            and cit_det.json()["sla_due_at"] == orig_sla
            and "SECRET_CREW_NOTE_5C" not in fb_json
            and "SECRET_CYCLE2_NOTE" not in fb_json,
        )

        # Sensitive post-resolution: dispute succeeds cleanly; staff detail/workflow & officer start fail closed
        with SessionLocal() as db:
            db.execute(text("UPDATE grievance_category_master SET sensitive = 1 WHERE category_id = 'C001'"))
            db.commit()
        sens_staff_det = client.get(f"/api/v1/staff/grievances/{gid}", headers=sup_h)
        sens_assign = client.post(
            f"/api/v1/staff/grievances/{gid}/assign",
            headers=sup_h | {"Idempotency-Key": str(uuid.uuid4())},
            json={"officer_membership_id": str(mem_ids["off_d001_b"]), "expected_version": 10},
        )
        sens_start = client.post(
            f"/api/v1/staff/grievances/{gid}/start",
            headers=off_b_h | {"Idempotency-Key": str(uuid.uuid4())},
            json={"expected_version": 11},
        )
        results.record(
            "sensitive_grievance_dispute_and_redaction",
            sens_staff_det.status_code == 200
            and sens_staff_det.json()["content_redacted"] is True
            and sens_staff_det.json()["latest_reopening"]["reason"] is None
            and sens_assign.status_code == 200
            and sens_start.status_code == 403
            and sens_start.json()["error"]["code"] == "SENSITIVE_WORKFLOW_RESTRICTED",
        )
        results.record(
            "credential_and_feedback_redaction",
            "CANARY_DISPUTE_REASON" not in json.dumps(sens_staff_det.json())
            and "CANARY_REOPEN_REASON" not in json.dumps(sens_staff_det.json()),
        )
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(prev)
        engine.dispose()


_EXPECTED_PHASE_5C_CHECKS = {
    ("grievance_feedback", "grievance_feedback_cycle_check"): r"^\(?resolution_cycle >= 1\)?$",
    ("grievance_feedback", "grievance_feedback_decision_check"): r"^\(?decision = ANY \(ARRAY\['CONFIRM'::text, 'DISPUTE'::text\]\)\)?$",
    ("grievance_feedback", "grievance_feedback_confirmation_comment_check"): r"^\(?\(?confirmation_comment IS NULL\)? OR \(?\(?\(?char_length\(btrim\(\(?confirmation_comment(?:\)::text|\))?\)\) >= 1\)? AND \(?char_length\(btrim\(\(?confirmation_comment(?:\)::text|\))?\)\) <= 1000\)?\)? AND \(?\(?confirmation_comment(?:\)::text|\))? = btrim\(\(?confirmation_comment(?:\)::text|\))?\)\)?\)?\)?$",
    ("grievance_feedback", "grievance_feedback_dispute_reason_check"): r"^\(?\(?dispute_reason IS NULL\)? OR \(?\(?\(?char_length\(btrim\(\(?dispute_reason(?:\)::text|\))?\)\) >= 10\)? AND \(?char_length\(btrim\(\(?dispute_reason(?:\)::text|\))?\)\) <= 2000\)?\)? AND \(?\(?dispute_reason(?:\)::text|\))? = btrim\(\(?dispute_reason(?:\)::text|\))?\)\)?\)?\)?$",
    ("grievance_feedback", "grievance_feedback_rating_check"): r"^\(?\(?satisfaction_rating IS NULL\)? OR \(?\(?satisfaction_rating >= 1\)? AND \(?satisfaction_rating <= 5\)?\)?\)?$",
    ("grievance_feedback", "grievance_feedback_previous_status_check"): r"^\(?(?:previous_status = 'RESOLVED'::text|previous_status = ANY \(ARRAY\['RESOLVED'::text\]\))\)?$",
    ("grievance_feedback", "grievance_feedback_resulting_status_check"): r"^\(?resulting_status = ANY \(ARRAY\['CLOSED'::text, 'REOPENED'::text\]\)\)?$",
    ("grievance_feedback", "grievance_feedback_resulting_version_check"): r"^\(?resulting_version >= 2\)?$",
    ("grievance_feedback", "grievance_feedback_decision_consistency_check"): r"^\(?\(?\(?decision = 'CONFIRM'::text\)? AND \(?resulting_status = 'CLOSED'::text\)? AND \(?dispute_reason IS NULL\)?\)? OR \(?\(?decision = 'DISPUTE'::text\)? AND \(?resulting_status = 'REOPENED'::text\)? AND \(?dispute_reason IS NOT NULL\)? AND \(?confirmation_comment IS NULL\)? AND \(?satisfaction_rating IS NULL\)?\)?\)?$",
    ("grievance_feedback", "grievance_feedback_created_at_finite_check"): r"^\(?(?:pg_catalog\.)?isfinite\(created_at\)\)?$",
    ("grievance_reopenings", "grievance_reopenings_cycle_check"): r"^\(?resolution_cycle >= 1\)?$",
    ("grievance_reopenings", "grievance_reopenings_source_check"): r"^\(?reopening_source = ANY \(ARRAY\['RESOLUTION_DISPUTE'::text, 'CLOSED_GRIEVANCE_REOPEN'::text\]\)\)?$",
    ("grievance_reopenings", "grievance_reopenings_reason_check"): r"^\(?\(?reopen_reason IS NULL\)? OR \(?\(?\(?char_length\(btrim\(\(?reopen_reason(?:\)::text|\))?\)\) >= 10\)? AND \(?char_length\(btrim\(\(?reopen_reason(?:\)::text|\))?\)\) <= 2000\)?\)? AND \(?\(?reopen_reason(?:\)::text|\))? = btrim\(\(?reopen_reason(?:\)::text|\))?\)\)?\)?\)?$",
    ("grievance_reopenings", "grievance_reopenings_previous_status_check"): r"^\(?previous_status = ANY \(ARRAY\['RESOLVED'::text, 'CLOSED'::text\]\)\)?$",
    ("grievance_reopenings", "grievance_reopenings_resulting_status_check"): r"^\(?(?:resulting_status = 'REOPENED'::text|resulting_status = ANY \(ARRAY\['REOPENED'::text\]\))\)?$",
    ("grievance_reopenings", "grievance_reopenings_resulting_version_check"): r"^\(?resulting_version >= 2\)?$",
    ("grievance_reopenings", "grievance_reopenings_source_consistency_check"): r"^\(?\(?\(?reopening_source = 'RESOLUTION_DISPUTE'::text\)? AND \(?previous_status = 'RESOLVED'::text\)? AND \(?reopen_reason IS NULL\)?\)? OR \(?\(?reopening_source = 'CLOSED_GRIEVANCE_REOPEN'::text\)? AND \(?previous_status = 'CLOSED'::text\)? AND \(?reopen_reason IS NOT NULL\)?\)?\)?$",
    ("grievance_reopenings", "grievance_reopenings_reopened_at_finite_check"): r"^\(?(?:pg_catalog\.)?isfinite\(reopened_at\)\)?$",
    ("grievance_feedback_requests", "grievance_feedback_requests_action_type_check"): r"^\(?action_type = ANY \(ARRAY\['CONFIRM_RESOLUTION'::text, 'DISPUTE_RESOLUTION'::text, 'REOPEN_CLOSED_GRIEVANCE'::text\]\)\)?$",
    ("grievance_feedback_requests", "grievance_feedback_requests_fingerprint_check"): r"^\(?request_fingerprint ~ '\^\[0-9a-f\]\{64\}\$'::text\)?$",
    ("grievance_feedback_requests", "grievance_feedback_requests_previous_status_check"): r"^\(?previous_status = ANY \(ARRAY\['RESOLVED'::text, 'CLOSED'::text\]\)\)?$",
    ("grievance_feedback_requests", "grievance_feedback_requests_resulting_status_check"): r"^\(?resulting_status = ANY \(ARRAY\['CLOSED'::text, 'REOPENED'::text\]\)\)?$",
    ("grievance_feedback_requests", "grievance_feedback_requests_version_check"): r"^\(?resulting_version >= 2\)?$",
    ("grievance_feedback_requests", "grievance_feedback_requests_transition_consistency_check"): r"^\(?\(?\(?action_type = 'CONFIRM_RESOLUTION'::text\)? AND \(?previous_status = 'RESOLVED'::text\)? AND \(?resulting_status = 'CLOSED'::text\)?\)? OR \(?\(?action_type = 'DISPUTE_RESOLUTION'::text\)? AND \(?previous_status = 'RESOLVED'::text\)? AND \(?resulting_status = 'REOPENED'::text\)?\)? OR \(?\(?action_type = 'REOPEN_CLOSED_GRIEVANCE'::text\)? AND \(?previous_status = 'CLOSED'::text\)? AND \(?resulting_status = 'REOPENED'::text\)?\)?\)?$",
    ("grievance_feedback_requests", "grievance_feedback_requests_created_at_finite_check"): r"^\(?(?:pg_catalog\.)?isfinite\(created_at\)\)?$",
}

_EXPECTED_PHASE_5C_FKS = {
    ("grievance_feedback", "grievance_feedback_grievance_id_fkey"): (["grievance_id"], "grievances", ["id"]),
    ("grievance_feedback", "grievance_feedback_resolution_id_fkey"): (["resolution_id"], "grievance_resolutions", ["id"]),
    ("grievance_feedback", "grievance_feedback_citizen_id_fkey"): (["citizen_id"], "profiles", ["id"]),
    ("grievance_reopenings", "grievance_reopenings_grievance_id_fkey"): (["grievance_id"], "grievances", ["id"]),
    ("grievance_reopenings", "grievance_reopenings_resolution_id_fkey"): (["resolution_id"], "grievance_resolutions", ["id"]),
    ("grievance_reopenings", "grievance_reopenings_citizen_id_fkey"): (["citizen_id"], "profiles", ["id"]),
    ("grievance_reopenings", "grievance_reopenings_feedback_id_fkey"): (["related_feedback_id"], "grievance_feedback", ["id"]),
    ("grievance_reopenings", "grievance_reopenings_feedback_scope_fkey"): (["related_feedback_id", "grievance_id", "resolution_id", "citizen_id"], "grievance_feedback", ["id", "grievance_id", "resolution_id", "citizen_id"]),
    ("grievance_feedback_requests", "grievance_feedback_requests_actor_user_id_fkey"): (["actor_user_id"], "profiles", ["id"]),
    ("grievance_feedback_requests", "grievance_feedback_requests_grievance_id_fkey"): (["grievance_id"], "grievances", ["id"]),
    ("grievance_feedback_requests", "grievance_feedback_requests_resolution_id_fkey"): (["resolution_id"], "grievance_resolutions", ["id"]),
}

_EXPECTED_PHASE_5C_INDEXES = {
    ("grievance_feedback", "grievance_feedback_pkey"): (True, ["id"], ["ASC"]),
    ("grievance_feedback", "grievance_feedback_resolution_id_key"): (True, ["resolution_id"], ["ASC"]),
    ("grievance_feedback", "grievance_feedback_grievance_cycle_key"): (True, ["grievance_id", "resolution_cycle"], ["ASC", "ASC"]),
    ("grievance_feedback", "grievance_feedback_identity_key"): (True, ["id", "grievance_id", "resolution_id", "citizen_id"], ["ASC", "ASC", "ASC", "ASC"]),
    ("grievance_feedback", "grievance_feedback_grievance_created_idx"): (False, ["grievance_id", "created_at", "id"], ["ASC", "ASC", "ASC"]),
    ("grievance_feedback", "grievance_feedback_citizen_created_idx"): (False, ["citizen_id", "created_at", "id"], ["ASC", "DESC", "DESC"]),
    ("grievance_reopenings", "grievance_reopenings_pkey"): (True, ["id"], ["ASC"]),
    ("grievance_reopenings", "grievance_reopenings_resolution_id_key"): (True, ["resolution_id"], ["ASC"]),
    ("grievance_reopenings", "grievance_reopenings_grievance_cycle_key"): (True, ["grievance_id", "resolution_cycle"], ["ASC", "ASC"]),
    ("grievance_reopenings", "grievance_reopenings_feedback_id_key"): (True, ["related_feedback_id"], ["ASC"]),
    ("grievance_reopenings", "grievance_reopenings_grievance_reopened_idx"): (False, ["grievance_id", "reopened_at", "id"], ["ASC", "ASC", "ASC"]),
    ("grievance_reopenings", "grievance_reopenings_citizen_reopened_idx"): (False, ["citizen_id", "reopened_at", "id"], ["ASC", "DESC", "DESC"]),
    ("grievance_feedback_requests", "grievance_feedback_requests_pkey"): (True, ["id"], ["ASC"]),
    ("grievance_feedback_requests", "grievance_feedback_requests_actor_grievance_action_key"): (True, ["actor_user_id", "grievance_id", "action_type", "idempotency_key"], ["ASC", "ASC", "ASC", "ASC"]),
    ("grievance_feedback_requests", "grievance_feedback_requests_grievance_created_idx"): (False, ["grievance_id", "created_at", "id"], ["ASC", "ASC", "ASC"]),
}

_EXPECTED_PHASE_5C_TRIGGERS = {
    ("grievance_feedback", "grievance_feedback_enforce_integrity"): ("enforce_grievance_feedback_integrity", 7),
    ("grievance_feedback", "grievance_feedback_append_only_row"): ("prevent_grievance_feedback_history_mutation", 27),
    ("grievance_feedback", "grievance_feedback_append_only_truncate"): ("prevent_grievance_feedback_history_mutation", 34),
    ("grievance_reopenings", "grievance_reopenings_enforce_integrity"): ("enforce_grievance_reopening_integrity", 7),
    ("grievance_reopenings", "grievance_reopenings_append_only_row"): ("prevent_grievance_feedback_history_mutation", 27),
    ("grievance_reopenings", "grievance_reopenings_append_only_truncate"): ("prevent_grievance_feedback_history_mutation", 34),
    ("grievance_feedback_requests", "grievance_feedback_requests_enforce_integrity"): ("enforce_grievance_feedback_request_integrity", 7),
    ("grievance_feedback_requests", "grievance_feedback_requests_append_only_row"): ("prevent_grievance_feedback_history_mutation", 27),
    ("grievance_feedback_requests", "grievance_feedback_requests_append_only_truncate"): ("prevent_grievance_feedback_history_mutation", 34),
}


def _run_sql_verification_assertions(conn) -> tuple[bool, bool, bool, bool, str | None]:
    import re

    tables_ok = bool(
        conn.execute(
            text(
                "SELECT "
                "pg_catalog.to_regclass('app.grievance_feedback') IS NOT NULL "
                "AND pg_catalog.to_regclass('app.grievance_reopenings') IS NOT NULL "
                "AND pg_catalog.to_regclass('app.grievance_feedback_requests') IS NOT NULL"
            )
        ).scalar_one()
    )
    if not tables_ok:
        return False, False, False, False, "One or more Phase 5C tables missing"

    # Columns (37)
    col_rows = conn.execute(
        text(
            """
            SELECT c.relname AS tbl, a.attname AS col,
                   pg_catalog.format_type(a.atttypid, a.atttypmod) AS typ,
                   a.attnotnull AS nn,
                   coalesce(a.attgenerated::text, '') AS gen_kind,
                   pg_catalog.pg_get_expr(ad.adbin, ad.adrelid) AS def_expr
            FROM pg_catalog.pg_attribute a
            JOIN pg_catalog.pg_class c ON c.oid = a.attrelid
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            LEFT JOIN pg_catalog.pg_attrdef ad ON ad.adrelid = a.attrelid AND ad.adnum = a.attnum
            WHERE n.nspname = 'app'
              AND c.relname IN ('grievance_feedback', 'grievance_reopenings', 'grievance_feedback_requests')
              AND a.attnum > 0 AND NOT a.attisdropped
            """
        )
    ).fetchall()
    col_map = {(r.tbl, r.col): r for r in col_rows}
    expected_cols = {
        ("grievance_feedback", "id"): ("uuid", True, "gen_random_uuid"),
        ("grievance_feedback", "grievance_id"): ("uuid", True, None),
        ("grievance_feedback", "resolution_id"): ("uuid", True, None),
        ("grievance_feedback", "resolution_cycle"): ("integer", True, None),
        ("grievance_feedback", "citizen_id"): ("uuid", True, None),
        ("grievance_feedback", "decision"): ("text", True, None),
        ("grievance_feedback", "confirmation_comment"): ("text", False, None),
        ("grievance_feedback", "dispute_reason"): ("text", False, None),
        ("grievance_feedback", "satisfaction_rating"): ("smallint", False, None),
        ("grievance_feedback", "previous_status"): ("text", True, None),
        ("grievance_feedback", "resulting_status"): ("text", True, None),
        ("grievance_feedback", "resulting_version"): ("integer", True, None),
        ("grievance_feedback", "created_at"): ("timestamp with time zone", True, "now"),
        ("grievance_reopenings", "id"): ("uuid", True, "gen_random_uuid"),
        ("grievance_reopenings", "grievance_id"): ("uuid", True, None),
        ("grievance_reopenings", "resolution_id"): ("uuid", True, None),
        ("grievance_reopenings", "resolution_cycle"): ("integer", True, None),
        ("grievance_reopenings", "citizen_id"): ("uuid", True, None),
        ("grievance_reopenings", "related_feedback_id"): ("uuid", True, None),
        ("grievance_reopenings", "reopening_source"): ("text", True, None),
        ("grievance_reopenings", "reopen_reason"): ("text", False, None),
        ("grievance_reopenings", "previous_status"): ("text", True, None),
        ("grievance_reopenings", "resulting_status"): ("text", True, "REOPENED"),
        ("grievance_reopenings", "resulting_version"): ("integer", True, None),
        ("grievance_reopenings", "reopened_at"): ("timestamp with time zone", True, "now"),
        ("grievance_feedback_requests", "id"): ("uuid", True, "gen_random_uuid"),
        ("grievance_feedback_requests", "actor_user_id"): ("uuid", True, None),
        ("grievance_feedback_requests", "grievance_id"): ("uuid", True, None),
        ("grievance_feedback_requests", "resolution_id"): ("uuid", True, None),
        ("grievance_feedback_requests", "action_type"): ("text", True, None),
        ("grievance_feedback_requests", "idempotency_key"): ("uuid", True, None),
        ("grievance_feedback_requests", "request_fingerprint"): ("text", True, None),
        ("grievance_feedback_requests", "previous_status"): ("text", True, None),
        ("grievance_feedback_requests", "resulting_status"): ("text", True, None),
        ("grievance_feedback_requests", "resulting_version"): ("integer", True, None),
        ("grievance_feedback_requests", "result_reference"): ("uuid", True, None),
        ("grievance_feedback_requests", "created_at"): ("timestamp with time zone", True, "now"),
    }
    bad_cols = []
    for k, (et, enn, edef) in expected_cols.items():
        r = col_map.get(k)
        if r is None or r.typ != et or bool(r.nn) != enn or r.gen_kind != "":
            bad_cols.append(f"{k[0]}.{k[1]}")
            continue
        d = (r.def_expr or "").replace("::text", "")
        if edef is None:
            if r.def_expr is not None:
                bad_cols.append(f"{k[0]}.{k[1]}")
        elif edef == "gen_random_uuid":
            if r.def_expr is None or d not in ("gen_random_uuid()", "pg_catalog.gen_random_uuid()"):
                bad_cols.append(f"{k[0]}.{k[1]}")
        elif edef == "now":
            if r.def_expr is None or d not in ("now()", "pg_catalog.now()"):
                bad_cols.append(f"{k[0]}.{k[1]}")
        elif edef == "REOPENED":
            if r.def_expr is None or d != "'REOPENED'":
                bad_cols.append(f"{k[0]}.{k[1]}")
        else:
            bad_cols.append(f"{k[0]}.{k[1]}")

    # Semantic CHECKs
    chk_rows = conn.execute(
        text(
            """
            SELECT c.relname AS tbl, con.conname, con.convalidated,
                   regexp_replace(pg_catalog.pg_get_expr(con.conbin, con.conrelid), '\\s+', ' ', 'g') AS expr
            FROM pg_catalog.pg_constraint con
            JOIN pg_catalog.pg_class c ON c.oid = con.conrelid
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'app'
              AND c.relname IN ('grievance_feedback', 'grievance_reopenings', 'grievance_feedback_requests')
              AND con.contype = 'c'
            """
        )
    ).fetchall()
    by_chk = {(r.tbl, r.conname): r for r in chk_rows}
    bad_checks = []
    for key, pat in _EXPECTED_PHASE_5C_CHECKS.items():
        r = by_chk.get(key)
        if (
            r is None
            or not r.convalidated
            or re.search(r"(^|\W)or\s+true\b", r.expr, re.I)
            or r.expr in ("true", "(true)")
            or not re.match(pat, r.expr)
        ):
            bad_checks.append(f"{key[0]}.{key[1]}")

    # Foreign keys (11)
    fk_rows = conn.execute(
        text(
            """
            SELECT lc.relname AS tbl, con.conname, con.convalidated,
                   con.confdeltype::text AS del_type,
                   con.confupdtype::text AS upd_type,
                   rn.nspname AS ref_nsp,
                   rc.relname AS ref_tbl,
                   ARRAY(SELECT a.attname::text FROM unnest(con.conkey) WITH ORDINALITY k(attnum, ord) JOIN pg_catalog.pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.attnum ORDER BY k.ord) AS lcols,
                   ARRAY(SELECT a.attname::text FROM unnest(con.confkey) WITH ORDINALITY k(attnum, ord) JOIN pg_catalog.pg_attribute a ON a.attrelid = con.confrelid AND a.attnum = k.attnum ORDER BY k.ord) AS rcols
            FROM pg_catalog.pg_constraint con
            JOIN pg_catalog.pg_class lc ON lc.oid = con.conrelid
            JOIN pg_catalog.pg_namespace n ON n.oid = lc.relnamespace
            JOIN pg_catalog.pg_class rc ON rc.oid = con.confrelid
            JOIN pg_catalog.pg_namespace rn ON rn.oid = rc.relnamespace
            WHERE n.nspname = 'app'
              AND lc.relname IN ('grievance_feedback', 'grievance_reopenings', 'grievance_feedback_requests')
              AND con.contype = 'f'
            """
        )
    ).fetchall()
    by_fk = {(r.tbl, r.conname): r for r in fk_rows}
    bad_fks = []
    for key, (elcols, eref, ercols) in _EXPECTED_PHASE_5C_FKS.items():
        r = by_fk.get(key)
        if (
            r is None
            or not r.convalidated
            or r.del_type != "r"
            or r.upd_type != "a"
            or r.ref_nsp != "app"
            or r.ref_tbl != eref
            or list(r.lcols) != elcols
            or list(r.rcols) != ercols
        ):
            bad_fks.append(f"{key[0]}.{key[1]}")
    for extra_key in sorted(set(by_fk.keys()) - set(_EXPECTED_PHASE_5C_FKS.keys())):
        bad_fks.append(f"unexpected:{extra_key[0]}.{extra_key[1]}")

    # Exact index contracts (15)
    idx_rows = conn.execute(
        text(
            """
            SELECT c.relname AS tbl, ic.relname AS iname, idx.indisvalid, idx.indisready,
                   idx.indisunique, pg_catalog.pg_get_expr(idx.indpred, idx.indrelid) AS pred,
                   ARRAY(SELECT a.attname::text FROM unnest(idx.indkey::int2[]) WITH ORDINALITY k(attnum, ord) JOIN pg_catalog.pg_attribute a ON a.attrelid = idx.indrelid AND a.attnum = k.attnum ORDER BY k.ord) AS cols,
                   ARRAY(SELECT CASE WHEN (opt & 1) <> 0 THEN 'DESC' ELSE 'ASC' END FROM unnest(idx.indoption::smallint[]) WITH ORDINALITY o(opt, ord) ORDER BY o.ord) AS dirs
            FROM pg_catalog.pg_index idx
            JOIN pg_catalog.pg_class c ON c.oid = idx.indrelid
            JOIN pg_catalog.pg_class ic ON ic.oid = idx.indexrelid
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'app'
              AND c.relname IN ('grievance_feedback', 'grievance_reopenings', 'grievance_feedback_requests')
            """
        )
    ).fetchall()
    by_idx = {(r.tbl, r.iname): r for r in idx_rows}
    bad_indexes = []
    for key, (euniq, ecols, edirs) in _EXPECTED_PHASE_5C_INDEXES.items():
        r = by_idx.get(key)
        if (
            r is None
            or not (r.indisvalid and r.indisready)
            or bool(r.indisunique) != euniq
            or r.pred is not None
            or list(r.cols) != ecols
            or list(r.dirs) != edirs
        ):
            bad_indexes.append(f"{key[0]}.{key[1]}")

    # Triggers (9)
    trig_rows = conn.execute(
        text(
            """
            SELECT c.relname AS tbl, t.tgname, t.tgenabled::text AS tgenabled,
                   t.tgtype::integer AS tgtype, pg_catalog.cardinality(t.tgattr) AS tgattr_count,
                   t.tgqual IS NOT NULL AS has_qual, coalesce(octet_length(t.tgargs), 0) AS args_len,
                   p.proname AS fn_name, pn.nspname AS fn_nsp
            FROM pg_catalog.pg_trigger t
            JOIN pg_catalog.pg_class c ON c.oid = t.tgrelid
            JOIN pg_catalog.pg_namespace cn ON cn.oid = c.relnamespace
            JOIN pg_catalog.pg_proc p ON p.oid = t.tgfoid
            JOIN pg_catalog.pg_namespace pn ON pn.oid = p.pronamespace
            WHERE cn.nspname = 'app'
              AND c.relname IN ('grievance_feedback', 'grievance_reopenings', 'grievance_feedback_requests')
              AND NOT t.tgisinternal
            """
        )
    ).fetchall()
    by_trig = {(r.tbl, r.tgname): r for r in trig_rows}
    bad_triggers = []
    for key, (exp_fn, exp_tgtype) in _EXPECTED_PHASE_5C_TRIGGERS.items():
        r = by_trig.get(key)
        if (
            r is None
            or r.tgenabled not in {"O", "A"}
            or int(r.tgtype) != exp_tgtype
            or int(r.tgattr_count) != 0
            or bool(r.has_qual)
            or int(r.args_len) > 0
            or r.fn_nsp != "app"
            or r.fn_name != exp_fn
        ):
            bad_triggers.append(f"{key[0]}.{key[1]}")

    # Functions (4 SECURITY INVOKER + search_path="")
    fn_rows = conn.execute(
        text(
            """
            SELECT p.proname, p.prosecdef, p.pronargs, p.proconfig,
                   rt.typname AS ret_type, l.lanname,
                   p.proacl IS NOT NULL AS has_acl,
                   EXISTS (
                       SELECT 1 FROM pg_catalog.aclexplode(coalesce(p.proacl, ARRAY[]::aclitem[])) ax
                       WHERE ax.grantee = 0 AND ax.privilege_type = 'EXECUTE'
                   ) AS public_exec,
                   EXISTS (
                       SELECT 1 FROM pg_catalog.pg_roles pr
                       WHERE pr.rolname IN ('anon', 'authenticated')
                         AND pg_catalog.has_function_privilege(pr.rolname, p.oid, 'EXECUTE')
                   ) AS client_exec
            FROM pg_catalog.pg_proc p
            JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
            JOIN pg_catalog.pg_type rt ON rt.oid = p.prorettype
            JOIN pg_catalog.pg_language l ON l.oid = p.prolang
            WHERE n.nspname = 'app'
              AND p.proname IN (
                  'enforce_grievance_feedback_integrity',
                  'enforce_grievance_reopening_integrity',
                  'enforce_grievance_feedback_request_integrity',
                  'prevent_grievance_feedback_history_mutation'
              )
            """
        )
    ).fetchall()
    by_fn = {r.proname: r for r in fn_rows}
    bad_fns = []
    for fn_name in (
        "enforce_grievance_feedback_integrity",
        "enforce_grievance_reopening_integrity",
        "enforce_grievance_feedback_request_integrity",
        "prevent_grievance_feedback_history_mutation",
    ):
        r = by_fn.get(fn_name)
        if r is None:
            bad_fns.append(fn_name)
            continue
        norm_cfg = [str(x).replace(" ", "") for x in (r.proconfig or [])]
        if (
            r.prosecdef
            or int(r.pronargs) != 0
            or r.ret_type != "trigger"
            or r.lanname != "plpgsql"
            or norm_cfg != ['search_path=""']
            or not r.has_acl
            or r.public_exec
            or r.client_exec
        ):
            bad_fns.append(fn_name)

    # RLS + zero privileges
    priv_row = conn.execute(
        text(
            """
            SELECT
                (2 - (SELECT COUNT(*) FROM pg_catalog.pg_roles WHERE rolname IN ('anon', 'authenticated'))) AS missing_roles,
                (3 - (SELECT COUNT(*) FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                      WHERE n.nspname = 'app' AND c.relname IN ('grievance_feedback', 'grievance_reopenings', 'grievance_feedback_requests')
                        AND c.relrowsecurity IS TRUE)) AS rls_disabled,
                (SELECT COUNT(*) FROM pg_catalog.pg_policies WHERE schemaname = 'app'
                    AND tablename IN ('grievance_feedback', 'grievance_reopenings', 'grievance_feedback_requests')) AS policies,
                (
                    SELECT COUNT(*) FROM pg_catalog.pg_roles pr
                    CROSS JOIN (VALUES ('app.grievance_feedback'), ('app.grievance_reopenings'), ('app.grievance_feedback_requests')) tt(table_name)
                    CROSS JOIN (VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('DELETE'), ('TRUNCATE'), ('REFERENCES'), ('TRIGGER')) priv(p)
                    WHERE pr.rolname IN ('anon', 'authenticated') AND pg_catalog.has_table_privilege(pr.rolname, tt.table_name, priv.p)
                ) + CASE
                    WHEN pg_catalog.current_setting('server_version_num')::integer >= 170000 THEN (
                        SELECT COUNT(*) FROM pg_catalog.pg_roles pr
                        CROSS JOIN (VALUES ('app.grievance_feedback'), ('app.grievance_reopenings'), ('app.grievance_feedback_requests')) tt(table_name)
                        WHERE pr.rolname IN ('anon', 'authenticated') AND pg_catalog.has_table_privilege(pr.rolname, tt.table_name, 'MAINTAIN')
                    ) ELSE 0
                END + coalesce((
                    SELECT COUNT(*) FROM information_schema.role_table_grants
                    WHERE table_schema = 'app' AND table_name IN ('grievance_feedback', 'grievance_reopenings', 'grievance_feedback_requests')
                      AND grantee = 'PUBLIC'
                ), 0) AS tbl_privs,
                (
                    SELECT COUNT(*) FROM pg_catalog.pg_roles pr
                    CROSS JOIN (VALUES ('app.grievance_feedback'), ('app.grievance_reopenings'), ('app.grievance_feedback_requests')) tt(table_name)
                    CROSS JOIN (VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('REFERENCES')) priv(p)
                    WHERE pr.rolname IN ('anon', 'authenticated') AND pg_catalog.has_any_column_privilege(pr.rolname, tt.table_name, priv.p)
                ) + coalesce((
                    SELECT COUNT(*) FROM information_schema.role_column_grants
                    WHERE table_schema = 'app' AND table_name IN ('grievance_feedback', 'grievance_reopenings', 'grievance_feedback_requests')
                      AND grantee = 'PUBLIC'
                ), 0) AS col_privs
            """
        )
    ).one()

    data_row = conn.execute(
        text(
            """
            SELECT
                (SELECT COUNT(*) FROM app.grievance_feedback fb LEFT JOIN app.grievance_resolutions r ON r.id = fb.resolution_id WHERE r.id IS NULL OR r.grievance_id <> fb.grievance_id OR r.resolution_cycle <> fb.resolution_cycle) AS orphan_fb,
                (SELECT COUNT(*) FROM app.grievance_reopenings ro LEFT JOIN app.grievance_feedback fb ON fb.id = ro.related_feedback_id WHERE fb.id IS NULL OR fb.grievance_id IS DISTINCT FROM ro.grievance_id OR fb.resolution_id IS DISTINCT FROM ro.resolution_id OR fb.citizen_id IS DISTINCT FROM ro.citizen_id OR fb.resolution_cycle IS DISTINCT FROM ro.resolution_cycle OR (ro.reopening_source = 'RESOLUTION_DISPUTE' AND (fb.decision IS DISTINCT FROM 'DISPUTE' OR fb.resulting_version IS DISTINCT FROM ro.resulting_version)) OR (ro.reopening_source = 'CLOSED_GRIEVANCE_REOPEN' AND (fb.decision IS DISTINCT FROM 'CONFIRM' OR fb.resulting_version IS NULL OR ro.resulting_version IS NULL OR fb.resulting_version >= ro.resulting_version))) AS bad_ro,
                (SELECT COUNT(*) FROM app.grievance_feedback fb JOIN app.grievances g ON g.id = fb.grievance_id WHERE g.citizen_id <> fb.citizen_id) AS cross_cit,
                (SELECT COUNT(*) FROM (SELECT resolution_id FROM app.grievance_feedback GROUP BY resolution_id HAVING COUNT(*) > 1) d1) AS dup_fb,
                (SELECT COUNT(*) FROM (SELECT resolution_id FROM app.grievance_reopenings GROUP BY resolution_id HAVING COUNT(*) > 1) d2) AS dup_ro,
                (SELECT COUNT(*) FROM app.grievance_feedback_requests rq LEFT JOIN app.grievance_feedback fb ON fb.id = rq.result_reference WHERE rq.action_type IN ('CONFIRM_RESOLUTION', 'DISPUTE_RESOLUTION') AND fb.id IS NULL) AS missing_fb_req,
                (SELECT COUNT(*) FROM app.grievance_feedback_requests rq LEFT JOIN app.grievance_reopenings ro ON ro.id = rq.result_reference WHERE rq.action_type = 'REOPEN_CLOSED_GRIEVANCE' AND ro.id IS NULL) AS missing_ro_req,
                (SELECT COUNT(*) FROM app.grievance_feedback_requests rq LEFT JOIN app.grievance_resolutions r ON r.id = rq.resolution_id LEFT JOIN app.grievance_feedback fb ON fb.id = rq.result_reference AND rq.action_type IN ('CONFIRM_RESOLUTION', 'DISPUTE_RESOLUTION') LEFT JOIN app.grievance_reopenings ro ON ro.id = rq.result_reference AND rq.action_type = 'REOPEN_CLOSED_GRIEVANCE' WHERE r.id IS NULL OR r.grievance_id IS DISTINCT FROM rq.grievance_id OR (rq.action_type IN ('CONFIRM_RESOLUTION', 'DISPUTE_RESOLUTION') AND fb.id IS NOT NULL AND (fb.grievance_id IS DISTINCT FROM rq.grievance_id OR fb.resolution_id IS DISTINCT FROM rq.resolution_id OR fb.citizen_id IS DISTINCT FROM rq.actor_user_id OR fb.resolution_cycle IS DISTINCT FROM r.resolution_cycle)) OR (rq.action_type = 'REOPEN_CLOSED_GRIEVANCE' AND ro.id IS NOT NULL AND (ro.grievance_id IS DISTINCT FROM rq.grievance_id OR ro.resolution_id IS DISTINCT FROM rq.resolution_id OR ro.citizen_id IS DISTINCT FROM rq.actor_user_id OR ro.resolution_cycle IS DISTINCT FROM r.resolution_cycle))) AS cross_scope_req,
                (SELECT COUNT(*) FROM app.grievance_feedback_requests rq LEFT JOIN app.grievance_feedback fb ON fb.id = rq.result_reference AND rq.action_type IN ('CONFIRM_RESOLUTION', 'DISPUTE_RESOLUTION') LEFT JOIN app.grievance_reopenings ro ON ro.id = rq.result_reference AND rq.action_type = 'REOPEN_CLOSED_GRIEVANCE' WHERE (rq.action_type = 'CONFIRM_RESOLUTION' AND fb.id IS NOT NULL AND (fb.decision IS DISTINCT FROM 'CONFIRM' OR rq.previous_status IS DISTINCT FROM 'RESOLVED' OR rq.resulting_status IS DISTINCT FROM 'CLOSED' OR fb.previous_status IS DISTINCT FROM rq.previous_status OR fb.resulting_status IS DISTINCT FROM rq.resulting_status OR fb.resulting_version IS DISTINCT FROM rq.resulting_version)) OR (rq.action_type = 'DISPUTE_RESOLUTION' AND fb.id IS NOT NULL AND (fb.decision IS DISTINCT FROM 'DISPUTE' OR rq.previous_status IS DISTINCT FROM 'RESOLVED' OR rq.resulting_status IS DISTINCT FROM 'REOPENED' OR fb.previous_status IS DISTINCT FROM rq.previous_status OR fb.resulting_status IS DISTINCT FROM rq.resulting_status OR fb.resulting_version IS DISTINCT FROM rq.resulting_version)) OR (rq.action_type = 'REOPEN_CLOSED_GRIEVANCE' AND ro.id IS NOT NULL AND (ro.reopening_source IS DISTINCT FROM 'CLOSED_GRIEVANCE_REOPEN' OR rq.previous_status IS DISTINCT FROM 'CLOSED' OR rq.resulting_status IS DISTINCT FROM 'REOPENED' OR ro.previous_status IS DISTINCT FROM rq.previous_status OR ro.resulting_status IS DISTINCT FROM rq.resulting_status OR ro.resulting_version IS DISTINCT FROM rq.resulting_version))) AS mismatch_req,
                (SELECT COUNT(*) FROM app.grievance_feedback_requests rq LEFT JOIN app.grievance_resolutions r ON r.id = rq.resolution_id LEFT JOIN app.grievance_reopenings ro ON ro.related_feedback_id = rq.result_reference WHERE rq.action_type = 'DISPUTE_RESOLUTION' AND (ro.id IS NULL OR ro.grievance_id IS DISTINCT FROM rq.grievance_id OR ro.resolution_id IS DISTINCT FROM rq.resolution_id OR ro.citizen_id IS DISTINCT FROM rq.actor_user_id OR r.id IS NULL OR ro.resolution_cycle IS DISTINCT FROM r.resolution_cycle OR ro.reopening_source IS DISTINCT FROM 'RESOLUTION_DISPUTE' OR ro.previous_status IS DISTINCT FROM 'RESOLVED' OR ro.resulting_status IS DISTINCT FROM 'REOPENED' OR ro.resulting_version IS DISTINCT FROM rq.resulting_version)) AS disp_missing_ro,
                (SELECT COUNT(*) FROM app.grievance_feedback_requests rq JOIN app.grievance_reopenings ro ON ro.id = rq.result_reference LEFT JOIN app.grievance_resolutions r ON r.id = rq.resolution_id LEFT JOIN app.grievance_feedback fb ON fb.id = ro.related_feedback_id WHERE rq.action_type = 'REOPEN_CLOSED_GRIEVANCE' AND (fb.id IS NULL OR fb.grievance_id IS DISTINCT FROM rq.grievance_id OR fb.resolution_id IS DISTINCT FROM rq.resolution_id OR fb.citizen_id IS DISTINCT FROM rq.actor_user_id OR r.id IS NULL OR fb.resolution_cycle IS DISTINCT FROM r.resolution_cycle OR fb.decision IS DISTINCT FROM 'CONFIRM' OR fb.previous_status IS DISTINCT FROM 'RESOLVED' OR fb.resulting_status IS DISTINCT FROM 'CLOSED' OR fb.resulting_version IS NULL OR ro.resulting_version IS NULL OR fb.resulting_version >= ro.resulting_version)) AS reopen_bad_fb,
                (SELECT COUNT(*) FROM app.grievances g WHERE g.status IN ('RESOLVED', 'CLOSED') AND EXISTS (SELECT 1 FROM app.grievance_assignments a WHERE a.grievance_id = g.id AND a.is_active IS TRUE)) AS term_active,
                (SELECT COUNT(*) FROM app.grievances g WHERE g.status = 'REOPENED' AND EXISTS (SELECT 1 FROM app.grievance_assignments a WHERE a.grievance_id = g.id AND a.is_active IS TRUE)) AS reopen_active,
                (SELECT COUNT(*) FROM app.grievances g WHERE g.sla_due_at <> g.submitted_at + (g.sla_days * interval '24 hours')) AS sla_bad
            """
        )
    ).one()

    schema_ok = not bad_cols and not bad_checks and not bad_fks
    idx_ok = not bad_indexes and not bad_triggers and not bad_fns
    priv_ok = (
        priv_row.missing_roles == 0
        and priv_row.rls_disabled == 0
        and priv_row.policies == 0
        and priv_row.tbl_privs == 0
        and priv_row.col_privs == 0
    )
    bad_data_fields = [
        name
        for name, val in (
            ("orphan_feedback", data_row.orphan_fb),
            ("invalid_reopenings", data_row.bad_ro),
            ("cross_citizen_feedback", data_row.cross_cit),
            ("duplicate_feedback", data_row.dup_fb),
            ("duplicate_reopenings", data_row.dup_ro),
            ("missing_feedback_request_outcomes", data_row.missing_fb_req),
            ("missing_reopening_request_outcomes", data_row.missing_ro_req),
            ("cross_scope_request_outcomes", data_row.cross_scope_req),
            ("mismatched_request_outcomes", data_row.mismatch_req),
            ("dispute_requests_missing_reopening", data_row.disp_missing_ro),
            ("reopen_requests_invalid_feedback", data_row.reopen_bad_fb),
            ("terminal_with_active_assignment", data_row.term_active),
            ("reopened_with_active_assignment", data_row.reopen_active),
            ("sla_violations", data_row.sla_bad),
        )
        if val != 0
    ]
    data_ok = not bad_data_fields
    diag_parts = []
    if bad_cols:
        diag_parts.append(f"bad_cols={bad_cols}")
    if bad_checks:
        diag_parts.append(f"bad_checks={bad_checks}")
    if bad_fks:
        diag_parts.append(f"bad_fks={bad_fks}")
    if bad_indexes:
        diag_parts.append(f"bad_indexes={bad_indexes}")
    if bad_triggers:
        diag_parts.append(f"bad_triggers={bad_triggers}")
    if bad_fns:
        diag_parts.append(f"bad_fns={bad_fns}")
    if not priv_ok:
        priv_bad = [
            name
            for name, val in (
                ("missing_roles", priv_row.missing_roles),
                ("rls_disabled", priv_row.rls_disabled),
                ("unexpected_policies", priv_row.policies),
                ("exposed_table_privileges", priv_row.tbl_privs),
                ("exposed_column_privileges", priv_row.col_privs),
            )
            if val != 0
        ]
        diag_parts.append(f"priv={priv_bad}")
    if bad_data_fields:
        diag_parts.append(f"data={bad_data_fields}")
    return schema_ok, idx_ok, priv_ok, data_ok, ("; ".join(diag_parts) if diag_parts else None)


def _probe_feedback_immutability_trigger(
    engine,
    feedback_id: uuid.UUID,
) -> tuple[bool, str | None]:
    """Verify the app.grievance_feedback immutability trigger rejects a valid no-op UPDATE with P0001."""
    from sqlalchemy.exc import DBAPIError, SQLAlchemyError

    try:
        with engine.connect() as conn:
            trans = conn.begin()
            try:
                target = conn.execute(
                    text("SELECT id FROM app.grievance_feedback WHERE id = :id"),
                    {"id": feedback_id},
                ).scalar_one_or_none()
                if target is None:
                    return False, "target_feedback_row_missing"
                try:
                    conn.execute(
                        text(
                            "UPDATE app.grievance_feedback SET decision = decision WHERE id = :id"
                        ),
                        {"id": feedback_id},
                    )
                    return False, "immutability_trigger_did_not_block_update"
                except DBAPIError as exc:
                    orig = getattr(exc, "orig", exc)
                    sqlstate = getattr(orig, "sqlstate", None)
                    diag = getattr(orig, "diag", None)
                    primary = getattr(diag, "message_primary", None) if diag is not None else None
                    msg = str(primary or orig)
                    if sqlstate != "P0001":
                        return False, f"unexpected_trigger_sqlstate:{sqlstate}"
                    if (
                        "app.grievance_feedback" not in msg
                        or "immutable" not in msg.lower()
                        or "update" not in msg.lower()
                    ):
                        return False, "unexpected_trigger_message"
                    return True, None
            finally:
                trans.rollback()
    except SQLAlchemyError as exc:
        return False, f"trigger_probe_db_error:{sanitized_exception_diagnostic('docker_db_trigger_and_constraint_guards', exc)}"
    except Exception as exc:
        return False, f"trigger_probe_error:{sanitized_exception_diagnostic('docker_db_trigger_and_constraint_guards', exc)}"


def _run_docker_checks(results: VerificationResults) -> None:
    from backend.tests.grievance_feedback_db_support import (
        apply_migration_008,
        capture_feedback_db_fingerprint,
        cleanup_isolated_grievance_database,
        provision_isolated_feedback_database,
        validate_disposable_grievance_bootstrap,
    )

    bootstrap = validate_disposable_grievance_bootstrap()
    results.record("docker_disposable_db_validated", True)
    before_parent = capture_feedback_db_fingerprint(bootstrap.engine)
    isolated = None
    cleaned = False

    try:
        isolated = provision_isolated_feedback_database(bootstrap, apply_migration_008_flag=True)
        apply_migration_008(isolated.engine)
        results.record("docker_migration_008_reapplication_and_verification", True)

        cit_id = uuid.UUID("93000000-0000-4000-8000-000000000001")
        sup_id = uuid.UUID("93000000-0000-4000-8000-000000000002")
        off_a_id = uuid.UUID("93000000-0000-4000-8000-000000000003")
        off_b_id = uuid.UUID("93000000-0000-4000-8000-000000000004")
        sup_mem = uuid.UUID("94000000-0000-4000-8000-000000000002")
        off_a_mem = uuid.UUID("94000000-0000-4000-8000-000000000003")
        off_b_mem = uuid.UUID("94000000-0000-4000-8000-000000000004")

        with isolated.engine.begin() as tx:
            for uid in (cit_id, sup_id, off_a_id, off_b_id):
                tx.execute(text("INSERT INTO auth.users(id) VALUES (:id)"), {"id": uid})
            for uid, name, role, lang, taluka in (
                (cit_id, "Docker 5C Cit", "CITIZEN", "en", "Nanded"),
                (sup_id, "Docker 5C Sup", "STAFF", "en", None),
                (off_a_id, "Docker 5C Off A", "STAFF", "en", None),
                (off_b_id, "Docker 5C Off B", "STAFF", "hi", None),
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
                    "VALUES (:sm, :s, 'D001', 'SUPERVISOR', true), (:am, :a, 'D001', 'OFFICER', true), (:bm, :b, 'D001', 'OFFICER', true)"
                ),
                {"sm": sup_mem, "s": sup_id, "am": off_a_mem, "a": off_a_id, "bm": off_b_mem, "b": off_b_id},
            )

        SessionPG = sessionmaker(bind=isolated.engine, autoflush=False, autocommit=False)
        verifier, sign = _make_jwks_and_signer()

        def _pg_repo():
            db = SessionPG()
            try:
                yield IdentityRepository(db)
            finally:
                db.close()

        def _pg_db():
            db = SessionPG()
            try:
                yield db
            finally:
                db.close()

        @contextmanager
        def _pg_w():
            db = SessionPG()
            try:
                yield db
            except Exception:
                db.rollback()
                raise
            finally:
                db.close()

        prev = dict(app.dependency_overrides)
        app.dependency_overrides[auth_dependencies.get_jwt_verifier] = lambda: verifier
        app.dependency_overrides[auth_dependencies.get_identity_repository] = _pg_repo
        app.dependency_overrides[api_dependencies.get_reference_db] = _pg_db
        app.dependency_overrides[api_dependencies.get_writable_session_opener] = lambda: _pg_w
        try:
            client = TestClient(app)
            c_h = {"Authorization": f"Bearer {sign(cit_id)}"}
            s_h = {"Authorization": f"Bearer {sign(sup_id)}"}
            oa_h = {"Authorization": f"Bearer {sign(off_a_id)}"}
            ob_h = {"Authorization": f"Bearer {sign(off_b_id)}"}

            sub = client.post(
                "/api/v1/grievances",
                headers=c_h | {"Idempotency-Key": str(uuid.uuid4())},
                json={
                    "title": "Docker 5C street water pipe",
                    "description": "Valve leakage on main pipeline near ward 2.",
                    "category_id": "C001",
                    "taluka_name": "Nanded",
                    "original_language": "en",
                },
            )
            gid = sub.json()["grievance_id"]
            client.post(f"/api/v1/staff/grievances/{gid}/assign", headers=s_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"officer_membership_id": str(off_a_mem), "expected_version": 1})
            client.post(f"/api/v1/staff/grievances/{gid}/start", headers=oa_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"expected_version": 2})
            r1 = client.post(f"/api/v1/staff/grievances/{gid}/resolve", headers=oa_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"expected_version": 3, "public_resolution_summary": "Replaced valve gasket and checked pressure."})
            rid1 = r1.json()["resolution"]["resolution_id"]

            k_disp = str(uuid.uuid4())
            disp = client.post(f"/api/v1/grievances/{gid}/dispute", headers=c_h | {"Idempotency-Key": k_disp}, json={"resolution_id": rid1, "expected_version": 4, "reason": "Leak restarted within hours of repair."})
            a2 = client.post(f"/api/v1/staff/grievances/{gid}/assign", headers=s_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"officer_membership_id": str(off_b_mem), "expected_version": 5})
            client.post(f"/api/v1/staff/grievances/{gid}/start", headers=ob_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"expected_version": 6})
            r2 = client.post(f"/api/v1/staff/grievances/{gid}/resolve", headers=ob_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"expected_version": 7, "public_resolution_summary": "Replaced full brass valve assembly cleanly."})
            rid2 = r2.json()["resolution"]["resolution_id"]
            conf = client.post(f"/api/v1/grievances/{gid}/confirm-resolution", headers=c_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"resolution_id": rid2, "expected_version": 8, "rating": 5})
            reopen_c = client.post(f"/api/v1/grievances/{gid}/reopen", headers=c_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"resolution_id": rid2, "expected_version": 9, "reason": "Secondary joint started dripping again."})

            results.record(
                "docker_e2e_confirm_dispute_reopen_and_cycles",
                disp.status_code == 200
                and a2.status_code == 200
                and a2.json()["previous_status"] == "REOPENED"
                and r2.json()["resolution"]["resolution_cycle"] == 2
                and conf.status_code == 200
                and conf.json()["status"] == "CLOSED"
                and reopen_c.status_code == 200
                and reopen_c.json()["status"] == "REOPENED"
                and reopen_c.json()["version"] == 10,
            )

            disp_rep = client.post(f"/api/v1/grievances/{gid}/dispute", headers=c_h | {"Idempotency-Key": k_disp}, json={"resolution_id": rid1, "expected_version": 4, "reason": "Leak restarted within hours of repair."})
            stale = client.post(f"/api/v1/grievances/{gid}/reopen", headers=c_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"resolution_id": rid2, "expected_version": 2, "reason": "Stale version check test reason"})
            results.record(
                "docker_optimistic_concurrency_and_idempotency",
                disp_rep.status_code == 200
                and disp_rep.json()["idempotent_replay"] is True
                and disp_rep.json()["version"] == 5
                and stale.status_code == 409,
            )

            # Sensitive redaction check after category update
            with isolated.engine.begin() as tx:
                tx.execute(text("UPDATE app.grievance_category_master SET sensitive = true WHERE category_id = 'C001'"))
            sens_sup = client.get(f"/api/v1/staff/grievances/{gid}", headers=s_h)
            sens_a = client.post(f"/api/v1/staff/grievances/{gid}/assign", headers=s_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"officer_membership_id": str(off_a_mem), "expected_version": 10})
            sens_st = client.post(f"/api/v1/staff/grievances/{gid}/start", headers=oa_h | {"Idempotency-Key": str(uuid.uuid4())}, json={"expected_version": 11})
            results.record(
                "docker_sensitive_dispute_and_redaction",
                sens_sup.status_code == 200
                and sens_sup.json()["content_redacted"] is True
                and sens_sup.json()["latest_reopening"]["reason"] is None
                and sens_a.status_code == 200
                and sens_st.status_code == 403,
            )
        finally:
            app.dependency_overrides.clear()
            app.dependency_overrides.update(prev)

        # DB trigger guard smoke test inside isolated DB (FIX-05: real P0001 immutable trigger probe)
        trig_ok, trig_diag = _probe_feedback_immutability_trigger(
            isolated.engine,
            uuid.UUID(disp.json()["feedback_id"]),
        )
        results.record("docker_db_trigger_and_constraint_guards", trig_ok, diagnostic=trig_diag)

        with isolated.engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            s_ok, i_ok, p_ok, d_ok, diag = _run_sql_verification_assertions(conn)
            conn.rollback()
        results.record("docker_schema_constraints_and_fks", s_ok, diagnostic=diag if not s_ok else None)
        results.record("docker_indexes_and_triggers", i_ok, diagnostic=diag if not i_ok else None)
        results.record("docker_rls_and_privileges", p_ok, diagnostic=diag if not p_ok else None)
        results.record("docker_feedback_data_integrity", d_ok, diagnostic=diag if not d_ok else None)
    finally:
        if isolated is not None:
            cleanup_isolated_grievance_database(bootstrap, isolated)
        after_parent = capture_feedback_db_fingerprint(bootstrap.engine)
        bootstrap.engine.dispose()
        cleaned = before_parent == after_parent and (
            isolated is None or len(list(before_parent.get("counts", {}).keys())) > 0
        )
        results.record("docker_parent_preserved_and_cleaned_up", cleaned)


def _run_hosted_checks(results: VerificationResults) -> None:
    if os.getenv("RUN_HOSTED_FEEDBACK_VERIFICATION", "").lower() != "true":
        results.record(
            "hosted_opt_in_verified",
            False,
            diagnostic="RUN_HOSTED_FEEDBACK_VERIFICATION=true is required for --hosted mode.",
        )
        return
    results.record("hosted_opt_in_verified", True)
    dispose_engine()
    try:
        Settings()
        engine = get_session_factory().kw["bind"]
        with engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            ro = conn.execute(text("SHOW transaction_read_only")).scalar_one()
            results.record("hosted_db_connection", True)
            results.record("hosted_read_only_transaction", str(ro).lower() == "on")
            s_ok, i_ok, p_ok, d_ok, diag = _run_sql_verification_assertions(conn)
            ref_ok = bool(
                conn.execute(
                    text(
                        "SELECT (SELECT COUNT(*) FROM app.department_directory) = 20 "
                        "AND (SELECT COUNT(*) FROM app.grievance_category_master) = 30 "
                        "AND (SELECT COUNT(*) FROM app.mock_grievance_history) = 800 "
                        "AND (SELECT COUNT(*) FROM app.talukas) = 16"
                    )
                ).scalar_one()
            )
            conn.rollback()
        results.record("hosted_schema_constraints_and_fks", s_ok, diagnostic=diag if not s_ok else None)
        results.record("hosted_indexes_and_triggers", i_ok, diagnostic=diag if not i_ok else None)
        results.record("hosted_rls_and_privileges", p_ok, diagnostic=diag if not p_ok else None)
        results.record("hosted_feedback_data_integrity", d_ok, diagnostic=diag if not d_ok else None)
        results.record("hosted_reference_data_preserved", ref_ok)
    except Exception as exc:
        results.record(
            "hosted_db_connection",
            False,
            diagnostic=sanitized_exception_diagnostic("hosted_db_connection", exc),
        )
    finally:
        dispose_engine()


def verify_grievance_feedback(*, mode: str = "offline", output: TextIO | None = None) -> int:
    stream = output or sys.stdout
    expected = (
        DOCKER_MANDATORY_CHECKS
        if mode == "docker"
        else HOSTED_MANDATORY_CHECKS
        if mode == "hosted"
        else OFFLINE_MANDATORY_CHECKS
    )
    results = VerificationResults(expected)
    if mode == "offline":
        _run_offline_checks(results)
    elif mode == "docker":
        _run_offline_checks(results)
        _run_docker_checks(results)
    elif mode == "hosted":
        _run_hosted_checks(results)
    else:
        raise ValueError(f"Unsupported verification mode: {mode}")

    for name in sorted(expected):
        status_str = results.statuses.get(name, "SKIPPED")
        diag = results.diagnostics.get(name)
        line = f"{name:<48} {status_str}"
        if diag:
            line += f"  ({diag})"
        print(line, file=stream)
    passed, failed, skipped, total = results.summary()
    print(f"Mandatory checks passed: {passed}/{total}", file=stream)
    print(f"Mandatory checks failed: {failed}", file=stream)
    print(f"Mandatory checks skipped: {skipped}", file=stream)
    print(f"FINAL RESULT: {'PASS' if results.all_passed else 'FAIL'}", file=stream)
    return 0 if results.all_passed else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify Phase 5C grievance feedback infrastructure.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--offline", action="store_true", help="Run offline verification only (default).")
    group.add_argument("--docker", action="store_true", help="Run offline + disposable PostgreSQL checks.")
    group.add_argument("--hosted", action="store_true", help="Run read-only hosted verification.")
    args = parser.parse_args(argv)
    mode = "docker" if args.docker else "hosted" if args.hosted else "offline"
    return verify_grievance_feedback(mode=mode)


if __name__ == "__main__":
    raise SystemExit(main())
