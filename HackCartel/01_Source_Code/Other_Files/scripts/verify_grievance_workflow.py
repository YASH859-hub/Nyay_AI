from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
import json
import os
import sys
from typing import TextIO
import uuid

from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
import httpx
import jwt
from jwt.algorithms import ECAlgorithm
from pydantic import ValidationError
from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import backend.app.api.auth_dependencies as auth_dependencies
import backend.app.api.dependencies as api_dependencies
from backend.app.core.config import Settings
from backend.app.core.security import SupabaseJwksClient, SupabaseJwtVerifier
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
    GrievanceResolution,
    GrievanceWorkflowAudit,
    GrievanceWorkflowRequest,
    Profile,
    Taluka,
)
from backend.app.repositories.identity import IdentityRepository
from backend.app.schemas.grievance import (
    CitizenGrievanceDetail,
    GrievanceStatus,
    StaffGrievanceDetail,
    WorkflowAction,
)
from backend.app.schemas.grievance_workflow import (
    GrievanceAssignRequest,
    GrievanceReassignRequest,
    GrievanceResolveRequest,
    GrievanceStartWorkRequest,
)
from scripts.verify_identity import sanitized_exception_diagnostic

OFFLINE_MANDATORY_CHECKS = frozenset(
    {
        "application_import",
        "model_registration",
        "schema_validation",
        "api_routes_registered",
        "openapi_contract",
        "authentication_enforced_401",
        "supervisor_officer_roster_and_workload",
        "assignment_and_reassignment_workflow",
        "officer_start_and_resolve_workflow",
        "optimistic_concurrency_version_guard",
        "workflow_idempotency_and_conflict",
        "sensitive_grievance_workflow_restriction",
        "citizen_and_department_isolation",
        "credential_and_internal_notes_redaction",
    }
)

DOCKER_MANDATORY_CHECKS = OFFLINE_MANDATORY_CHECKS | frozenset(
    {
        "docker_disposable_db_validated",
        "docker_migration_007_reapplication_and_verification",
        "docker_end_to_end_workflow_and_resolution",
        "docker_optimistic_concurrency_and_idempotency",
        "docker_db_trigger_and_index_guards",
        "docker_sensitive_workflow_and_redaction",
        "docker_schema_constraints_and_fks",
        "docker_indexes_and_triggers",
        "docker_rls_and_privileges",
        "docker_workflow_data_integrity",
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
        "hosted_workflow_data_integrity",
        "hosted_reference_data_preserved",
    }
)


class VerificationResults:
    def __init__(self, expected: frozenset[str]) -> None:
        self.expected = expected
        self.statuses: dict[str, str] = {name: "SKIPPED" for name in expected}
        self.diagnostics: dict[str, str] = {}

    def record(
        self,
        name: str,
        passed: bool,
        *,
        diagnostic: str | None = None,
    ) -> None:
        self.statuses[name] = "PASS" if passed else "FAIL"
        if not passed and diagnostic:
            self.diagnostics[name] = diagnostic

    def summary_counts(self) -> tuple[int, int, int]:
        passed = sum(1 for name in self.expected if self.statuses.get(name) == "PASS")
        failed = sum(1 for name in self.expected if self.statuses.get(name) == "FAIL")
        skipped = sum(1 for name in self.expected if self.statuses.get(name) == "SKIPPED")
        return passed, failed, skipped


def _make_jwks_and_signer():
    priv = ec.generate_private_key(ec.SECP256R1())
    pub_jwk = json.loads(ECAlgorithm.to_jwk(priv.public_key()))
    pub_jwk["kid"] = "phase-5b-kid"
    pub_jwk["use"] = "sig"
    pub_jwk["alg"] = "ES256"
    jwks = {"keys": [pub_jwk]}
    settings = Settings(
        _env_file=None,
        supabase_url="https://synthetic.supabase.co",
        supabase_auth_verification_mode="jwks",
        supabase_jwt_audience="authenticated",
        supabase_jwt_allowed_algorithms=["ES256", "RS256"],
    )
    issuer = settings.resolved_supabase_jwt_issuer

    def _sign(sub: uuid.UUID, *, expired: bool = False) -> str:
        now = datetime.now(UTC)
        exp = now - timedelta(minutes=5) if expired else now + timedelta(minutes=15)
        return jwt.encode(
            {
                "sub": str(sub),
                "aud": "authenticated",
                "iss": issuer,
                "role": "authenticated",
                "aal": "aal1",
                "session_id": str(uuid.uuid4()),
                "iat": int(now.timestamp()),
                "exp": int(exp.timestamp()),
            },
            priv,
            algorithm="ES256",
            headers={"kid": "phase-5b-kid"},
        )

    jwks_client = SupabaseJwksClient(
        jwks_url=settings.resolved_supabase_jwks_url,
        http_client_factory=lambda: httpx.Client(
            transport=httpx.MockTransport(lambda _r: httpx.Response(200, json=jwks))
        ),
    )
    verifier = SupabaseJwtVerifier(settings=settings, jwks_client=jwks_client)
    return verifier, _sign


def _seed_workflow_sqlite():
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
        ],
    )
    ids = {
        "citizen": uuid.UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1"),
        "citizen_other": uuid.UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa2"),
        "supervisor_d001": uuid.UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb1"),
        "officer_d001_a": uuid.UUID("cccccccc-cccc-4ccc-8ccc-ccccccccccc1"),
        "officer_d001_b": uuid.UUID("cccccccc-cccc-4ccc-8ccc-ccccccccccc2"),
        "officer_inactive_d001": uuid.UUID("cccccccc-cccc-4ccc-8ccc-ccccccccccc3"),
        "supervisor_d002": uuid.UUID("dddddddd-dddd-4ddd-8ddd-ddddddddddd1"),
        "officer_d002": uuid.UUID("eeeeeeee-eeee-4eee-8eee-eeeeeeeeeee1"),
        "admin": uuid.UUID("ffffffff-ffff-4fff-8fff-fffffffffff1"),
    }
    mem_ids = {
        "sup_d001": uuid.UUID("11111111-1111-4111-8111-111111111111"),
        "off_d001_a": uuid.UUID("22222222-2222-4222-8222-222222222221"),
        "off_d001_b": uuid.UUID("22222222-2222-4222-8222-222222222222"),
        "off_d001_inactive": uuid.UUID("22222222-2222-4222-8222-222222222223"),
        "sup_d002": uuid.UUID("33333333-3333-4333-8333-333333333331"),
        "off_d002": uuid.UUID("44444444-4444-4444-8444-444444444441"),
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
                    department_name="Health Services",
                    service_scope="District",
                    jurisdiction_type="District-wide",
                    jurisdiction_mapping="All 1 talukas: Nanded",
                    is_real_contact=False,
                ),
                Taluka(name="Nanded"),
                GrievanceCategory(
                    category_id="C001",
                    category="Infrastructure",
                    subcategory="Road",
                    responsible_department_id="D001",
                    responsible_department="Public Works",
                    default_assignee="Duty Officer",
                    sla_days=5,
                    sensitive=False,
                    identity_hiding=False,
                    default_priority="HIGH",
                    auto_resolution_allowed=True,
                    policy_note="Standard review",
                ),
                GrievanceCategory(
                    category_id="C020",
                    category="Protection",
                    subcategory="Whistleblower",
                    responsible_department_id="D001",
                    responsible_department="Public Works",
                    default_assignee="Duty Officer",
                    sla_days=3,
                    sensitive=True,
                    identity_hiding=True,
                    default_priority="CRITICAL",
                    auto_resolution_allowed=False,
                    policy_note="Mandatory restricted handling",
                ),
                GrievanceCategory(
                    category_id="C002",
                    category="Sanitation",
                    subcategory="Clinic",
                    responsible_department_id="D002",
                    responsible_department="Health Services",
                    default_assignee="Duty Officer",
                    sla_days=5,
                    sensitive=False,
                    identity_hiding=False,
                    default_priority="MEDIUM",
                    auto_resolution_allowed=True,
                    policy_note="Standard review",
                ),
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
                    preferred_language="en",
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
                    display_name="Officer A",
                    platform_role="STAFF",
                    preferred_language="mr",
                    taluka_name=None,
                    is_active=True,
                ),
                Profile(
                    id=ids["officer_d001_b"],
                    display_name="Officer B",
                    platform_role="STAFF",
                    preferred_language="hi",
                    taluka_name=None,
                    is_active=True,
                ),
                Profile(
                    id=ids["officer_inactive_d001"],
                    display_name="Officer Inactive",
                    platform_role="STAFF",
                    preferred_language="en",
                    taluka_name=None,
                    is_active=True,
                ),
                Profile(
                    id=ids["supervisor_d002"],
                    display_name="Supervisor D002",
                    platform_role="STAFF",
                    preferred_language="en",
                    taluka_name=None,
                    is_active=True,
                ),
                Profile(
                    id=ids["officer_d002"],
                    display_name="Officer D002",
                    platform_role="STAFF",
                    preferred_language="en",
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
                DepartmentMembership(
                    id=mem_ids["off_d001_inactive"],
                    user_id=ids["officer_inactive_d001"],
                    department_id="D001",
                    department_role="OFFICER",
                    is_active=False,
                ),
                DepartmentMembership(
                    id=mem_ids["sup_d002"],
                    user_id=ids["supervisor_d002"],
                    department_id="D002",
                    department_role="SUPERVISOR",
                    is_active=True,
                ),
                DepartmentMembership(
                    id=mem_ids["off_d002"],
                    user_id=ids["officer_d002"],
                    department_id="D002",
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
    try:
        assert app is not None
        results.record("application_import", True)
    except Exception as exc:
        results.record(
            "application_import",
            False,
            diagnostic=sanitized_exception_diagnostic("application_import", exc),
        )
        return

    try:
        engine = create_engine(
            "sqlite+pysqlite:///:memory:",
            execution_options={"schema_translate_map": {"app": None}},
        )

        @event.listens_for(engine, "connect")
        def _reg_shims(dbapi_connection, _record):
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
            ],
        )
        tables = set(inspect(engine).get_table_names())
        engine.dispose()
        assert {
            "grievance_assignments",
            "grievance_resolutions",
            "grievance_workflow_audit",
            "grievance_workflow_requests",
        }.issubset(tables)
        results.record("model_registration", True)
    except Exception as exc:
        results.record(
            "model_registration",
            False,
            diagnostic=sanitized_exception_diagnostic("model_registration", exc),
        )

    try:
        assign_req = GrievanceAssignRequest(
            officer_membership_id=uuid.uuid4(),
            expected_version=1,
            assignment_reason="  Assign to field unit  ",
        )
        assert assign_req.assignment_reason == "Assign to field unit"
        reassign_req = GrievanceReassignRequest(
            officer_membership_id=uuid.uuid4(),
            expected_version=2,
            reason="  Field engineer handoff for ward 3  ",
        )
        assert reassign_req.reason == "Field engineer handoff for ward 3"
        start_req = GrievanceStartWorkRequest(expected_version=2)
        assert start_req.expected_version == 2
        res_req = GrievanceResolveRequest(
            expected_version=3,
            public_resolution_summary="  " + ("Inspection complete and repaired. " * 1),
            internal_resolution_notes="  Team verified site.  ",
        )
        assert res_req.internal_resolution_notes == "Team verified site."

        for bad_factory in (
            lambda: GrievanceAssignRequest(
                officer_membership_id=uuid.uuid4(),
                expected_version=0,
            ),
            lambda: GrievanceAssignRequest(
                officer_membership_id=uuid.uuid4(),
                expected_version=True,  # type: ignore[arg-type]
            ),
            lambda: GrievanceReassignRequest(  # type: ignore[call-arg]
                officer_membership_id=uuid.uuid4(),
                expected_version=2,
            ),
            lambda: GrievanceReassignRequest(
                officer_membership_id=uuid.uuid4(),
                expected_version=2,
                reason="   ",
            ),
            lambda: GrievanceReassignRequest(
                officer_membership_id=uuid.uuid4(),
                expected_version=2,
                reason="Too short",
            ),
            lambda: GrievanceResolveRequest(
                expected_version=3,
                public_resolution_summary="too short",
            ),
            lambda: GrievanceResolveRequest(
                expected_version=3,
                public_resolution_summary="Inspection complete and repaired.",
                extra_field="forbidden",  # type: ignore[call-arg]
            ),
        ):
            try:
                bad_factory()
            except (ValidationError, ValueError):
                pass
            else:
                raise AssertionError("Expected ValidationError")
        results.record("schema_validation", True)
    except Exception as exc:
        results.record(
            "schema_validation",
            False,
            diagnostic=sanitized_exception_diagnostic("schema_validation", exc),
        )

    schema = app.openapi()
    paths = schema.get("paths", {})
    expected_routes = {
        ("/api/v1/departments/{department_id}/officers", "GET"),
        ("/api/v1/departments/{department_id}/workload", "GET"),
        ("/api/v1/staff/grievances/assigned-to-me", "GET"),
        ("/api/v1/staff/grievances/{grievance_id}/assign", "POST"),
        ("/api/v1/staff/grievances/{grievance_id}/reassign", "POST"),
        ("/api/v1/staff/grievances/{grievance_id}/start", "POST"),
        ("/api/v1/staff/grievances/{grievance_id}/resolve", "POST"),
        ("/api/v1/staff/grievances/{grievance_id}/workflow", "GET"),
    }
    routes_ok = all(
        path in paths and method.lower() in paths[path]
        for path, method in expected_routes
    )
    results.record(
        "api_routes_registered",
        routes_ok,
        diagnostic=None if routes_ok else "missing_workflow_routes",
    )

    with open("artifacts/openapi.json", encoding="utf-8") as fh:
        artifact_paths = json.load(fh).get("paths", {})
    openapi_ok = all(
        path in paths
        and method.lower() in paths[path]
        and path in artifact_paths
        and method.lower() in artifact_paths[path]
        for path, method in expected_routes
    )
    results.record(
        "openapi_contract",
        openapi_ok,
        diagnostic=None if openapi_ok else "missing_openapi_workflow_paths",
    )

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
        unauth_ok = all(
            resp.status_code == 401
            for resp in (
                client.get("/api/v1/departments/D001/officers"),
                client.get("/api/v1/departments/D001/workload"),
                client.get("/api/v1/staff/grievances/assigned-to-me"),
                client.post(
                    f"/api/v1/staff/grievances/{uuid.uuid4()}/assign",
                    headers={"Idempotency-Key": str(uuid.uuid4())},
                    json={"officer_membership_id": str(uuid.uuid4()), "expected_version": 1},
                ),
            )
        )
        results.record("authentication_enforced_401", unauth_ok)

        c_hdrs = {"Authorization": f"Bearer {sign(ids['citizen'])}"}
        sup_hdrs = {"Authorization": f"Bearer {sign(ids['supervisor_d001'])}"}
        off_a_hdrs = {"Authorization": f"Bearer {sign(ids['officer_d001_a'])}"}
        off_b_hdrs = {"Authorization": f"Bearer {sign(ids['officer_d001_b'])}"}
        sup2_hdrs = {"Authorization": f"Bearer {sign(ids['supervisor_d002'])}"}
        admin_hdrs = {"Authorization": f"Bearer {sign(ids['admin'])}"}

        created = client.post(
            "/api/v1/grievances",
            headers=c_hdrs | {"Idempotency-Key": str(uuid.uuid4())},
            json={
                "title": "Broken water main on Station Road",
                "description": "Heavy leaking water main outside ward 4 dispensary.",
                "category_id": "C001",
                "taluka_name": "Nanded",
                "original_language": "en",
                "location_description": "Station Road Ward 4",
            },
        )
        assert created.status_code == 201
        grievance_id = created.json()["grievance_id"]

        sens_created = client.post(
            "/api/v1/grievances",
            headers=c_hdrs | {"Idempotency-Key": str(uuid.uuid4())},
            json={
                "title": "Confidential safety allegation 001",
                "description": "Sensitive allegation text that must stay redacted.",
                "category_id": "C020",
                "taluka_name": "Nanded",
                "original_language": "en",
                "location_description": "Secret private compound",
            },
        )
        assert sens_created.status_code == 201
        sens_id = sens_created.json()["grievance_id"]

        roster_resp = client.get("/api/v1/departments/D001/officers", headers=sup_hdrs)
        work_resp = client.get("/api/v1/departments/D001/workload", headers=sup_hdrs)
        roster_ok = (
            roster_resp.status_code == 200
            and roster_resp.json()["total"] == 2
            and {i["membership_id"] for i in roster_resp.json()["items"]}
            == {str(mem_ids["off_d001_a"]), str(mem_ids["off_d001_b"])}
            and work_resp.status_code == 200
            and work_resp.json()["submitted_count"] == 2
            and work_resp.json()["active_officer_count"] == 2
            and work_resp.json()["sensitive_open_count"] == 1
        )
        results.record("supervisor_officer_roster_and_workload", roster_ok)

        # Assign to Officer A -> verify assigned-to-me & Reassign to Officer B
        k_assign = str(uuid.uuid4())
        r_assign = client.post(
            f"/api/v1/staff/grievances/{grievance_id}/assign",
            headers=sup_hdrs | {"Idempotency-Key": k_assign},
            json={
                "officer_membership_id": str(mem_ids["off_d001_a"]),
                "expected_version": 1,
                "assignment_reason": "Closest field engineer",
            },
        )
        k_reassign = str(uuid.uuid4())
        r_reassign = client.post(
            f"/api/v1/staff/grievances/{grievance_id}/reassign",
            headers=sup_hdrs | {"Idempotency-Key": k_reassign},
            json={
                "officer_membership_id": str(mem_ids["off_d001_b"]),
                "expected_version": 2,
                "reason": "Shift handoff to Officer B",
            },
        )
        assigned_a = client.get("/api/v1/staff/grievances/assigned-to-me", headers=off_a_hdrs)
        assigned_b = client.get("/api/v1/staff/grievances/assigned-to-me", headers=off_b_hdrs)
        assign_ok = (
            r_assign.status_code == 200
            and r_assign.json()["status"] == "ASSIGNED"
            and r_assign.json()["version"] == 2
            and r_reassign.status_code == 200
            and r_reassign.json()["status"] == "ASSIGNED"
            and r_reassign.json()["version"] == 3
            and r_reassign.json()["active_assignment"]["officer_membership_id"]
            == str(mem_ids["off_d001_b"])
            and assigned_a.json()["total_items"] == 0
            and assigned_b.json()["total_items"] == 1
        )
        results.record("assignment_and_reassignment_workflow", assign_ok)

        # Officer B starts work & resolves
        r_start = client.post(
            f"/api/v1/staff/grievances/{grievance_id}/start",
            headers=off_b_hdrs | {"Idempotency-Key": str(uuid.uuid4())},
            json={"expected_version": 3},
        )
        r_resolve_key = str(uuid.uuid4())
        r_resolve = client.post(
            f"/api/v1/staff/grievances/{grievance_id}/resolve",
            headers=off_b_hdrs | {"Idempotency-Key": r_resolve_key},
            json={
                "expected_version": 4,
                "public_resolution_summary": "Main pipe valve replaced and pressure restored.",
                "internal_resolution_notes": "Vendor invoice #9981; internal supervisor review only.",
            },
        )
        cit_detail = client.get(f"/api/v1/grievances/{grievance_id}", headers=c_hdrs)
        cit_timeline = client.get(f"/api/v1/grievances/{grievance_id}/timeline", headers=c_hdrs)
        resolve_ok = (
            r_start.status_code == 200
            and r_start.json()["status"] == "IN_PROGRESS"
            and r_start.json()["version"] == 4
            and r_resolve.status_code == 200
            and r_resolve.json()["status"] == "RESOLVED"
            and r_resolve.json()["version"] == 5
            and cit_detail.status_code == 200
            and cit_detail.json()["status"] == "RESOLVED"
            and cit_detail.json()["resolution"]["public_resolution_summary"]
            == "Main pipe valve replaced and pressure restored."
            and cit_timeline.status_code == 200
            and len(cit_timeline.json()["items"]) == 4
        )
        results.record("officer_start_and_resolve_workflow", resolve_ok)

        # Optimistic concurrency mismatch check (fresh grievance)
        created_oc = client.post(
            "/api/v1/grievances",
            headers=c_hdrs | {"Idempotency-Key": str(uuid.uuid4())},
            json={
                "title": "Streetlights dark near market",
                "description": "Six streetlights out in ward 2 market street.",
                "category_id": "C001",
                "taluka_name": "Nanded",
                "original_language": "en",
            },
        )
        oc_id = created_oc.json()["grievance_id"]
        stale = client.post(
            f"/api/v1/staff/grievances/{oc_id}/assign",
            headers=sup_hdrs | {"Idempotency-Key": str(uuid.uuid4())},
            json={
                "officer_membership_id": str(mem_ids["off_d001_a"]),
                "expected_version": 99,
            },
        )
        results.record(
            "optimistic_concurrency_version_guard",
            stale.status_code == 409 and stale.json()["error"]["code"] == "GRIEVANCE_VERSION_CONFLICT",
        )

        # Idempotent replay & conflict
        k_idem = str(uuid.uuid4())
        first_idem = client.post(
            f"/api/v1/staff/grievances/{oc_id}/assign",
            headers=sup_hdrs | {"Idempotency-Key": k_idem},
            json={
                "officer_membership_id": str(mem_ids["off_d001_a"]),
                "expected_version": 1,
            },
        )
        replay_idem = client.post(
            f"/api/v1/staff/grievances/{oc_id}/assign",
            headers=sup_hdrs | {"Idempotency-Key": k_idem},
            json={
                "officer_membership_id": str(mem_ids["off_d001_a"]),
                "expected_version": 1,
            },
        )
        conflict_idem = client.post(
            f"/api/v1/staff/grievances/{oc_id}/assign",
            headers=sup_hdrs | {"Idempotency-Key": k_idem},
            json={
                "officer_membership_id": str(mem_ids["off_d001_b"]),
                "expected_version": 1,
            },
        )
        results.record(
            "workflow_idempotency_and_conflict",
            first_idem.status_code == 200
            and first_idem.json()["idempotent_replay"] is False
            and replay_idem.status_code == 200
            and replay_idem.json()["idempotent_replay"] is True
            and replay_idem.headers.get("Idempotency-Replayed") == "true"
            and conflict_idem.status_code == 409
            and conflict_idem.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT",
        )

        # Sensitive grievance fail-closed protection
        sens_assign = client.post(
            f"/api/v1/staff/grievances/{sens_id}/assign",
            headers=sup_hdrs | {"Idempotency-Key": str(uuid.uuid4())},
            json={
                "officer_membership_id": str(mem_ids["off_d001_a"]),
                "expected_version": 1,
            },
        )
        sens_detail_off = client.get(f"/api/v1/staff/grievances/{sens_id}", headers=off_a_hdrs)
        sens_start = client.post(
            f"/api/v1/staff/grievances/{sens_id}/start",
            headers=off_a_hdrs | {"Idempotency-Key": str(uuid.uuid4())},
            json={"expected_version": 2},
        )
        results.record(
            "sensitive_grievance_workflow_restriction",
            sens_assign.status_code == 200
            and sens_assign.json()["workflow_restricted"] is True
            and sens_detail_off.status_code == 200
            and sens_detail_off.json()["content_redacted"] is True
            and sens_detail_off.json()["title"] is None
            and sens_detail_off.json()["description"] is None
            and sens_detail_off.json()["allowed_actions"] == []
            and sens_start.status_code == 403
            and sens_start.json()["error"]["code"] == "SENSITIVE_WORKFLOW_RESTRICTED",
        )

        # Cross-department & citizen & admin isolation
        iso_checks = (
            client.get("/api/v1/departments/D001/officers", headers=off_a_hdrs).status_code == 403,
            client.get("/api/v1/departments/D001/officers", headers=sup2_hdrs).status_code == 403,
            client.get("/api/v1/departments/D001/officers", headers=c_hdrs).status_code == 403,
            client.get("/api/v1/departments/D001/officers", headers=admin_hdrs).status_code == 403,
            client.get(f"/api/v1/staff/grievances/{grievance_id}/workflow", headers=sup2_hdrs).status_code == 404,
            client.get(f"/api/v1/staff/grievances/{grievance_id}/workflow", headers=c_hdrs).status_code == 403,
            client.post(
                f"/api/v1/staff/grievances/{oc_id}/start",
                headers=off_b_hdrs | {"Idempotency-Key": str(uuid.uuid4())},
                json={"expected_version": 2},
            ).status_code == 403,
        )
        results.record("citizen_and_department_isolation", all(iso_checks))

        # Citizen & former-officer privacy: no internal notes or reassignment reasons exposed
        cit_raw = json.dumps(cit_detail.json())
        timeline_raw = json.dumps(cit_timeline.json())
        former_off_detail = client.get(f"/api/v1/staff/grievances/{grievance_id}", headers=off_a_hdrs)
        former_off_wf = client.get(f"/api/v1/staff/grievances/{grievance_id}/workflow", headers=off_a_hdrs)
        former_raw = json.dumps([former_off_detail.json(), former_off_wf.json()])
        redact_ok = (
            "Vendor invoice #9981" not in cit_raw
            and "Officer B" not in cit_raw
            and str(mem_ids["off_d001_b"]) not in cit_raw
            and "Shift handoff" not in timeline_raw
            and "Officer B" not in timeline_raw
            and str(mem_ids["off_d001_b"]) not in timeline_raw
            and former_off_detail.status_code == 200
            and former_off_wf.status_code == 200
            and "Vendor invoice #9981" not in former_raw
            and "Shift handoff to Officer B" not in former_raw
            and "Closest field engineer" not in former_raw
        )
        results.record("credential_and_internal_notes_redaction", redact_ok)
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(prev)
        engine.dispose()


_EXPECTED_PHASE_5B_CHECKS: tuple[tuple[str, str, str], ...] = (
    ("grievance_assignments", "grievance_assignments_officer_role_snapshot_check", r"^\(?(?:officer_role_snapshot = 'OFFICER'::text|officer_role_snapshot = ANY \(ARRAY\['OFFICER'::text\]\))\)?$"),
    ("grievance_assignments", "grievance_assignments_assigned_by_role_snapshot_check", r"^\(?(?:assigned_by_role_snapshot = 'SUPERVISOR'::text|assigned_by_role_snapshot = ANY \(ARRAY\['SUPERVISOR'::text\]\))\)?$"),
    ("grievance_assignments", "grievance_assignments_distinct_memberships_check", r"^\(?officer_membership_id <> assigned_by_membership_id\)?$"),
    ("grievance_assignments", "grievance_assignments_assigned_at_finite_check", r"^\(?(?:pg_catalog\.)?isfinite\(assigned_at\)\)?$"),
    ("grievance_assignments", "grievance_assignments_reason_check", r"^\(?\(?assignment_reason IS NULL\)? OR \(?\(?\(?char_length\(btrim\(\(assignment_reason\)::text\)\) >= 1\)? AND \(?char_length\(btrim\(\(assignment_reason\)::text\)\) <= 500\)?\)? AND \(?\(assignment_reason\)::text = btrim\(\(assignment_reason\)::text\)\)?\)?\)?$"),
    ("grievance_assignments", "grievance_assignments_end_reason_check", r"^\(?\(?end_reason IS NULL\)? OR \(?\(?\(?char_length\(btrim\(\(end_reason\)::text\)\) >= 1\)? AND \(?char_length\(btrim\(\(end_reason\)::text\)\) <= 500\)?\)? AND \(?\(end_reason\)::text = btrim\(\(end_reason\)::text\)\)?\)?\)?$"),
    ("grievance_assignments", "grievance_assignments_lifecycle_consistency_check", r"^\(?\(?\(?is_active IS TRUE\)? AND \(?ended_at IS NULL\)? AND \(?ended_by_membership_id IS NULL\)? AND \(?end_reason IS NULL\)?\)? OR \(?\(?is_active IS FALSE\)? AND \(?ended_at IS NOT NULL\)? AND \(?(?:pg_catalog\.)?isfinite\(ended_at\)\)? AND \(?ended_at >= assigned_at\)? AND \(?ended_by_membership_id IS NOT NULL\)? AND \(?end_reason IS NOT NULL\)?\)?\)?$"),
    ("grievance_resolutions", "grievance_resolutions_cycle_check", r"^\(?resolution_cycle >= 1\)?$"),
    ("grievance_resolutions", "grievance_resolutions_public_summary_check", r"^\(?\(?\(?char_length\(btrim\(public_resolution_summary\)\) >= 20\)? AND \(?char_length\(btrim\(public_resolution_summary\)\) <= 2000\)?\)? AND \(?public_resolution_summary = btrim\(public_resolution_summary\)\)?\)?$"),
    ("grievance_resolutions", "grievance_resolutions_internal_notes_check", r"^\(?\(?internal_resolution_notes IS NULL\)? OR \(?\(?\(?char_length\(btrim\(internal_resolution_notes\)\) >= 1\)? AND \(?char_length\(btrim\(internal_resolution_notes\)\) <= 2000\)?\)? AND \(?internal_resolution_notes = btrim\(internal_resolution_notes\)\)?\)?\)?$"),
    ("grievance_resolutions", "grievance_resolutions_resolved_at_finite_check", r"^\(?(?:pg_catalog\.)?isfinite\(resolved_at\)\)?$"),
    ("grievance_workflow_audit", "grievance_workflow_audit_action_type_check", r"^\(?action_type = ANY \(ARRAY\['ASSIGN'::text, 'REASSIGN'::text, 'START_WORK'::text, 'RESOLVE'::text\]\)\)?$"),
    ("grievance_workflow_audit", "grievance_workflow_audit_previous_status_check", r"^\(?previous_status = ANY \(ARRAY\['SUBMITTED'::text, 'ASSIGNED'::text, 'IN_PROGRESS'::text, 'RESOLVED'::text, 'CLOSED'::text, 'REOPENED'::text\]\)\)?$"),
    ("grievance_workflow_audit", "grievance_workflow_audit_new_status_check", r"^\(?new_status = ANY \(ARRAY\['SUBMITTED'::text, 'ASSIGNED'::text, 'IN_PROGRESS'::text, 'RESOLVED'::text, 'CLOSED'::text, 'REOPENED'::text\]\)\)?$"),
    ("grievance_workflow_audit", "grievance_workflow_audit_actor_role_check", r"^\(?actor_role_snapshot = ANY \(ARRAY\['OFFICER'::text, 'SUPERVISOR'::text\]\)\)?$"),
    ("grievance_workflow_audit", "grievance_workflow_audit_internal_reason_check", r"^\(?\(?internal_reason IS NULL\)? OR \(?\(?\(?char_length\(btrim\(\(internal_reason\)::text\)\) >= 1\)? AND \(?char_length\(btrim\(\(internal_reason\)::text\)\) <= 500\)?\)? AND \(?\(internal_reason\)::text = btrim\(\(internal_reason\)::text\)\)?\)?\)?$"),
    ("grievance_workflow_audit", "grievance_workflow_audit_version_check", r"^\(?grievance_version >= 2\)?$"),
    ("grievance_workflow_audit", "grievance_workflow_audit_occurred_at_finite_check", r"^\(?(?:pg_catalog\.)?isfinite\(occurred_at\)\)?$"),
    ("grievance_workflow_requests", "grievance_workflow_requests_action_type_check", r"^\(?action_type = ANY \(ARRAY\['ASSIGN'::text, 'REASSIGN'::text, 'START_WORK'::text, 'RESOLVE'::text\]\)\)?$"),
    ("grievance_workflow_requests", "grievance_workflow_requests_fingerprint_check", r"^\(?request_fingerprint ~ '\^\[0-9a-f\]\{64\}\$'::text\)?$"),
    ("grievance_workflow_requests", "grievance_workflow_requests_version_check", r"^\(?resulting_version >= 2\)?$"),
    ("grievance_workflow_requests", "grievance_workflow_requests_result_status_check", r"^\(?result_status = ANY \(ARRAY\['ASSIGNED'::text, 'IN_PROGRESS'::text, 'RESOLVED'::text\]\)\)?$"),
)

_EXPECTED_PHASE_5B_FKS: tuple[tuple[str, str, list[str], str, list[str]], ...] = (
    ("grievance_assignments", "grievance_assignments_grievance_id_fkey", ["grievance_id"], "grievances", ["id"]),
    ("grievance_assignments", "grievance_assignments_department_id_fkey", ["department_id"], "department_directory", ["department_id"]),
    ("grievance_assignments", "grievance_assignments_officer_membership_id_fkey", ["officer_membership_id"], "department_memberships", ["id"]),
    ("grievance_assignments", "grievance_assignments_assigned_by_membership_id_fkey", ["assigned_by_membership_id"], "department_memberships", ["id"]),
    ("grievance_assignments", "grievance_assignments_ended_by_membership_id_fkey", ["ended_by_membership_id"], "department_memberships", ["id"]),
    ("grievance_resolutions", "grievance_resolutions_grievance_id_fkey", ["grievance_id"], "grievances", ["id"]),
    ("grievance_resolutions", "grievance_resolutions_assignment_id_fkey", ["assignment_id"], "grievance_assignments", ["id"]),
    ("grievance_resolutions", "grievance_resolutions_resolved_by_membership_id_fkey", ["resolved_by_membership_id"], "department_memberships", ["id"]),
    ("grievance_resolutions", "grievance_resolutions_department_id_fkey", ["department_id"], "department_directory", ["department_id"]),
    ("grievance_workflow_audit", "grievance_workflow_audit_grievance_id_fkey", ["grievance_id"], "grievances", ["id"]),
    ("grievance_workflow_audit", "grievance_workflow_audit_assignment_id_fkey", ["assignment_id"], "grievance_assignments", ["id"]),
    ("grievance_workflow_audit", "grievance_workflow_audit_actor_membership_id_fkey", ["actor_membership_id"], "department_memberships", ["id"]),
    ("grievance_workflow_audit", "grievance_workflow_audit_department_id_fkey", ["department_id"], "department_directory", ["department_id"]),
    ("grievance_workflow_audit", "grievance_workflow_audit_target_officer_id_fkey", ["target_officer_membership_id"], "department_memberships", ["id"]),
    ("grievance_workflow_requests", "grievance_workflow_requests_actor_user_id_fkey", ["actor_user_id"], "profiles", ["id"]),
    ("grievance_workflow_requests", "grievance_workflow_requests_grievance_id_fkey", ["grievance_id"], "grievances", ["id"]),
)

_EXPECTED_PHASE_5B_INDEXES: tuple[tuple[str, str, bool, list[str], list[str], str | None], ...] = (
    ("grievance_assignments", "grievance_assignments_one_active_per_grievance_idx", True, ["grievance_id"], ["ASC"], r"^\(?is_active IS TRUE\)?$"),
    ("grievance_assignments", "grievance_assignments_officer_active_idx", False, ["officer_membership_id", "assigned_at", "id"], ["ASC", "DESC", "DESC"], r"^\(?is_active IS TRUE\)?$"),
    ("grievance_assignments", "grievance_assignments_grievance_history_idx", False, ["grievance_id", "assigned_at", "id"], ["ASC", "ASC", "ASC"], None),
    ("grievance_assignments", "grievance_assignments_department_active_idx", False, ["department_id", "assigned_at", "id"], ["ASC", "DESC", "DESC"], r"^\(?is_active IS TRUE\)?$"),
    ("grievance_resolutions", "grievance_resolutions_assignment_key", True, ["assignment_id"], ["ASC"], None),
    ("grievance_resolutions", "grievance_resolutions_grievance_cycle_key", True, ["grievance_id", "resolution_cycle"], ["ASC", "ASC"], None),
    ("grievance_resolutions", "grievance_resolutions_grievance_resolved_idx", False, ["grievance_id", "resolution_cycle", "resolved_at"], ["ASC", "DESC", "DESC"], None),
    ("grievance_resolutions", "grievance_resolutions_department_resolved_idx", False, ["department_id", "resolved_at"], ["ASC", "DESC"], None),
    ("grievance_workflow_audit", "grievance_workflow_audit_grievance_idx", False, ["grievance_id", "occurred_at", "id"], ["ASC", "ASC", "ASC"], None),
    ("grievance_workflow_requests", "grievance_workflow_requests_actor_action_key", True, ["actor_user_id", "grievance_id", "action_type", "idempotency_key"], ["ASC", "ASC", "ASC", "ASC"], None),
    ("grievance_workflow_requests", "grievance_workflow_requests_lookup_idx", False, ["actor_user_id", "grievance_id", "action_type", "created_at"], ["ASC", "ASC", "ASC", "DESC"], None),
)

_EXPECTED_PHASE_5B_TRIGGERS: dict[tuple[str, str], tuple[str, int]] = {
    ("grievance_assignments", "grievance_assignments_set_updated_at"): ("set_grievance_workflow_updated_at", 19),
    ("grievance_assignments", "grievance_assignments_enforce_integrity"): ("enforce_grievance_assignment_integrity", 23),
    ("grievance_assignments", "grievance_assignments_preserve_history_row"): ("prevent_grievance_workflow_history_mutation", 11),
    ("grievance_assignments", "grievance_assignments_preserve_history_truncate"): ("prevent_grievance_workflow_history_mutation", 34),
    ("grievance_resolutions", "grievance_resolutions_enforce_integrity"): ("enforce_grievance_resolution_integrity", 7),
    ("grievance_resolutions", "grievance_resolutions_append_only_row"): ("prevent_grievance_workflow_history_mutation", 27),
    ("grievance_resolutions", "grievance_resolutions_append_only_truncate"): ("prevent_grievance_workflow_history_mutation", 34),
    ("grievance_workflow_audit", "grievance_workflow_audit_append_only_row"): ("prevent_grievance_workflow_history_mutation", 27),
    ("grievance_workflow_audit", "grievance_workflow_audit_append_only_truncate"): ("prevent_grievance_workflow_history_mutation", 34),
    ("grievance_workflow_requests", "grievance_workflow_requests_append_only_row"): ("prevent_grievance_workflow_history_mutation", 27),
    ("grievance_workflow_requests", "grievance_workflow_requests_append_only_truncate"): ("prevent_grievance_workflow_history_mutation", 34),
}


def _run_sql_verification_assertions(conn) -> tuple[bool, bool, bool, bool, str | None]:
    import re

    tbl_count = int(
        conn.execute(
            text(
                "SELECT count(*) FROM pg_catalog.pg_class c "
                "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'app' AND c.relkind = 'r' "
                "AND c.relname IN ('grievance_assignments', 'grievance_resolutions', 'grievance_workflow_audit', 'grievance_workflow_requests')"
            )
        ).scalar_one()
    )

    # Exact FK verification (source table, constraint name, source cols, dst table, dst cols, RESTRICT, validated)
    fk_rows = conn.execute(
        text(
            """
            SELECT c.relname AS tbl, con.conname AS cname, con.convalidated,
                   con.condeferrable, con.confdeltype::text AS deltype, con.confupdtype::text AS updtype,
                   rc.relname AS dst_tbl, rn.nspname AS dst_nsp,
                   ARRAY(
                       SELECT a.attname::text FROM unnest(con.conkey) WITH ORDINALITY k(attnum, ord)
                       JOIN pg_catalog.pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.attnum
                       ORDER BY k.ord
                   ) AS src_cols,
                   ARRAY(
                       SELECT a.attname::text FROM unnest(con.confkey) WITH ORDINALITY k(attnum, ord)
                       JOIN pg_catalog.pg_attribute a ON a.attrelid = con.confrelid AND a.attnum = k.attnum
                       ORDER BY k.ord
                   ) AS dst_cols
            FROM pg_catalog.pg_constraint con
            JOIN pg_catalog.pg_class c ON c.oid = con.conrelid
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            JOIN pg_catalog.pg_class rc ON rc.oid = con.confrelid
            JOIN pg_catalog.pg_namespace rn ON rn.oid = rc.relnamespace
            WHERE n.nspname = 'app'
              AND c.relname IN ('grievance_assignments', 'grievance_resolutions', 'grievance_workflow_audit', 'grievance_workflow_requests')
              AND con.contype = 'f'
            """
        )
    ).fetchall()
    by_fk = {(r.tbl, r.cname): r for r in fk_rows}
    bad_fks = []
    for tbl, cname, src_cols, dst_tbl, dst_cols in _EXPECTED_PHASE_5B_FKS:
        r = by_fk.get((tbl, cname))
        if (
            r is None
            or not bool(r.convalidated)
            or bool(r.condeferrable)
            or r.deltype != "r"
            or r.updtype != "a"
            or r.dst_nsp != "app"
            or r.dst_tbl != dst_tbl
            or list(r.src_cols) != src_cols
            or list(r.dst_cols) != dst_cols
        ):
            bad_fks.append(f"{tbl}.{cname}")

    # Exact semantic CHECK constraint verification
    chk_rows = conn.execute(
        text(
            """
            SELECT c.relname AS tbl, con.conname AS cname, con.convalidated,
                   pg_catalog.pg_get_expr(con.conbin, con.conrelid) AS expr
            FROM pg_catalog.pg_constraint con
            JOIN pg_catalog.pg_class c ON c.oid = con.conrelid
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'app'
              AND c.relname IN ('grievance_assignments', 'grievance_resolutions', 'grievance_workflow_audit', 'grievance_workflow_requests')
              AND con.contype = 'c'
            """
        )
    ).fetchall()
    by_chk = {(r.tbl, r.cname): r for r in chk_rows}
    bad_checks = []
    for tbl, cname, pattern in _EXPECTED_PHASE_5B_CHECKS:
        r = by_chk.get((tbl, cname))
        if r is None or not bool(r.convalidated):
            bad_checks.append(f"{tbl}.{cname}")
            continue
        expr = re.sub(r"\s+", " ", str(r.expr or ""))
        if (
            re.search(r"(^|\W)or\s+true\b", expr, re.IGNORECASE)
            or expr in {"true", "(true)"}
            or re.match(pattern, expr) is None
        ):
            bad_checks.append(f"{tbl}.{cname}")

    schema_ok = tbl_count == 4 and not bad_fks and not bad_checks

    # Exact index, key columns, sort directions, partial predicates
    idx_rows = conn.execute(
        text(
            """
            SELECT c.relname AS tbl, ic.relname AS iname, am.amname,
                   idx.indisunique, idx.indisvalid, idx.indisready, idx.indnkeyatts,
                   ARRAY(
                       SELECT a.attname::text FROM unnest(idx.indkey::smallint[]) WITH ORDINALITY k(attnum, ord)
                       JOIN pg_catalog.pg_attribute a ON a.attrelid = idx.indrelid AND a.attnum = k.attnum
                       ORDER BY k.ord
                   ) AS cols,
                   ARRAY(
                       SELECT CASE WHEN (opt & 1) <> 0 THEN 'DESC' ELSE 'ASC' END
                       FROM unnest(idx.indoption::smallint[]) WITH ORDINALITY o(opt, ord)
                       ORDER BY o.ord
                   ) AS dirs,
                   pg_catalog.pg_get_expr(idx.indpred, idx.indrelid) AS pred
            FROM pg_catalog.pg_index idx
            JOIN pg_catalog.pg_class ic ON ic.oid = idx.indexrelid
            JOIN pg_catalog.pg_class c ON c.oid = idx.indrelid
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            JOIN pg_catalog.pg_am am ON am.oid = ic.relam
            WHERE n.nspname = 'app'
              AND c.relname IN ('grievance_assignments', 'grievance_resolutions', 'grievance_workflow_audit', 'grievance_workflow_requests')
            """
        )
    ).fetchall()
    by_idx = {(r.tbl, r.iname): r for r in idx_rows}
    bad_indexes = []
    for tbl, iname, exp_unique, exp_cols, exp_dirs, exp_pred_pat in _EXPECTED_PHASE_5B_INDEXES:
        r = by_idx.get((tbl, iname))
        if (
            r is None
            or r.amname != "btree"
            or bool(r.indisunique) != exp_unique
            or not bool(r.indisvalid)
            or not bool(r.indisready)
            or int(r.indnkeyatts) != len(exp_cols)
            or list(r.cols) != exp_cols
            or list(r.dirs) != exp_dirs
        ):
            bad_indexes.append(f"{tbl}.{iname}")
            continue
        pred = re.sub(r"\s+", " ", str(r.pred)) if r.pred is not None else None
        if (exp_pred_pat is None and pred is not None) or (
            exp_pred_pat is not None and (pred is None or re.match(exp_pred_pat, pred) is None)
        ):
            bad_indexes.append(f"{tbl}.{iname}")

    # Exact trigger contracts
    trig_rows = conn.execute(
        text(
            """
            SELECT c.relname AS tbl, t.tgname, t.tgenabled, t.tgtype,
                   pg_catalog.cardinality(t.tgattr) AS tgattr_count,
                   t.tgqual IS NOT NULL AS has_qual,
                   coalesce(octet_length(t.tgargs), 0) AS args_len,
                   p.proname AS fn_name, pn.nspname AS fn_nsp
            FROM pg_catalog.pg_trigger t
            JOIN pg_catalog.pg_class c ON c.oid = t.tgrelid
            JOIN pg_catalog.pg_namespace cn ON cn.oid = c.relnamespace
            JOIN pg_catalog.pg_proc p ON p.oid = t.tgfoid
            JOIN pg_catalog.pg_namespace pn ON pn.oid = p.pronamespace
            WHERE cn.nspname = 'app'
              AND c.relname IN ('grievance_assignments', 'grievance_resolutions', 'grievance_workflow_audit', 'grievance_workflow_requests')
              AND NOT t.tgisinternal
            """
        )
    ).fetchall()
    by_trig = {(r.tbl, r.tgname): r for r in trig_rows}
    bad_triggers = []
    for key, (exp_fn, exp_tgtype) in _EXPECTED_PHASE_5B_TRIGGERS.items():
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

    # Exact function security contracts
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
                  'set_grievance_workflow_updated_at',
                  'enforce_grievance_assignment_integrity',
                  'enforce_grievance_resolution_integrity',
                  'prevent_grievance_workflow_history_mutation'
              )
            """
        )
    ).fetchall()
    by_fn = {r.proname: r for r in fn_rows}
    bad_fns = []
    for fn_name in (
        "set_grievance_workflow_updated_at",
        "enforce_grievance_assignment_integrity",
        "enforce_grievance_resolution_integrity",
        "prevent_grievance_workflow_history_mutation",
    ):
        r = by_fn.get(fn_name)
        cfg = [str(v).replace(" ", "") for v in (r.proconfig or ())] if r else []
        if (
            r is None
            or bool(r.prosecdef)
            or int(r.pronargs) != 0
            or r.ret_type != "trigger"
            or r.lanname != "plpgsql"
            or cfg != ['search_path=""']
            or not bool(r.has_acl)
            or bool(r.public_exec)
            or bool(r.client_exec)
        ):
            bad_fns.append(fn_name)

    idx_ok = not bad_indexes and not bad_triggers and not bad_fns

    priv = conn.execute(
        text(
            """
            SELECT
                (SELECT count(*) FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                 WHERE n.nspname = 'app' AND c.relname IN ('grievance_assignments', 'grievance_resolutions', 'grievance_workflow_audit', 'grievance_workflow_requests')
                   AND c.relrowsecurity IS TRUE) AS rls_count,
                (SELECT count(*) FROM pg_catalog.pg_policies WHERE schemaname = 'app' AND tablename IN ('grievance_assignments', 'grievance_resolutions', 'grievance_workflow_audit', 'grievance_workflow_requests')) AS pol_count,
                (SELECT count(*) FROM pg_catalog.pg_roles pr
                 CROSS JOIN (VALUES ('app.grievance_assignments'), ('app.grievance_resolutions'), ('app.grievance_workflow_audit'), ('app.grievance_workflow_requests')) tt(tbl)
                 CROSS JOIN (VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('DELETE'), ('TRUNCATE'), ('REFERENCES'), ('TRIGGER')) p(priv)
                 WHERE pr.rolname IN ('anon', 'authenticated') AND pg_catalog.to_regclass(tt.tbl) IS NOT NULL
                   AND pg_catalog.has_table_privilege(pr.rolname, tt.tbl, p.priv))
                + CASE WHEN pg_catalog.current_setting('server_version_num')::integer >= 170000 THEN (
                    SELECT count(*) FROM pg_catalog.pg_roles pr
                    CROSS JOIN (VALUES ('app.grievance_assignments'), ('app.grievance_resolutions'), ('app.grievance_workflow_audit'), ('app.grievance_workflow_requests')) tt(tbl)
                    WHERE pr.rolname IN ('anon', 'authenticated') AND pg_catalog.to_regclass(tt.tbl) IS NOT NULL
                      AND pg_catalog.has_table_privilege(pr.rolname, tt.tbl, 'MAINTAIN')
                ) ELSE 0 END AS table_privs,
                (SELECT count(*) FROM pg_catalog.pg_roles pr
                 CROSS JOIN (VALUES ('app.grievance_assignments'), ('app.grievance_resolutions'), ('app.grievance_workflow_audit'), ('app.grievance_workflow_requests')) tt(tbl)
                 CROSS JOIN (VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('REFERENCES')) p(priv)
                 WHERE pr.rolname IN ('anon', 'authenticated') AND pg_catalog.to_regclass(tt.tbl) IS NOT NULL
                   AND pg_catalog.has_any_column_privilege(pr.rolname, tt.tbl, p.priv)) AS col_privs,
                (SELECT count(*) FROM information_schema.role_table_grants WHERE table_schema = 'app' AND table_name IN ('grievance_assignments', 'grievance_resolutions', 'grievance_workflow_audit', 'grievance_workflow_requests') AND grantee = 'PUBLIC')
                + (SELECT count(*) FROM information_schema.role_column_grants WHERE table_schema = 'app' AND table_name IN ('grievance_assignments', 'grievance_resolutions', 'grievance_workflow_audit', 'grievance_workflow_requests') AND grantee = 'PUBLIC') AS pub_privs
            """
        )
    ).mappings().one()
    priv_ok = (
        int(priv["rls_count"]) == 4
        and int(priv["pol_count"]) == 0
        and int(priv["table_privs"]) == 0
        and int(priv["col_privs"]) == 0
        and int(priv["pub_privs"]) == 0
    )

    integrity = conn.execute(
        text(
            """
            SELECT
                (SELECT count(*) FROM (SELECT grievance_id FROM app.grievance_assignments WHERE is_active IS TRUE GROUP BY grievance_id HAVING count(*) > 1) s) AS multi_active,
                (SELECT count(*) FROM app.grievances g WHERE g.status IN ('ASSIGNED', 'IN_PROGRESS') AND NOT EXISTS (SELECT 1 FROM app.grievance_assignments a WHERE a.grievance_id = g.id AND a.is_active IS TRUE AND a.department_id = g.department_id)) AS missing_active,
                (SELECT count(*) FROM app.grievances g WHERE g.status IN ('RESOLVED', 'CLOSED') AND EXISTS (SELECT 1 FROM app.grievance_assignments a WHERE a.grievance_id = g.id AND a.is_active IS TRUE)) AS terminal_active,
                (SELECT count(*) FROM app.grievances g WHERE g.status = 'RESOLVED' AND NOT EXISTS (SELECT 1 FROM app.grievance_resolutions r WHERE r.grievance_id = g.id)) AS missing_res,
                (SELECT count(*) FROM app.grievance_resolutions r JOIN app.grievances g ON g.id = r.grievance_id WHERE g.is_sensitive IS TRUE OR g.identity_hiding IS TRUE) AS sens_res
            """
        )
    ).mappings().one()
    data_ok = all(int(v) == 0 for v in integrity.values())

    diag_parts = []
    if bad_fks:
        diag_parts.append(f"bad_fks={bad_fks}")
    if bad_checks:
        diag_parts.append(f"bad_checks={bad_checks}")
    if bad_indexes:
        diag_parts.append(f"bad_indexes={bad_indexes}")
    if bad_triggers:
        diag_parts.append(f"bad_triggers={bad_triggers}")
    if bad_fns:
        diag_parts.append(f"bad_fns={bad_fns}")
    if not priv_ok:
        diag_parts.append("priv=False")
    if not data_ok:
        diag_parts.append("data=False")
    diag = "; ".join(diag_parts) if diag_parts else None
    return schema_ok, idx_ok, priv_ok, data_ok, diag


def _run_docker_checks(results: VerificationResults) -> None:
    from backend.tests.grievance_workflow_db_support import (
        apply_migration_007,
        capture_workflow_db_fingerprint,
        cleanup_isolated_grievance_database,
        provision_isolated_workflow_database,
        validate_disposable_grievance_bootstrap,
    )

    bootstrap = validate_disposable_grievance_bootstrap()
    results.record("docker_disposable_db_validated", True)
    before_parent = capture_workflow_db_fingerprint(bootstrap.engine)
    isolated = None
    cleaned = False

    try:
        isolated = provision_isolated_workflow_database(bootstrap, apply_migration_007_flag=True)
        # Re-apply migration 007 twice to confirm idempotency
        apply_migration_007(isolated.engine)
        results.record("docker_migration_007_reapplication_and_verification", True)

        cit_id = uuid.UUID("90000000-0000-4000-8000-000000000001")
        sup_id = uuid.UUID("90000000-0000-4000-8000-000000000002")
        off_a_id = uuid.UUID("90000000-0000-4000-8000-000000000003")
        off_b_id = uuid.UUID("90000000-0000-4000-8000-000000000004")
        sup_mem = uuid.UUID("91000000-0000-4000-8000-000000000002")
        off_a_mem = uuid.UUID("91000000-0000-4000-8000-000000000003")
        off_b_mem = uuid.UUID("91000000-0000-4000-8000-000000000004")

        with isolated.engine.begin() as tx:
            cat_sens, sens_dept = tx.execute(
                text(
                    "SELECT category_id, responsible_department_id "
                    "FROM app.grievance_category_master "
                    "WHERE sensitive IS TRUE ORDER BY category_id LIMIT 1"
                )
            ).one()

            for uid in (cit_id, sup_id, off_a_id, off_b_id):
                tx.execute(text("INSERT INTO auth.users(id) VALUES (:id)"), {"id": uid})

            for uid, name, role, lang, taluka in (
                (cit_id, "Docker Citizen", "CITIZEN", "en", "Nanded"),
                (sup_id, "Docker Supervisor", "STAFF", "en", None),
                (off_a_id, "Docker Officer A", "STAFF", "en", None),
                (off_b_id, "Docker Officer B", "STAFF", "hi", None),
            ):
                tx.execute(
                    text(
                        "UPDATE app.profiles "
                        "SET display_name = :name, platform_role = :role, "
                        "preferred_language = :lang, taluka_name = :taluka, is_active = true "
                        "WHERE id = :uid"
                    ),
                    {
                        "uid": uid,
                        "name": name,
                        "role": role,
                        "lang": lang,
                        "taluka": taluka,
                    },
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
            sens_sup_mem = tx.execute(
                text(
                    "INSERT INTO app.department_memberships(id, user_id, department_id, department_role, is_active) "
                    "VALUES (:mid, :uid, :dept, 'SUPERVISOR', true) "
                    "ON CONFLICT (user_id, department_id) DO UPDATE "
                    "SET department_role = 'SUPERVISOR', is_active = true "
                    "RETURNING id"
                ),
                {"mid": uuid.uuid4(), "uid": sup_id, "dept": sens_dept},
            ).scalar_one()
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

        SessionPG = sessionmaker(bind=isolated.engine, autoflush=False, autocommit=False)
        verifier, sign = _make_jwks_and_signer()

        def _pg_repo_dep():
            db = SessionPG()
            try:
                yield IdentityRepository(db)
            finally:
                db.close()

        def _pg_db_dep():
            db = SessionPG()
            try:
                yield db
            finally:
                db.close()

        @contextmanager
        def _pg_writable():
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
        app.dependency_overrides[auth_dependencies.get_identity_repository] = _pg_repo_dep
        app.dependency_overrides[api_dependencies.get_reference_db] = _pg_db_dep
        app.dependency_overrides[api_dependencies.get_writable_session_opener] = (
            lambda: _pg_writable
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
                    "title": "Docker workflow bridge repair",
                    "description": "Bridge railing bent near sector 3 crossing.",
                    "category_id": "C001",
                    "taluka_name": "Nanded",
                    "original_language": "en",
                },
            )
            gid = sub.json()["grievance_id"]

            r1 = client.post(
                f"/api/v1/staff/grievances/{gid}/assign",
                headers=s_hdr | {"Idempotency-Key": str(uuid.uuid4())},
                json={"officer_membership_id": str(off_a_mem), "expected_version": 1},
            )
            k_re = str(uuid.uuid4())
            r2 = client.post(
                f"/api/v1/staff/grievances/{gid}/reassign",
                headers=s_hdr | {"Idempotency-Key": k_re},
                json={"officer_membership_id": str(off_b_mem), "expected_version": 2, "reason": "Field coverage"},
            )
            r2_replay = client.post(
                f"/api/v1/staff/grievances/{gid}/reassign",
                headers=s_hdr | {"Idempotency-Key": k_re},
                json={"officer_membership_id": str(off_b_mem), "expected_version": 2, "reason": "Field coverage"},
            )
            r3 = client.post(
                f"/api/v1/staff/grievances/{gid}/start",
                headers=ob_hdr | {"Idempotency-Key": str(uuid.uuid4())},
                json={"expected_version": 3},
            )
            r4 = client.post(
                f"/api/v1/staff/grievances/{gid}/resolve",
                headers=ob_hdr | {"Idempotency-Key": str(uuid.uuid4())},
                json={
                    "expected_version": 4,
                    "public_resolution_summary": "Replaced bridge railing bolts and repainted post.",
                    "internal_resolution_notes": "Secret internal crew log.",
                },
            )
            hist = client.get(f"/api/v1/staff/grievances/{gid}/workflow", headers=s_hdr)
            cit_d = client.get(f"/api/v1/grievances/{gid}", headers=c_hdr)
            results.record(
                "docker_end_to_end_workflow_and_resolution",
                r1.status_code == 200
                and r2.status_code == 200
                and r3.status_code == 200
                and r4.status_code == 200
                and r4.json()["status"] == "RESOLVED"
                and hist.status_code == 200
                and len(hist.json()["assignment_history"]) == 2
                and len(hist.json()["audit_trail"]) == 4
                and cit_d.json()["resolution"]["public_resolution_summary"]
                == "Replaced bridge railing bolts and repainted post."
                and "Secret internal crew log" not in json.dumps(cit_d.json()),
            )
            oc_sub = client.post(
                "/api/v1/grievances",
                headers=c_hdr | {"Idempotency-Key": str(uuid.uuid4())},
                json={
                    "title": "Docker concurrency check grievance",
                    "description": "Grievance for Docker optimistic concurrency check.",
                    "category_id": "C001",
                    "taluka_name": "Nanded",
                    "original_language": "en",
                },
            )
            oc_gid = oc_sub.json()["grievance_id"]
            client.post(
                f"/api/v1/staff/grievances/{oc_gid}/assign",
                headers=s_hdr | {"Idempotency-Key": str(uuid.uuid4())},
                json={"officer_membership_id": str(off_b_mem), "expected_version": 1},
            )
            stale = client.post(
                f"/api/v1/staff/grievances/{oc_gid}/start",
                headers=ob_hdr | {"Idempotency-Key": str(uuid.uuid4())},
                json={"expected_version": 1},
            )
            results.record(
                "docker_optimistic_concurrency_and_idempotency",
                r2_replay.status_code == 200
                and r2_replay.json()["idempotent_replay"] is True
                and stale.status_code == 409
                and stale.json()["error"]["code"] == "GRIEVANCE_VERSION_CONFLICT",
            )

            # Sensitive grievance check
            sens = client.post(
                "/api/v1/grievances",
                headers=c_hdr | {"Idempotency-Key": str(uuid.uuid4())},
                json={
                    "title": "Docker sensitive report 101",
                    "description": "Confidential report content never leaked.",
                    "category_id": cat_sens,
                    "taluka_name": "Nanded",
                    "original_language": "en",
                },
            )
            sgid = sens.json()["grievance_id"]
            sa = client.post(
                f"/api/v1/staff/grievances/{sgid}/assign",
                headers=s_hdr | {"Idempotency-Key": str(uuid.uuid4())},
                json={"officer_membership_id": str(sens_off_mem), "expected_version": 1},
            )
            ss = client.post(
                f"/api/v1/staff/grievances/{sgid}/start",
                headers=oa_hdr | {"Idempotency-Key": str(uuid.uuid4())},
                json={"expected_version": 2},
            )
            sd = client.get(f"/api/v1/staff/grievances/{sgid}", headers=oa_hdr)
            results.record(
                "docker_sensitive_workflow_and_redaction",
                sa.status_code == 200
                and ss.status_code == 403
                and ss.json()["error"]["code"] == "SENSITIVE_WORKFLOW_RESTRICTED"
                and sd.status_code == 200
                and sd.json()["content_redacted"] is True
                and sd.json()["title"] is None,
            )

            # DB trigger guard check (sensitive resolution blocked at DB trigger level)
            trig_blocked = False
            with isolated.engine.begin() as tx:
                active_id = tx.execute(
                    text("SELECT id FROM app.grievance_assignments WHERE grievance_id = :g AND is_active IS TRUE"),
                    {"g": sgid},
                ).scalar_one()
                tx.execute(
                    text("UPDATE app.grievances SET status = 'IN_PROGRESS', version = 3 WHERE id = :g"),
                    {"g": sgid},
                )
            try:
                with isolated.engine.begin() as tx:
                    tx.execute(
                        text(
                            "INSERT INTO app.grievance_resolutions(grievance_id, assignment_id, resolved_by_membership_id, department_id, resolution_cycle, public_resolution_summary) "
                            "VALUES (:g, :a, :m, :d, 1, 'Attempting unauthorized sensitive resolution bypass.')"
                        ),
                        {"g": sgid, "a": active_id, "m": sens_off_mem, "d": sens_dept},
                    )
            except Exception as exc:
                trig_blocked = "Sensitive grievances cannot be resolved" in str(exc)
            results.record("docker_db_trigger_and_index_guards", trig_blocked)

            with isolated.engine.connect() as conn:
                conn.execute(text("SET TRANSACTION READ ONLY"))
                s_ok, i_ok, p_ok, d_ok, diag = _run_sql_verification_assertions(conn)
            results.record("docker_schema_constraints_and_fks", s_ok, diagnostic=diag)
            results.record("docker_indexes_and_triggers", i_ok, diagnostic=diag)
            results.record("docker_rls_and_privileges", p_ok, diagnostic=diag)
            results.record("docker_workflow_data_integrity", d_ok, diagnostic=diag)
        finally:
            app.dependency_overrides.clear()
            app.dependency_overrides.update(prev)
            assert isolated.engine.pool.checkedout() == 0
    finally:
        try:
            if isolated is not None:
                cleanup_isolated_grievance_database(bootstrap, isolated)
                cleaned = True
        finally:
            after_parent = capture_workflow_db_fingerprint(bootstrap.engine)
            bootstrap.engine.dispose()
    results.record(
        "docker_parent_preserved_and_cleaned_up",
        cleaned and before_parent == after_parent,
    )


def _run_hosted_checks(results: VerificationResults) -> None:
    if os.getenv("RUN_HOSTED_WORKFLOW_VERIFICATION", "").lower() != "true":
        raise RuntimeError(
            "Set RUN_HOSTED_WORKFLOW_VERIFICATION=true to run read-only hosted verification."
        )
    results.record("hosted_opt_in_verified", True)
    session = None
    try:
        try:
            session = get_session_factory()()
            conn = session.connection()
            conn.execute(text("SELECT 1")).scalar_one()
        except Exception as exc:
            results.record(
                "hosted_db_connection",
                False,
                diagnostic=sanitized_exception_diagnostic("hosted_db_connection", exc),
            )
            return
        results.record("hosted_db_connection", True)
        try:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            ro = conn.execute(text("SHOW transaction_read_only")).scalar_one() == "on"
            results.record("hosted_read_only_transaction", ro)
            s_ok, i_ok, p_ok, d_ok, diag = _run_sql_verification_assertions(conn)
            results.record("hosted_schema_constraints_and_fks", s_ok, diagnostic=diag)
            results.record("hosted_indexes_and_triggers", i_ok, diagnostic=diag)
            results.record("hosted_rls_and_privileges", p_ok, diagnostic=diag)
            results.record("hosted_workflow_data_integrity", d_ok, diagnostic=diag)
            ref_counts = conn.execute(
                text(
                    "SELECT (SELECT count(*) FROM app.department_directory) AS d, "
                    "(SELECT count(*) FROM app.grievance_category_master) AS c, "
                    "(SELECT count(*) FROM app.mock_grievance_history) AS h, "
                    "(SELECT count(*) FROM app.talukas) AS t"
                )
            ).mappings().one()
            results.record(
                "hosted_reference_data_preserved",
                int(ref_counts["d"]) == 20
                and int(ref_counts["c"]) == 30
                and int(ref_counts["h"]) == 800
                and int(ref_counts["t"]) == 16,
            )
        finally:
            try:
                session.rollback()
            except Exception:
                pass
    finally:
        if session is not None:
            session.close()
        dispose_engine()


def run_verification(
    *,
    mode: str = "offline",
    output: TextIO | None = None,
) -> int:
    stream = output or sys.stdout
    expected = {
        "offline": OFFLINE_MANDATORY_CHECKS,
        "docker": DOCKER_MANDATORY_CHECKS,
        "hosted": HOSTED_MANDATORY_CHECKS,
    }[mode]
    results = VerificationResults(expected)

    try:
        if mode in {"offline", "docker"}:
            _run_offline_checks(results)
        if mode == "docker":
            _run_docker_checks(results)
        elif mode == "hosted":
            _run_hosted_checks(results)
    except Exception as exc:
        print(
            sanitized_exception_diagnostic("verify_grievance_workflow", exc),
            file=stream,
        )
        return 1

    passed, failed, skipped = results.summary_counts()
    for name in sorted(expected):
        line = f"{name:<48} {results.statuses[name]}"
        if name in results.diagnostics:
            line += f" ({results.diagnostics[name]})"
        print(line, file=stream)
    print(f"Mandatory checks passed: {passed}/{len(expected)}", file=stream)
    print(f"Mandatory checks failed: {failed}", file=stream)
    print(f"Mandatory checks skipped: {skipped}", file=stream)
    final_pass = passed == len(expected) and failed == 0 and skipped == 0
    print(f"FINAL RESULT: {'PASS' if final_pass else 'FAIL'}", file=stream)
    return 0 if final_pass else 1


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Verify Nyay Saathi Phase 5B Grievance Assignment & Resolution Workflow."
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--docker", action="store_true", help="Run offline + isolated Docker PG checks.")
    group.add_argument("--hosted", action="store_true", help="Run opt-in read-only hosted Supabase checks.")
    args = parser.parse_args()
    mode = "docker" if args.docker else ("hosted" if args.hosted else "offline")
    return run_verification(mode=mode)


if __name__ == "__main__":
    raise SystemExit(main())
