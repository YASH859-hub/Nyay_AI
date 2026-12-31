from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
import json
import os
import re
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
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import backend.app.api.auth_dependencies as auth_dependencies
import backend.app.api.dependencies as api_dependencies
from backend.app.core.security import SupabaseJwksClient, SupabaseJwtVerifier
from backend.app.database.base import Base
from backend.app.database.connection import dispose_engine
from backend.app.database.session import get_session_factory
from backend.app.main import app
from backend.app.models import (
    Department,
    DepartmentMembership,
    Grievance,
    GrievanceCategory,
    GrievanceEvent,
    Profile,
    Taluka,
)
from backend.app.repositories.identity import IdentityRepository
from backend.app.schemas.grievance import (
    CitizenGrievanceDetail,
    GrievanceCreateRequest,
    GrievancePriority,
    GrievanceStatus,
    StaffGrievanceDetail,
    StaffGrievanceQueueItem,
)
from backend.app.services.grievance_policy import (
    compute_request_fingerprint,
    compute_sla_due_at,
    compute_sla_metrics,
)
from scripts.verify_auth import _IsolatedSettings
from scripts.verify_identity import _matches_allowed_values, sanitized_exception_diagnostic

OFFLINE_MANDATORY_CHECKS = frozenset(
    {
        "application_import",
        "model_registration",
        "schema_validation",
        "api_routes_registered",
        "openapi_contract",
        "authentication_enforced_401",
        "citizen_profile_completeness_guard",
        "category_routing_and_priority",
        "sla_calculation_and_boundary",
        "sensitive_grievance_protection",
        "citizen_ownership_isolation",
        "department_scope_isolation",
        "idempotency_and_conflict",
        "credential_and_content_redaction",
    }
)

DOCKER_MANDATORY_CHECKS = OFFLINE_MANDATORY_CHECKS | frozenset(
    {
        "docker_disposable_db_validated",
        "docker_grievance_submission_and_event",
        "docker_idempotency_and_conflict",
        "docker_citizen_and_department_isolation",
        "docker_sensitive_masking",
        "docker_transaction_atomicity",
        "docker_event_immutability",
        "docker_schema_constraints_and_fks",
        "docker_indexes_and_triggers",
        "docker_rls_and_privileges",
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
        "hosted_grievance_data_integrity",
        "hosted_reference_data_preservation",
    }
)


class VerificationResults:
    def __init__(self, required: frozenset[str]) -> None:
        self.required = required
        self.checks: dict[str, bool | None] = {}
        self.diagnostics: dict[str, str] = {}

    def record(
        self,
        name: str,
        passed: bool | None,
        *,
        diagnostic: str | None = None,
    ) -> None:
        self.checks[name] = passed
        if diagnostic:
            self.diagnostics[name] = diagnostic

    def complete(self) -> bool:
        return all(self.checks.get(name) is True for name in self.required)


def _status(output: TextIO, label: str, passed: bool | None) -> None:
    state = "SKIPPED" if passed is None else "PASS" if passed else "FAIL"
    print(f"{label:<44} {state}", file=output)


def _strip_outer_parens(expr: str) -> str:
    text_s = re.sub(r"\s+", " ", expr).strip()
    while text_s.startswith("(") and text_s.endswith(")"):
        depth = 0
        balanced = True
        for i, ch in enumerate(text_s):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and i < len(text_s) - 1:
                    balanced = False
                    break
        if balanced and depth == 0:
            text_s = text_s[1:-1].strip()
        else:
            break
    return text_s


def _make_signed_context(sub_map: dict[str, uuid.UUID]):
    priv = ec.generate_private_key(ec.SECP256R1())
    pub_jwk = json.loads(ECAlgorithm.to_jwk(priv.public_key()))
    pub_jwk.update({"kid": "grievance-verify-kid", "use": "sig", "alg": "ES256"})
    settings = _IsolatedSettings(
        _env_file=None,
        supabase_url="https://synthetic.supabase.co",
        supabase_jwt_issuer=None,
        supabase_jwks_url=None,
        supabase_publishable_key=None,
        supabase_secret_key=None,
        supabase_auth_verification_mode="jwks",
        supabase_jwt_audience="authenticated",
        supabase_jwt_allowed_algorithms=["ES256", "RS256"],
    )
    jwks_client = SupabaseJwksClient(
        jwks_url=settings.resolved_supabase_jwks_url,
        http_client_factory=lambda: httpx.Client(
            transport=httpx.MockTransport(
                lambda _r: httpx.Response(200, json={"keys": [pub_jwk]})
            )
        ),
    )
    verifier = SupabaseJwtVerifier(settings=settings, jwks_client=jwks_client)

    def _sign(sub: uuid.UUID) -> str:
        now = datetime.now(UTC)
        return jwt.encode(
            {
                "iss": settings.resolved_supabase_jwt_issuer,
                "sub": str(sub),
                "aud": "authenticated",
                "role": "authenticated",
                "iat": int((now - timedelta(seconds=5)).timestamp()),
                "exp": int((now + timedelta(seconds=300)).timestamp()),
                "session_id": str(uuid.uuid4()),
            },
            priv,
            algorithm="ES256",
            headers={"kid": "grievance-verify-kid"},
        )

    return verifier, {label: _sign(uid) for label, uid in sub_map.items()}


@contextmanager
def _sqlite_grievance_app_overrides(verifier: SupabaseJwtVerifier):
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
        execution_options={"schema_translate_map": {"app": None}},
    )

    @event.listens_for(engine, "connect")
    def _sqlite_shims(dbapi_connection, _record):
        dbapi_connection.create_function(
            "btrim",
            1,
            lambda v: v.strip() if v is not None else None,
        )
        dbapi_connection.create_function(
            "gen_random_uuid",
            0,
            lambda: uuid.uuid4().hex,
        )

    Base.metadata.create_all(
        engine,
        tables=[
            Taluka.__table__,
            Department.__table__,
            GrievanceCategory.__table__,
            Profile.__table__,
            DepartmentMembership.__table__,
            Grievance.__table__,
            GrievanceEvent.__table__,
        ],
    )

    ids = {
        "citizen_a": uuid.uuid4(),
        "citizen_b": uuid.uuid4(),
        "citizen_incomplete": uuid.uuid4(),
        "officer_d001": uuid.uuid4(),
        "officer_d002": uuid.uuid4(),
    }
    now = datetime.now(UTC)
    with Session(engine) as seed:
        seed.add_all([Taluka(name="Nanded"), Taluka(name="Mukhed")])
        seed.add_all(
            [
                Department(
                    department_id="D001",
                    department_name="Public Works Department",
                    service_scope="District",
                    jurisdiction_type="District-wide",
                    jurisdiction_mapping="All talukas",
                    is_real_contact=False,
                ),
                Department(
                    department_id="D017",
                    department_name="District Women Support Cell",
                    service_scope="District",
                    jurisdiction_type="District-wide",
                    jurisdiction_mapping="All talukas",
                    is_real_contact=False,
                ),
            ]
        )
        seed.add_all(
            [
                GrievanceCategory(
                    category_id="C001",
                    category="Roads and Infrastructure",
                    subcategory="Potholes / damaged roads",
                    responsible_department_id="D001",
                    responsible_department="Public Works Department",
                    default_assignee="Duty Officer (Demo)",
                    sla_days=5,
                    sensitive=False,
                    identity_hiding=False,
                    default_priority="HIGH",
                    auto_resolution_allowed=True,
                    policy_note="Policy note",
                ),
                GrievanceCategory(
                    category_id="C017",
                    category="Women and Child Welfare",
                    subcategory="Women safety / harassment concern",
                    responsible_department_id="D017",
                    responsible_department="District Women Support Cell",
                    default_assignee="Duty Officer (Demo)",
                    sla_days=1,
                    sensitive=True,
                    identity_hiding=True,
                    default_priority="CRITICAL",
                    auto_resolution_allowed=False,
                    policy_note="Mandatory human review",
                ),
            ]
        )
        seed.add_all(
            [
                Profile(
                    id=ids["citizen_a"],
                    display_name="Citizen Alpha",
                    platform_role="CITIZEN",
                    preferred_language="mr",
                    taluka_name="Nanded",
                    is_active=True,
                    created_at=now,
                    updated_at=now,
                ),
                Profile(
                    id=ids["citizen_b"],
                    display_name="Citizen Beta",
                    platform_role="CITIZEN",
                    preferred_language="en",
                    taluka_name="Mukhed",
                    is_active=True,
                    created_at=now,
                    updated_at=now,
                ),
                Profile(
                    id=ids["citizen_incomplete"],
                    display_name=None,
                    platform_role="CITIZEN",
                    preferred_language="mr",
                    taluka_name=None,
                    is_active=True,
                    created_at=now,
                    updated_at=now,
                ),
                Profile(
                    id=ids["officer_d001"],
                    display_name="Officer One",
                    platform_role="STAFF",
                    preferred_language="en",
                    taluka_name=None,
                    is_active=True,
                    created_at=now,
                    updated_at=now,
                ),
                Profile(
                    id=ids["officer_d002"],
                    display_name="Officer Two",
                    platform_role="STAFF",
                    preferred_language="en",
                    taluka_name=None,
                    is_active=True,
                    created_at=now,
                    updated_at=now,
                ),
            ]
        )
        seed.add_all(
            [
                DepartmentMembership(
                    user_id=ids["officer_d001"],
                    department_id="D001",
                    department_role="OFFICER",
                    is_active=True,
                    created_at=now,
                    updated_at=now,
                ),
                DepartmentMembership(
                    user_id=ids["officer_d002"],
                    department_id="D017",
                    department_role="SUPERVISOR",
                    is_active=True,
                    created_at=now,
                    updated_at=now,
                ),
            ]
        )
        seed.commit()

    SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    def _repo_dep():
        session = SessionLocal()
        try:
            yield IdentityRepository(session)
        finally:
            session.close()

    def _read_dep():
        session = SessionLocal()
        try:
            yield session
        finally:
            session.close()

    def _write_dep():
        session = SessionLocal()
        try:
            yield session
        except BaseException:
            session.rollback()
            raise
        finally:
            session.close()

    prev = dict(app.dependency_overrides)
    app.dependency_overrides[auth_dependencies.get_jwt_verifier] = lambda: verifier
    app.dependency_overrides[auth_dependencies.get_identity_repository] = _repo_dep
    app.dependency_overrides[api_dependencies.get_reference_db] = _read_dep
    app.dependency_overrides[api_dependencies.get_writable_db] = _write_dep
    try:
        yield ids
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(prev)
        engine.dispose()


def _run_offline_checks(results: VerificationResults) -> None:
    results.record(
        "application_import",
        app is not None and Grievance.__tablename__ == "grievances",
    )
    results.record(
        "model_registration",
        Grievance.__table__.fullname == "app.grievances"
        and GrievanceEvent.__table__.fullname == "app.grievance_events"
        and inspect(Grievance).relationships["events"].lazy == "raise",
    )

    valid_mr = GrievanceCreateRequest(
        title="रस्त्यावर मोठे खड्डे",
        description="शाळेजवळील मुख्य रस्त्यावर मोठे खड्डे पडले आहेत. त्वरित दुरुस्ती करा.",
        category_id="C001",
        taluka_name="Nanded",
        original_language="mr",
        location_description="शाळेच्या मुख्य प्रवेशद्वाराजवळ",
    )
    rejected_extra = False
    try:
        GrievanceCreateRequest(
            title="Valid road complaint",
            description="Enough detail for grievance submission validation test.",
            category_id="C001",
            taluka_name="Nanded",
            original_language="en",
            department_id="D002",
        )
    except ValidationError:
        rejected_extra = True
    results.record(
        "schema_validation",
        valid_mr.original_language.value == "mr" and rejected_extra,
    )

    route_paths = set(app.openapi().get("paths", {}).keys())
    expected_routes = {
        "/api/v1/grievances",
        "/api/v1/grievances/me",
        "/api/v1/grievances/{grievance_id}",
        "/api/v1/grievances/{grievance_id}/timeline",
        "/api/v1/grievances/track/{tracking_number}",
        "/api/v1/staff/grievances",
        "/api/v1/staff/grievances/{grievance_id}",
    }
    results.record("api_routes_registered", expected_routes.issubset(route_paths))

    due = compute_sla_due_at(datetime(2026, 6, 1, 10, 0, 0, tzinfo=UTC), 5)
    at_boundary = compute_sla_metrics(
        status=GrievanceStatus.SUBMITTED.value,
        sla_due_at=due,
        now=due,
    )
    past_boundary = compute_sla_metrics(
        status=GrievanceStatus.SUBMITTED.value,
        sla_due_at=due,
        now=due + timedelta(seconds=1),
    )
    results.record(
        "sla_calculation_and_boundary",
        at_boundary == (False, 0) and past_boundary == (True, 0),
    )

    sub_map = {
        "citizen_a": uuid.uuid4(),
        "citizen_b": uuid.uuid4(),
        "citizen_incomplete": uuid.uuid4(),
        "officer_d001": uuid.uuid4(),
        "officer_d002": uuid.uuid4(),
    }
    verifier, _ = _make_signed_context(sub_map)
    with _sqlite_grievance_app_overrides(verifier) as ids:
        verifier, tokens = _make_signed_context(ids)
        app.dependency_overrides[auth_dependencies.get_jwt_verifier] = lambda: verifier
        client = TestClient(app)

        spec = client.get("/openapi.json").json()
        op_ok = (
            spec["paths"]["/api/v1/grievances"]["post"]["operationId"] == "createGrievance"
            and spec["paths"]["/api/v1/staff/grievances"]["get"]["operationId"] == "listStaffGrievances"
            and {"HTTPBearer": []} in spec["paths"]["/api/v1/grievances"]["post"]["security"]
        )
        results.record("openapi_contract", op_ok)

        unauth = client.post(
            "/api/v1/grievances",
            headers={"Idempotency-Key": str(uuid.uuid4())},
            json=valid_mr.model_dump(mode="json"),
        )
        results.record("authentication_enforced_401", unauth.status_code == 401)

        inc_resp = client.post(
            "/api/v1/grievances",
            headers={
                "Authorization": f"Bearer {tokens['citizen_incomplete']}",
                "Idempotency-Key": str(uuid.uuid4()),
            },
            json=valid_mr.model_dump(mode="json"),
        )
        results.record(
            "citizen_profile_completeness_guard",
            inc_resp.status_code == 409
            and inc_resp.json()["error"]["code"] == "PROFILE_INCOMPLETE",
        )

        idem_a = str(uuid.uuid4())
        c_headers_a = {
            "Authorization": f"Bearer {tokens['citizen_a']}",
            "Idempotency-Key": idem_a,
        }
        create_res = client.post(
            "/api/v1/grievances",
            headers=c_headers_a,
            json={
                "title": "CANARY_TITLE_Damaged road near school",
                "description": "CANARY_SECRET_DESC There are dangerous potholes near the entrance.",
                "category_id": "C001",
                "taluka_name": "Nanded",
                "original_language": "en",
                "location_description": "CANARY_LOC Near gate 2",
            },
        )
        replay_res = client.post(
            "/api/v1/grievances",
            headers=c_headers_a,
            json={
                "title": "CANARY_TITLE_Damaged road near school",
                "description": "CANARY_SECRET_DESC There are dangerous potholes near the entrance.",
                "category_id": "C001",
                "taluka_name": "Nanded",
                "original_language": "en",
                "location_description": "CANARY_LOC Near gate 2",
            },
        )
        conflict_res = client.post(
            "/api/v1/grievances",
            headers=c_headers_a,
            json={
                "title": "Different grievance title entirely",
                "description": "Different description body for conflict check.",
                "category_id": "C001",
                "taluka_name": "Nanded",
                "original_language": "en",
            },
        )
        results.record(
            "category_routing_and_priority",
            create_res.status_code == 201
            and create_res.json()["department_id"] == "D001"
            and create_res.json()["priority"] == GrievancePriority.HIGH.value
            and create_res.json()["status"] == GrievanceStatus.SUBMITTED.value,
        )
        results.record(
            "idempotency_and_conflict",
            replay_res.status_code == 200
            and replay_res.json()["grievance_id"] == create_res.json()["grievance_id"]
            and conflict_res.status_code == 409
            and conflict_res.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"
            and compute_request_fingerprint(valid_mr) == compute_request_fingerprint(valid_mr),
        )

        # Sensitive grievance submission and conservative staff masking
        sens_res = client.post(
            "/api/v1/grievances",
            headers={
                "Authorization": f"Bearer {tokens['citizen_a']}",
                "Idempotency-Key": str(uuid.uuid4()),
            },
            json={
                "title": "CANARY_SENSITIVE_TITLE Confidential",
                "description": "CANARY_SENSITIVE_DESCRIPTION Private details of harassment.",
                "category_id": "C017",
                "taluka_name": "Nanded",
                "original_language": "en",
                "location_description": "CANARY_SENSITIVE_LOC Home address",
            },
        )
        sens_id = sens_res.json()["grievance_id"]
        staff_d017_detail = client.get(
            f"/api/v1/staff/grievances/{sens_id}",
            headers={"Authorization": f"Bearer {tokens['officer_d002']}"},
        )
        results.record(
            "sensitive_grievance_protection",
            sens_res.status_code == 201
            and sens_res.json()["is_sensitive"] is True
            and sens_res.json()["identity_hiding"] is True
            and sens_res.json()["auto_resolution_allowed"] is False
            and staff_d017_detail.status_code == 200
            and staff_d017_detail.json()["content_redacted"] is True
            and staff_d017_detail.json()["title"] is None
            and staff_d017_detail.json()["description"] is None
            and staff_d017_detail.json()["location_description"] is None
            and "CANARY_SENSITIVE" not in staff_d017_detail.text,
        )

        # Citizen B isolation (404 + list empty) and D001 officer isolation from D017 grievance
        g1_id = create_res.json()["grievance_id"]
        b_detail = client.get(
            f"/api/v1/grievances/{g1_id}",
            headers={"Authorization": f"Bearer {tokens['citizen_b']}"},
        )
        b_list = client.get(
            "/api/v1/grievances/me",
            headers={"Authorization": f"Bearer {tokens['citizen_b']}"},
        )
        results.record(
            "citizen_ownership_isolation",
            b_detail.status_code == 404 and b_list.json()["total_items"] == 0,
        )

        d001_cross = client.get(
            f"/api/v1/staff/grievances/{sens_id}",
            headers={"Authorization": f"Bearer {tokens['officer_d001']}"},
        )
        d001_expand = client.get(
            "/api/v1/staff/grievances?department_id=D017",
            headers={"Authorization": f"Bearer {tokens['officer_d001']}"},
        )
        results.record(
            "department_scope_isolation",
            d001_cross.status_code == 404 and d001_expand.status_code == 403,
        )

        # Repr redaction & error sanitization
        detail_a = client.get(
            f"/api/v1/grievances/{g1_id}",
            headers={"Authorization": f"Bearer {tokens['citizen_a']}"},
        )
        parsed_c = CitizenGrievanceDetail.model_validate(detail_a.json())
        parsed_s = StaffGrievanceDetail.model_validate(staff_d017_detail.json())
        parsed_q = StaffGrievanceQueueItem.model_validate(
            client.get(
                "/api/v1/staff/grievances",
                headers={"Authorization": f"Bearer {tokens['officer_d002']}"},
            ).json()["items"][0]
        )
        bad_req = client.post(
            "/api/v1/grievances",
            headers={
                "Authorization": f"Bearer {tokens['citizen_a']}",
                "Idempotency-Key": str(uuid.uuid4()),
            },
            json={
                "title": "X",
                "description": "CANARY_REJECTED_SECRET_TEXT short",
                "category_id": "C001",
                "taluka_name": "Nanded",
                "original_language": "en",
            },
        )
        redacted_repr = repr(parsed_c) + repr(parsed_s) + repr(parsed_q) + repr(valid_mr)
        results.record(
            "credential_and_content_redaction",
            "CANARY_" not in redacted_repr
            and "CANARY_REJECTED_SECRET_TEXT" not in bad_req.text,
        )


def _verify_schema_constraints_and_fks(conn) -> tuple[bool, str | None]:
    tbl_rows = conn.execute(
        text(
            """
            SELECT c.relname, c.oid, c.relkind
            FROM pg_catalog.pg_class AS c
            JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
            WHERE n.nspname = 'app'
              AND c.relname IN ('grievances', 'grievance_events')
            """
        )
    ).fetchall()
    tbl_map = {r.relname: r for r in tbl_rows}
    missing_tables = [
        f"app.{t}"
        for t in ("grievances", "grievance_events")
        if t not in tbl_map or tbl_map[t].relkind != "r"
    ]
    if missing_tables:
        return False, f"Missing or non-table grievance relations: {','.join(missing_tables)}"

    # Exact column contract validation (type, modifier/length, nullability, generated, defaults)
    col_rows = conn.execute(
        text(
            """
            SELECT c.relname AS table_name,
                   a.attname AS col_name,
                   pg_catalog.format_type(a.atttypid, a.atttypmod) AS formatted_type,
                   a.attnotnull AS not_null,
                   a.attgenerated AS generated_kind,
                   pg_catalog.pg_get_expr(ad.adbin, ad.adrelid) AS default_expr
            FROM pg_catalog.pg_attribute AS a
            JOIN pg_catalog.pg_class AS c ON c.oid = a.attrelid
            JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
            LEFT JOIN pg_catalog.pg_attrdef AS ad
              ON ad.adrelid = a.attrelid AND ad.adnum = a.attnum
            WHERE n.nspname = 'app'
              AND c.relname IN ('grievances', 'grievance_events')
              AND a.attnum > 0
              AND NOT a.attisdropped
            """
        )
    ).fetchall()
    col_map = {(r.table_name, r.col_name): r for r in col_rows}

    expected_columns: tuple[tuple[str, str, str, bool, str | None], ...] = (
        ("grievances", "id", "uuid", True, "gen_random_uuid"),
        ("grievances", "tracking_number", "text", True, None),
        ("grievances", "citizen_id", "uuid", True, None),
        ("grievances", "title", "character varying(200)", True, None),
        ("grievances", "description", "text", True, None),
        ("grievances", "original_language", "text", True, None),
        ("grievances", "category_id", "text", True, None),
        ("grievances", "department_id", "text", True, None),
        ("grievances", "taluka_name", "text", True, None),
        ("grievances", "location_description", "character varying(500)", False, None),
        ("grievances", "status", "text", True, "submitted_default"),
        ("grievances", "priority", "text", True, None),
        ("grievances", "sla_days", "integer", True, None),
        ("grievances", "sla_due_at", "timestamp with time zone", True, None),
        ("grievances", "is_sensitive", "boolean", True, None),
        ("grievances", "identity_hiding", "boolean", True, None),
        ("grievances", "auto_resolution_allowed", "boolean", True, None),
        ("grievances", "submission_channel", "text", True, "web_default"),
        ("grievances", "idempotency_key", "uuid", False, None),
        ("grievances", "request_fingerprint", "text", False, None),
        ("grievances", "submitted_at", "timestamp with time zone", True, "now_default"),
        ("grievances", "created_at", "timestamp with time zone", True, "now_default"),
        ("grievances", "updated_at", "timestamp with time zone", True, "now_default"),
        ("grievances", "version", "integer", True, "one_default"),
        ("grievance_events", "id", "uuid", True, "gen_random_uuid"),
        ("grievance_events", "grievance_id", "uuid", True, None),
        ("grievance_events", "event_type", "text", True, None),
        ("grievance_events", "previous_status", "text", False, None),
        ("grievance_events", "new_status", "text", True, None),
        ("grievance_events", "actor_type", "text", True, None),
        ("grievance_events", "actor_user_id", "uuid", False, None),
        ("grievance_events", "occurred_at", "timestamp with time zone", True, "now_default"),
        ("grievance_events", "event_sequence", "integer", True, None),
        ("grievance_events", "citizen_visible", "boolean", True, "false_default"),
        ("grievance_events", "metadata", "jsonb", True, "empty_jsonb_default"),
    )
    bad_cols: list[str] = []
    for tbl, cname, exp_type, exp_notnull, exp_def_kind in expected_columns:
        row = col_map.get((tbl, cname))
        if (
            row is None
            or row.formatted_type != exp_type
            or bool(row.not_null) != exp_notnull
            or (row.generated_kind or "") != ""
        ):
            bad_cols.append(f"{tbl}.{cname}")
            continue
        expr = (row.default_expr or "").strip()
        if exp_def_kind is None and expr != "":
            bad_cols.append(f"{tbl}.{cname}(unexpected_default)")
        elif exp_def_kind == "gen_random_uuid" and expr not in {"gen_random_uuid()", "pg_catalog.gen_random_uuid()"}:
            bad_cols.append(f"{tbl}.{cname}(default)")
        elif exp_def_kind == "now_default" and expr not in {"now()", "pg_catalog.now()"}:
            bad_cols.append(f"{tbl}.{cname}(default)")
        elif exp_def_kind == "submitted_default" and expr.replace("::text", "") != "'SUBMITTED'":
            bad_cols.append(f"{tbl}.{cname}(default)")
        elif exp_def_kind == "web_default" and expr.replace("::text", "") != "'WEB'":
            bad_cols.append(f"{tbl}.{cname}(default)")
        elif exp_def_kind == "one_default" and expr != "1":
            bad_cols.append(f"{tbl}.{cname}(default)")
        elif exp_def_kind == "false_default" and expr != "false":
            bad_cols.append(f"{tbl}.{cname}(default)")
        elif exp_def_kind == "empty_jsonb_default" and expr.replace(" ", "") not in {"'{}'::jsonb", "'{}'"}:
            bad_cols.append(f"{tbl}.{cname}(default)")

    # Primary key validation via conkey
    pk_rows = conn.execute(
        text(
            """
            SELECT c.relname AS table_name, con.convalidated,
                   ARRAY(
                       SELECT a.attname::text FROM unnest(con.conkey) WITH ORDINALITY k(attnum, ord)
                       JOIN pg_catalog.pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.attnum
                       ORDER BY k.ord
                   ) AS cols
            FROM pg_catalog.pg_constraint AS con
            JOIN pg_catalog.pg_class AS c ON c.oid = con.conrelid
            JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
            WHERE n.nspname = 'app'
              AND c.relname IN ('grievances', 'grievance_events')
              AND con.contype = 'p'
            """
        )
    ).fetchall()
    pk_map = {r.table_name: (bool(r.convalidated), list(r.cols or ())) for r in pk_rows}
    bad_pks = [
        t for t in ("grievances", "grievance_events")
        if pk_map.get(t) != (True, ["id"])
    ]

    # Foreign key validation via conkey, confkey, target relation, delete/update behavior
    fk_rows = conn.execute(
        text(
            """
            SELECT c.relname AS table_name, con.conname, con.convalidated,
                   con.condeferrable, con.confdeltype, con.confupdtype,
                   ref_n.nspname || '.' || ref_c.relname AS target_table,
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
            FROM pg_catalog.pg_constraint AS con
            JOIN pg_catalog.pg_class AS c ON c.oid = con.conrelid
            JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
            JOIN pg_catalog.pg_class AS ref_c ON ref_c.oid = con.confrelid
            JOIN pg_catalog.pg_namespace AS ref_n ON ref_n.oid = ref_c.relnamespace
            WHERE n.nspname = 'app'
              AND c.relname IN ('grievances', 'grievance_events')
              AND con.contype = 'f'
            """
        )
    ).fetchall()
    expected_fks = {
        "grievances_citizen_id_fkey": ("grievances", ["citizen_id"], "app.profiles", ["id"]),
        "grievances_category_id_fkey": ("grievances", ["category_id"], "app.grievance_category_master", ["category_id"]),
        "grievances_department_id_fkey": ("grievances", ["department_id"], "app.department_directory", ["department_id"]),
        "grievances_taluka_name_fkey": ("grievances", ["taluka_name"], "app.talukas", ["name"]),
        "grievance_events_grievance_id_fkey": ("grievance_events", ["grievance_id"], "app.grievances", ["id"]),
        "grievance_events_actor_user_id_fkey": ("grievance_events", ["actor_user_id"], "app.profiles", ["id"]),
    }
    by_fk = {row.conname: row for row in fk_rows}
    bad_fks = [
        name
        for name, (src_tbl, src_cols, dst_tbl, dst_cols) in expected_fks.items()
        if name not in by_fk
        or by_fk[name].table_name != src_tbl
        or not by_fk[name].convalidated
        or bool(by_fk[name].condeferrable)
        or by_fk[name].confdeltype != "r"
        or by_fk[name].confupdtype != "a"
        or by_fk[name].target_table != dst_tbl
        or list(by_fk[name].src_cols or ()) != src_cols
        or list(by_fk[name].dst_cols or ()) != dst_cols
    ]

    # Unique constraint validation via conkey columns
    uq_rows = conn.execute(
        text(
            """
            SELECT c.relname AS table_name, con.conname, con.convalidated,
                   ARRAY(
                       SELECT a.attname::text FROM unnest(con.conkey) WITH ORDINALITY k(attnum, ord)
                       JOIN pg_catalog.pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.attnum
                       ORDER BY k.ord
                   ) AS cols
            FROM pg_catalog.pg_constraint AS con
            JOIN pg_catalog.pg_class AS c ON c.oid = con.conrelid
            JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
            WHERE n.nspname = 'app'
              AND c.relname IN ('grievances', 'grievance_events')
              AND con.contype = 'u'
            """
        )
    ).fetchall()
    by_uq = {r.conname: r for r in uq_rows}
    expected_uniques = {
        "grievances_tracking_number_key": ("grievances", ["tracking_number"]),
        "grievances_citizen_idempotency_key": ("grievances", ["citizen_id", "idempotency_key"]),
        "grievance_events_grievance_sequence_key": ("grievance_events", ["grievance_id", "event_sequence"]),
    }
    bad_uniques = sorted(
        name
        for name, (tbl, cols) in expected_uniques.items()
        if name not in by_uq
        or not by_uq[name].convalidated
        or by_uq[name].table_name != tbl
        or list(by_uq[name].cols or ()) != cols
    )

    # Semantic CHECK constraint validation (reject CHECK (true), OR TRUE, extra enums, weak SLA)
    chk_rows = conn.execute(
        text(
            """
            SELECT c.relname AS table_name, con.conname, con.convalidated,
                   pg_catalog.pg_get_expr(con.conbin, con.conrelid) AS expr
            FROM pg_catalog.pg_constraint AS con
            JOIN pg_catalog.pg_class AS c ON c.oid = con.conrelid
            JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
            WHERE n.nspname = 'app'
              AND c.relname IN ('grievances', 'grievance_events')
              AND con.contype = 'c'
            """
        )
    ).fetchall()
    by_chk = {(r.table_name, r.conname): r for r in chk_rows}
    _strip_outer = _strip_outer_parens

    def _has_bypass(expr: str) -> bool:
        return bool(re.search(r"(?:^|\W)or\s+true\b", expr, re.IGNORECASE)) or expr.strip().lower() in {"true", "(true)"}

    enum_checks: dict[tuple[str, str], tuple[str, set[str], bool]] = {
        ("grievances", "grievances_original_language_check"): ("original_language", {"mr", "hi", "en"}, False),
        ("grievances", "grievances_status_check"): ("status", {"SUBMITTED", "ASSIGNED", "IN_PROGRESS", "RESOLVED", "CLOSED", "REOPENED"}, False),
        ("grievances", "grievances_priority_check"): ("priority", {"LOW", "MEDIUM", "HIGH", "CRITICAL"}, False),
        ("grievance_events", "grievance_events_event_type_check"): ("event_type", {"SUBMITTED", "ROUTED", "ASSIGNED", "IN_PROGRESS", "RESOLVED", "CLOSED", "REOPENED"}, False),
        ("grievance_events", "grievance_events_previous_status_check"): ("previous_status", {"SUBMITTED", "ASSIGNED", "IN_PROGRESS", "RESOLVED", "CLOSED", "REOPENED"}, True),
        ("grievance_events", "grievance_events_new_status_check"): ("new_status", {"SUBMITTED", "ASSIGNED", "IN_PROGRESS", "RESOLVED", "CLOSED", "REOPENED"}, False),
        ("grievance_events", "grievance_events_actor_type_check"): ("actor_type", {"CITIZEN", "STAFF", "ADMIN", "SYSTEM"}, False),
    }
    bad_checks: list[str] = []
    for key, (col, allowed, allow_null) in enum_checks.items():
        row = by_chk.get(key)
        if row is None or not row.convalidated or not row.expr or _has_bypass(row.expr):
            bad_checks.append(key[1])
            continue
        expr = _strip_outer(row.expr)
        if allow_null:
            m = re.match(
                rf"^(?:\(\s*{re.escape(col)} IS NULL\s*\)|{re.escape(col)} IS NULL)\s+OR\s+(?P<rest>.+)$",
                expr,
            )
            if m is None:
                bad_checks.append(key[1])
                continue
            expr = m.group("rest").strip()
            expr = _strip_outer(expr)
        if not _matches_allowed_values(expr, col, allowed):
            bad_checks.append(key[1])

    canonical_text_checks: dict[tuple[str, str], frozenset[str]] = {
        ("grievances", "grievances_title_check"): frozenset(
            {
                "((char_length(btrim((title)::text)) >= 5) AND (char_length(btrim((title)::text)) <= 200)) AND ((title)::text = btrim((title)::text))",
                "(((char_length(btrim((title)::text)) >= 5) AND (char_length(btrim((title)::text)) <= 200)) AND ((title)::text = btrim((title)::text)))",
                "(char_length(btrim((title)::text)) >= 5) AND (char_length(btrim((title)::text)) <= 200) AND ((title)::text = btrim((title)::text))",
                "((char_length(btrim((title)::text)) >= 5) AND (char_length(btrim((title)::text)) <= 200) AND ((title)::text = btrim((title)::text)))",
            }
        ),
        ("grievances", "grievances_description_check"): frozenset(
            {
                "((char_length(btrim(description)) >= 10) AND (char_length(btrim(description)) <= 5000)) AND (description = btrim(description))",
                "(((char_length(btrim(description)) >= 10) AND (char_length(btrim(description)) <= 5000)) AND (description = btrim(description)))",
                "(char_length(btrim(description)) >= 10) AND (char_length(btrim(description)) <= 5000) AND (description = btrim(description))",
                "((char_length(btrim(description)) >= 10) AND (char_length(btrim(description)) <= 5000) AND (description = btrim(description)))",
            }
        ),
        ("grievances", "grievances_location_description_check"): frozenset(
            {
                "(location_description IS NULL) OR (((char_length(btrim((location_description)::text)) >= 1) AND (char_length(btrim((location_description)::text)) <= 500)) AND ((location_description)::text = btrim((location_description)::text)))",
                "((location_description IS NULL) OR (((char_length(btrim((location_description)::text)) >= 1) AND (char_length(btrim((location_description)::text)) <= 500)) AND ((location_description)::text = btrim((location_description)::text))))",
                "location_description IS NULL OR (((char_length(btrim((location_description)::text)) >= 1) AND (char_length(btrim((location_description)::text)) <= 500)) AND ((location_description)::text = btrim((location_description)::text)))",
                "(location_description IS NULL) OR ((char_length(btrim((location_description)::text)) >= 1) AND (char_length(btrim((location_description)::text)) <= 500) AND ((location_description)::text = btrim((location_description)::text)))",
                "((location_description IS NULL) OR ((char_length(btrim((location_description)::text)) >= 1) AND (char_length(btrim((location_description)::text)) <= 500) AND ((location_description)::text = btrim((location_description)::text))))",
                "location_description IS NULL OR ((char_length(btrim((location_description)::text)) >= 1) AND (char_length(btrim((location_description)::text)) <= 500) AND ((location_description)::text = btrim((location_description)::text)))",
            }
        ),
    }
    for key, allowed_exprs in canonical_text_checks.items():
        row = by_chk.get(key)
        if row is None or not row.convalidated or not row.expr or _has_bypass(row.expr):
            bad_checks.append(key[1])
            continue
        expr = _strip_outer(row.expr)
        if expr not in allowed_exprs:
            bad_checks.append(key[1])

    regex_checks: dict[tuple[str, str], str] = {
        ("grievances", "grievances_tracking_number_format_check"): r"tracking_number ~ '\^NYAY-\[0-9\]\{4\}-\[A-Z0-9\]\{12\}\$'::text",
        ("grievances", "grievances_sla_days_check"): r"sla_days > 0",
        ("grievances", "grievances_sla_due_exact_check"): r"(?:pg_catalog\.)?isfinite\(submitted_at\) AND (?:pg_catalog\.)?isfinite\(sla_due_at\) AND \(?sla_days > 0\)? AND \(?sla_due_at = \(submitted_at \+ \(\(sla_days\)::double precision \* '24:00:00'::interval\)\)\)?",
        ("grievances", "grievances_sensitive_auto_resolution_check"): r"NOT \(\(is_sensitive OR identity_hiding\) AND auto_resolution_allowed\)",
        ("grievances", "grievances_submission_channel_check"): r"(submission_channel = 'WEB'::text|submission_channel = ANY \(ARRAY\['WEB'::text\]\))",
        ("grievances", "grievances_idempotency_pair_check"): r"\(?\(?idempotency_key IS NULL\)? = \(?request_fingerprint IS NULL\)?\)? AND \(?\(?request_fingerprint IS NULL\)? OR \(?request_fingerprint ~ '\^\[0-9a-f\]\{64\}\$'::text\)?\)?",
        ("grievances", "grievances_version_check"): r"version >= 1",
        ("grievance_events", "grievance_events_sequence_check"): r"event_sequence >= 1",
        ("grievance_events", "grievance_events_metadata_object_check"): r"(?:pg_catalog\.)?jsonb_typeof\(metadata\) = 'object'::text",
        ("grievance_events", "grievance_events_metadata_contract_check"): r"app\.is_valid_grievance_event_metadata\(event_type, metadata\)",
    }
    for key, pattern in regex_checks.items():
        row = by_chk.get(key)
        if row is None or not row.convalidated or not row.expr or _has_bypass(row.expr):
            bad_checks.append(key[1])
            continue
        expr = _strip_outer(row.expr)
        if re.fullmatch(pattern, expr) is None:
            bad_checks.append(key[1])

    issues = []
    if bad_cols:
        issues.append(f"invalid_columns={','.join(sorted(bad_cols))}")
    if bad_pks:
        issues.append(f"invalid_pks={','.join(sorted(bad_pks))}")
    if bad_fks:
        issues.append(f"invalid_fks={','.join(sorted(bad_fks))}")
    if bad_uniques:
        issues.append(f"invalid_uniques={','.join(bad_uniques)}")
    if bad_checks:
        issues.append(f"invalid_checks={','.join(sorted(bad_checks))}")
    if issues:
        return False, "; ".join(issues)
    return True, None


def _verify_indexes_and_triggers(conn) -> tuple[bool, str | None]:
    idx_rows = conn.execute(
        text(
            """
            SELECT c.relname AS table_name,
                   ic.relname AS index_name,
                   am.amname AS am_name,
                   idx.indisunique,
                   idx.indisprimary,
                   idx.indnkeyatts,
                   idx.indisvalid,
                   idx.indisready,
                   ARRAY(
                       SELECT a.attname::text
                       FROM unnest(idx.indkey::smallint[]) WITH ORDINALITY k(attnum, ord)
                       JOIN pg_catalog.pg_attribute a ON a.attrelid = idx.indrelid AND a.attnum = k.attnum
                       ORDER BY k.ord
                   ) AS key_cols,
                   ARRAY(
                       SELECT CASE WHEN (opt & 1) <> 0 THEN 'DESC' ELSE 'ASC' END
                       FROM unnest(idx.indoption::smallint[]) WITH ORDINALITY o(opt, ord)
                       ORDER BY o.ord
                   ) AS key_dirs,
                   pg_catalog.pg_get_expr(idx.indpred, idx.indrelid) AS pred_expr
            FROM pg_catalog.pg_index AS idx
            JOIN pg_catalog.pg_class AS c ON c.oid = idx.indrelid
            JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
            JOIN pg_catalog.pg_class AS ic ON ic.oid = idx.indexrelid
            JOIN pg_catalog.pg_am AS am ON am.oid = ic.relam
            WHERE n.nspname = 'app'
              AND c.relname IN ('grievances', 'grievance_events')
            """
        )
    ).fetchall()
    idx_map = {row.index_name: row for row in idx_rows}
    expected_indexes = {
        "grievances_pkey": ("grievances", ["id"], ["ASC"], None, True, True),
        "grievances_tracking_number_key": ("grievances", ["tracking_number"], ["ASC"], None, True, False),
        "grievances_citizen_idempotency_key": ("grievances", ["citizen_id", "idempotency_key"], ["ASC", "ASC"], None, True, False),
        "grievances_citizen_submitted_idx": ("grievances", ["citizen_id", "submitted_at", "id"], ["ASC", "DESC", "DESC"], None, False, False),
        "grievances_department_status_submitted_idx": ("grievances", ["department_id", "status", "submitted_at", "id"], ["ASC", "ASC", "DESC", "DESC"], None, False, False),
        "grievances_department_sla_due_idx": ("grievances", ["department_id", "sla_due_at", "id"], ["ASC", "ASC", "ASC"], "status <> ALL (ARRAY['RESOLVED'::text, 'CLOSED'::text])", False, False),
        "grievance_events_pkey": ("grievance_events", ["id"], ["ASC"], None, True, True),
        "grievance_events_grievance_sequence_key": ("grievance_events", ["grievance_id", "event_sequence"], ["ASC", "ASC"], None, True, False),
        "grievance_events_citizen_timeline_idx": ("grievance_events", ["grievance_id", "event_sequence"], ["ASC", "ASC"], "citizen_visible IS TRUE", False, False),
    }
    bad_indexes: list[str] = []
    for name, (tbl, cols, dirs, pred, is_uq, is_pk) in sorted(expected_indexes.items()):
        r = idx_map.get(name)
        if r is None:
            bad_indexes.append(name)
            continue
        pred_ok = (r.pred_expr is None) if pred is None else (_strip_outer_parens(r.pred_expr) == pred)
        if (
            r.table_name != tbl
            or r.am_name != "btree"
            or not bool(r.indisvalid)
            or not bool(r.indisready)
            or int(r.indnkeyatts) != len(cols)
            or bool(r.indisunique) != is_uq
            or bool(r.indisprimary) != is_pk
            or list(r.key_cols or ()) != cols
            or list(r.key_dirs or ()) != dirs
            or not pred_ok
        ):
            bad_indexes.append(name)

    trig_rows = conn.execute(
        text(
            """
            SELECT cls.relname AS table_name, t.tgname AS trigger_name,
                   t.tgenabled AS enabled, t.tgtype AS tgtype,
                   pg_catalog.cardinality(t.tgattr) AS tgattr_count,
                   t.tgqual, t.tgargs,
                   p.proname AS fn_name, pn.nspname AS fn_schema
            FROM pg_catalog.pg_trigger AS t
            JOIN pg_catalog.pg_class AS cls ON cls.oid = t.tgrelid
            JOIN pg_catalog.pg_namespace AS n ON n.oid = cls.relnamespace
            JOIN pg_catalog.pg_proc AS p ON p.oid = t.tgfoid
            JOIN pg_catalog.pg_namespace AS pn ON pn.oid = p.pronamespace
            WHERE NOT t.tgisinternal
              AND n.nspname = 'app'
              AND cls.relname IN ('grievances', 'grievance_events')
            """
        )
    ).fetchall()
    by_trig = {(r.table_name, r.trigger_name): r for r in trig_rows}
    expected_triggers = {
        ("grievances", "grievances_set_updated_at"): ("set_grievance_updated_at", 2 + 16 + 1),
        ("grievances", "grievances_protect_immutable_fields"): ("protect_grievance_immutability", 2 + 16 + 1),
        ("grievance_events", "grievance_events_append_only_row_guard"): ("prevent_grievance_event_mutation", 2 + 8 + 16 + 1),
        ("grievance_events", "grievance_events_append_only_truncate_guard"): ("prevent_grievance_event_mutation", 2 + 32),
    }
    bad_triggers = []
    for key, (fn_name, exp_tgtype) in expected_triggers.items():
        row = by_trig.get(key)
        if (
            row is None
            or row.enabled not in {"O", "A"}
            or int(row.tgtype) != exp_tgtype
            or int(row.tgattr_count or 0) != 0
            or row.tgqual is not None
            or bool(row.tgargs)
            or row.fn_schema != "app"
            or row.fn_name != fn_name
        ):
            bad_triggers.append(f"{key[0]}.{key[1]}")

    fn_rows = conn.execute(
        text(
            """
            SELECT p.oid, p.proname, p.prosecdef, p.pronargs, p.proconfig, p.provolatile,
                   rt.typname AS return_type, l.lanname, (p.proacl IS NOT NULL) AS has_acl,
                   EXISTS (
                       SELECT 1 FROM pg_catalog.aclexplode(COALESCE(p.proacl, ARRAY[]::aclitem[])) ax
                       WHERE ax.grantee = 0 AND ax.privilege_type = 'EXECUTE'
                   ) AS public_exec,
                   EXISTS (
                       SELECT 1 FROM pg_catalog.pg_roles pr
                       WHERE pr.rolname IN ('anon', 'authenticated')
                         AND pg_catalog.has_function_privilege(pr.rolname, p.oid, 'EXECUTE')
                   ) AS client_exec
            FROM pg_catalog.pg_proc p
            JOIN pg_catalog.pg_namespace pn ON pn.oid = p.pronamespace
            JOIN pg_catalog.pg_type rt ON rt.oid = p.prorettype
            JOIN pg_catalog.pg_language l ON l.oid = p.prolang
            WHERE pn.nspname = 'app'
              AND p.proname IN (
                  'set_grievance_updated_at',
                  'protect_grievance_immutability',
                  'prevent_grievance_event_mutation',
                  'is_valid_grievance_event_metadata'
              )
            """
        )
    ).fetchall()
    by_fn = {r.proname: r for r in fn_rows}
    expected_fns = {
        "set_grievance_updated_at": (0, "trigger", None),
        "protect_grievance_immutability": (0, "trigger", None),
        "prevent_grievance_event_mutation": (0, "trigger", None),
        "is_valid_grievance_event_metadata": (2, "bool", "i"),
    }
    bad_fns = []
    for name, (exp_nargs, exp_ret, exp_vol) in expected_fns.items():
        r = by_fn.get(name)
        cfg = [str(v).replace(" ", "") for v in (r.proconfig or ())] if r else []
        if (
            r is None
            or bool(r.prosecdef)
            or int(r.pronargs) != exp_nargs
            or r.return_type != exp_ret
            or (exp_vol is not None and r.provolatile != exp_vol)
            or r.lanname != "plpgsql"
            or cfg != ['search_path=""']
            or not bool(r.has_acl)
            or bool(r.public_exec)
            or bool(r.client_exec)
        ):
            bad_fns.append(name)

    issues = []
    if bad_indexes:
        issues.append(f"invalid_indexes={','.join(bad_indexes)}")
    if bad_triggers:
        issues.append(f"invalid_triggers={','.join(sorted(bad_triggers))}")
    if bad_fns:
        issues.append(f"invalid_functions={','.join(sorted(bad_fns))}")
    if issues:
        return False, "; ".join(issues)
    return True, None


def _verify_rls_and_privileges(conn) -> tuple[bool, str | None]:
    rls_rows = conn.execute(
        text(
            """
            SELECT c.relname, c.relrowsecurity
            FROM pg_catalog.pg_class c
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'app'
              AND c.relname IN ('grievances', 'grievance_events')
            """
        )
    ).fetchall()
    rls_map = {r.relname: bool(r.relrowsecurity) for r in rls_rows}
    rls_disabled = [
        f"app.{t}" for t in ("grievance_events", "grievances") if rls_map.get(t) is not True
    ]

    unexpected_policies = [
        f"app.{r.tablename}:{r.policyname}"
        for r in conn.execute(
            text(
                """
                SELECT tablename, policyname
                FROM pg_catalog.pg_policies
                WHERE schemaname = 'app'
                  AND tablename IN ('grievances', 'grievance_events')
                ORDER BY tablename, policyname
                """
            )
        ).fetchall()
    ]

    roles = set(
        conn.execute(
            text("SELECT rolname FROM pg_catalog.pg_roles WHERE rolname IN ('anon', 'authenticated')")
        ).scalars().all()
    )
    missing_roles = sorted({"anon", "authenticated"} - roles)

    exposed_table = [
        f"{r.role_name}:{r.table_name}:{r.priv_name}"
        for r in conn.execute(
            text(
                """
                SELECT pr.rolname AS role_name, tt.table_name, p.priv_name
                FROM pg_catalog.pg_roles pr
                CROSS JOIN (VALUES ('app.grievances'), ('app.grievance_events')) AS tt(table_name)
                CROSS JOIN (
                    VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('DELETE'),
                           ('TRUNCATE'), ('REFERENCES'), ('TRIGGER')
                ) AS p(priv_name)
                WHERE pr.rolname IN ('anon', 'authenticated')
                  AND pg_catalog.to_regclass(tt.table_name) IS NOT NULL
                  AND pg_catalog.has_table_privilege(pr.rolname, tt.table_name, p.priv_name)
                ORDER BY pr.rolname, tt.table_name, p.priv_name
                """
            )
        ).fetchall()
    ]
    if int(conn.execute(text("SELECT pg_catalog.current_setting('server_version_num')::integer")).scalar_one()) >= 170000:
        for row in conn.execute(
            text(
                """
                SELECT pr.rolname AS role_name, tt.table_name
                FROM pg_catalog.pg_roles pr
                CROSS JOIN (VALUES ('app.grievances'), ('app.grievance_events')) AS tt(table_name)
                WHERE pr.rolname IN ('anon', 'authenticated')
                  AND pg_catalog.to_regclass(tt.table_name) IS NOT NULL
                  AND pg_catalog.has_table_privilege(pr.rolname, tt.table_name, 'MAINTAIN')
                ORDER BY pr.rolname, tt.table_name
                """
            )
        ).fetchall():
            exposed_table.append(f"{row.role_name}:{row.table_name}:MAINTAIN")

    exposed_col = [
        f"{r.role_name}:{r.table_name}:{r.priv_name}"
        for r in conn.execute(
            text(
                """
                SELECT pr.rolname AS role_name, tt.table_name, p.priv_name
                FROM pg_catalog.pg_roles pr
                CROSS JOIN (VALUES ('app.grievances'), ('app.grievance_events')) AS tt(table_name)
                CROSS JOIN (VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('REFERENCES')) AS p(priv_name)
                WHERE pr.rolname IN ('anon', 'authenticated')
                  AND pg_catalog.to_regclass(tt.table_name) IS NOT NULL
                  AND pg_catalog.has_any_column_privilege(pr.rolname, tt.table_name, p.priv_name)
                ORDER BY pr.rolname, tt.table_name, p.priv_name
                """
            )
        ).fetchall()
    ]
    exposed_public = [
        f"PUBLIC:{r.scope}:app.{r.table_name}:{r.privilege_type}"
        for r in conn.execute(
            text(
                """
                SELECT 'table' AS scope, table_name, privilege_type
                FROM information_schema.role_table_grants
                WHERE table_schema = 'app'
                  AND table_name IN ('grievances', 'grievance_events')
                  AND grantee = 'PUBLIC'
                UNION ALL
                SELECT 'column' AS scope, table_name, privilege_type
                FROM information_schema.role_column_grants
                WHERE table_schema = 'app'
                  AND table_name IN ('grievances', 'grievance_events')
                  AND grantee = 'PUBLIC'
                """
            )
        ).fetchall()
    ]

    issues = []
    if rls_disabled:
        issues.append(f"rls_disabled={','.join(rls_disabled)}")
    if unexpected_policies:
        issues.append(f"unexpected_policies={','.join(unexpected_policies)}")
    if missing_roles:
        issues.append(f"missing_roles={','.join(missing_roles)}")
    if exposed_table:
        issues.append(f"exposed_table_privileges={','.join(exposed_table)}")
    if exposed_col:
        issues.append(f"exposed_column_privileges={','.join(exposed_col)}")
    if exposed_public:
        issues.append(f"exposed_public_grants={','.join(exposed_public)}")
    if issues:
        return False, "; ".join(issues)
    return True, None


def _verify_grievance_data_integrity(conn) -> tuple[bool, str | None]:
    row = conn.execute(
        text(
            """
            SELECT
                (SELECT count(*) FROM app.grievances AS g LEFT JOIN app.profiles AS p ON p.id = g.citizen_id WHERE p.id IS NULL) AS missing_citizens,
                (SELECT count(*) FROM app.grievance_events AS e LEFT JOIN app.grievances AS g ON g.id = e.grievance_id WHERE g.id IS NULL) AS orphan_events,
                (
                    SELECT count(*) FROM app.grievances AS g
                    WHERE NOT EXISTS (
                        SELECT 1 FROM app.grievance_events AS e
                        WHERE e.grievance_id = g.id
                          AND e.event_sequence = 1
                          AND e.event_type = 'SUBMITTED'
                    )
                ) AS missing_initial_events,
                (
                    SELECT count(*) FROM app.grievances
                    WHERE NOT pg_catalog.isfinite(submitted_at)
                       OR NOT pg_catalog.isfinite(sla_due_at)
                       OR sla_days <= 0
                       OR sla_due_at <> submitted_at + (sla_days * interval '24 hours')
                ) AS invalid_sla_rows,
                (SELECT count(*) FROM app.grievances WHERE (is_sensitive OR identity_hiding) AND auto_resolution_allowed) AS policy_violations,
                (
                    SELECT count(*) FROM app.grievance_events
                    WHERE event_sequence < 1
                       OR pg_catalog.jsonb_typeof(metadata) <> 'object'
                       OR NOT app.is_valid_grievance_event_metadata(event_type, metadata)
                ) AS invalid_event_rows,
                (
                    SELECT count(*) FROM (
                        SELECT tracking_number FROM app.grievances GROUP BY tracking_number HAVING count(*) > 1
                    ) d
                ) AS duplicate_tracking_numbers,
                (
                    SELECT count(*) FROM (
                        SELECT citizen_id, idempotency_key FROM app.grievances
                        WHERE idempotency_key IS NOT NULL
                        GROUP BY citizen_id, idempotency_key HAVING count(*) > 1
                    ) d
                ) AS duplicate_idempotency_keys,
                (
                    SELECT count(*) FROM app.grievances
                    WHERE (idempotency_key IS NULL) <> (request_fingerprint IS NULL)
                ) AS unpaired_idempotency_rows,
                (
                    SELECT count(*) FROM (
                        SELECT grievance_id, event_sequence FROM app.grievance_events
                        GROUP BY grievance_id, event_sequence HAVING count(*) > 1
                    ) d
                ) AS duplicate_event_sequences
            """
        )
    ).mappings().one()
    bad = [f"{k}={int(v)}" for k, v in row.items() if int(v) > 0]
    if bad:
        return False, f"Grievance integrity violations: {', '.join(bad)}"
    return True, None


def _run_docker_checks(results: VerificationResults) -> None:
    from backend.tests.grievance_db_support import (
        capture_grievance_db_fingerprint,
        cleanup_isolated_grievance_database,
        provision_isolated_grievance_database,
        validate_disposable_grievance_bootstrap,
    )

    bootstrap = validate_disposable_grievance_bootstrap()
    before_parent = capture_grievance_db_fingerprint(bootstrap.engine)
    results.record("docker_disposable_db_validated", True)
    isolated = None
    cleaned = False
    try:
        isolated = provision_isolated_grievance_database(bootstrap, apply_migration_006=True)
        citizen_a = uuid.uuid4()
        citizen_b = uuid.uuid4()
        officer_d001 = uuid.uuid4()
        supervisor_d017 = uuid.uuid4()

        with isolated.engine.begin() as conn:
            for uid, email in (
                (citizen_a, "g_cit_a@example.invalid"),
                (citizen_b, "g_cit_b@example.invalid"),
                (officer_d001, "g_off_1@example.invalid"),
                (supervisor_d017, "g_sup_17@example.invalid"),
            ):
                conn.execute(
                    text("INSERT INTO auth.users(id, email) VALUES (:id, :email)"),
                    {"id": uid, "email": email},
                )
            conn.execute(
                text(
                    "UPDATE app.profiles SET display_name = 'Citizen A', taluka_name = 'Nanded' "
                    "WHERE id = :a"
                ),
                {"a": citizen_a},
            )
            conn.execute(
                text(
                    "UPDATE app.profiles SET display_name = 'Citizen B', taluka_name = 'Mukhed' "
                    "WHERE id = :b"
                ),
                {"b": citizen_b},
            )
            conn.execute(
                text(
                    "UPDATE app.profiles SET platform_role = 'STAFF', display_name = 'Staff' "
                    "WHERE id = ANY(:ids)"
                ),
                {"ids": [officer_d001, supervisor_d017]},
            )
            conn.execute(
                text(
                    "INSERT INTO app.department_memberships(user_id, department_id, department_role) "
                    "VALUES (:u1, 'D001', 'OFFICER'), (:u2, 'D017', 'SUPERVISOR')"
                ),
                {"u1": officer_d001, "u2": supervisor_d017},
            )

        verifier, tokens = _make_signed_context(
            {
                "citizen_a": citizen_a,
                "citizen_b": citizen_b,
                "officer_d001": officer_d001,
                "supervisor_d017": supervisor_d017,
            }
        )
        SessionLocal = sessionmaker(bind=isolated.engine, autoflush=False, expire_on_commit=False)

        def _repo_dep():
            session = SessionLocal()
            try:
                session.execute(text("SET TRANSACTION READ ONLY"))
                yield IdentityRepository(session)
            finally:
                session.close()

        def _read_dep():
            session = SessionLocal()
            try:
                session.execute(text("SET TRANSACTION READ ONLY"))
                yield session
            finally:
                session.close()

        def _write_dep():
            session = SessionLocal()
            try:
                yield session
            except BaseException:
                session.rollback()
                raise
            finally:
                session.close()

        prev = dict(app.dependency_overrides)
        app.dependency_overrides[auth_dependencies.get_jwt_verifier] = lambda: verifier
        app.dependency_overrides[auth_dependencies.get_identity_repository] = _repo_dep
        app.dependency_overrides[api_dependencies.get_reference_db] = _read_dep
        app.dependency_overrides[api_dependencies.get_writable_db] = _write_dep
        try:
            client = TestClient(app)
            idem = str(uuid.uuid4())
            hdr_a = {"Authorization": f"Bearer {tokens['citizen_a']}", "Idempotency-Key": idem}
            r1 = client.post(
                "/api/v1/grievances",
                headers=hdr_a,
                json={
                    "title": "रस्त्यावर खड्डे",
                    "description": "मुख्य चौकातील रस्त्यावर मोठे खड्डे आहेत.",
                    "category_id": "C001",
                    "taluka_name": "nanded",
                    "original_language": "mr",
                    "location_description": "बसस्थानक रोड",
                },
            )
            r_replay = client.post(
                "/api/v1/grievances",
                headers=hdr_a,
                json={
                    "title": "रस्त्यावर खड्डे",
                    "description": "मुख्य चौकातील रस्त्यावर मोठे खड्डे आहेत.",
                    "category_id": "C001",
                    "taluka_name": "Nanded",
                    "original_language": "mr",
                    "location_description": "बसस्थानक रोड",
                },
            )
            r_conflict = client.post(
                "/api/v1/grievances",
                headers=hdr_a,
                json={
                    "title": "Changed title",
                    "description": "Different description body for conflict check.",
                    "category_id": "C001",
                    "taluka_name": "Nanded",
                    "original_language": "en",
                },
            )
            g1_id = r1.json()["grievance_id"]
            timeline_a = client.get(
                f"/api/v1/grievances/{g1_id}/timeline",
                headers={"Authorization": f"Bearer {tokens['citizen_a']}"},
            )
            results.record(
                "docker_grievance_submission_and_event",
                r1.status_code == 201
                and r1.json()["department_id"] == "D001"
                and r1.json()["taluka_name"] == "Nanded"
                and timeline_a.status_code == 200
                and timeline_a.json()["total_items"] == 1
                and timeline_a.json()["items"][0]["event_type"] == "SUBMITTED",
            )
            results.record(
                "docker_idempotency_and_conflict",
                r_replay.status_code == 200
                and r_replay.json()["grievance_id"] == g1_id
                and r_conflict.status_code == 409,
            )

            sens = client.post(
                "/api/v1/grievances",
                headers={
                    "Authorization": f"Bearer {tokens['citizen_a']}",
                    "Idempotency-Key": str(uuid.uuid4()),
                },
                json={
                    "title": "Confidential Safety Report",
                    "description": "Urgent confidential harassment concern near campus gate.",
                    "category_id": "C017",
                    "taluka_name": "Nanded",
                    "original_language": "en",
                    "location_description": "Private House No 42",
                },
            )
            sens_id = sens.json()["grievance_id"]
            cit_b_404 = client.get(
                f"/api/v1/grievances/{g1_id}",
                headers={"Authorization": f"Bearer {tokens['citizen_b']}"},
            )
            off_d001_404 = client.get(
                f"/api/v1/staff/grievances/{sens_id}",
                headers={"Authorization": f"Bearer {tokens['officer_d001']}"},
            )
            sup_d017_detail = client.get(
                f"/api/v1/staff/grievances/{sens_id}",
                headers={"Authorization": f"Bearer {tokens['supervisor_d017']}"},
            )
            results.record(
                "docker_citizen_and_department_isolation",
                cit_b_404.status_code == 404 and off_d001_404.status_code == 404,
            )
            results.record(
                "docker_sensitive_masking",
                sup_d017_detail.status_code == 200
                and sup_d017_detail.json()["content_redacted"] is True
                and sup_d017_detail.json()["description"] is None
                and "Private House" not in sup_d017_detail.text,
            )

            # Transaction atomicity & event immutability
            before_count = isolated.engine.connect().execute(
                text("SELECT count(*) FROM app.grievances")
            ).scalar_one()
            try:
                with isolated.engine.begin() as tx:
                    tx.execute(
                        text(
                            "WITH ts AS (SELECT now() AS submitted_ts) "
                            "INSERT INTO app.grievances("
                            "tracking_number, citizen_id, title, description, original_language, "
                            "category_id, department_id, taluka_name, status, priority, sla_days, "
                            "sla_due_at, is_sensitive, identity_hiding, auto_resolution_allowed, "
                            "submitted_at"
                            ") SELECT "
                            "'NYAY-2026-ATOMICTEST12', :cid, 'Atomic rollback test', "
                            "'Testing atomic rollback when event fails.', 'en', 'C001', 'D001', 'Nanded', "
                            "'SUBMITTED', 'HIGH', 5, ts.submitted_ts + (5 * interval '24 hours'), "
                            "false, false, true, ts.submitted_ts FROM ts"
                        ),
                        {"cid": citizen_a},
                    )
                    raise RuntimeError("Simulated mid-transaction failure")
            except RuntimeError:
                pass
            with isolated.engine.connect() as conn:
                after_count = conn.execute(text("SELECT count(*) FROM app.grievances")).scalar_one()
            results.record("docker_transaction_atomicity", before_count == after_count)

            ev_blocked = False
            try:
                with isolated.engine.begin() as tx:
                    tx.execute(text("DELETE FROM app.grievance_events"))
            except Exception:
                ev_blocked = True

            # Verify privacy snapshot downgrade & weak SLA & nested metadata are rejected by DB
            priv_downgrade_blocked = False
            try:
                with isolated.engine.begin() as tx:
                    tx.execute(
                        text("UPDATE app.grievances SET is_sensitive = false WHERE id = :id"),
                        {"id": sens_id},
                    )
            except Exception:
                priv_downgrade_blocked = True

            bad_sla_blocked = False
            try:
                with isolated.engine.begin() as tx:
                    tx.execute(
                        text(
                            "WITH ts AS (SELECT now() AS t) "
                            "INSERT INTO app.grievances("
                            "tracking_number, citizen_id, title, description, original_language, "
                            "category_id, department_id, taluka_name, status, priority, sla_days, "
                            "sla_due_at, is_sensitive, identity_hiding, auto_resolution_allowed, "
                            "submitted_at"
                            ") SELECT "
                            "'NYAY-2026-BADSLATEST12', :cid, 'Bad SLA test title', "
                            "'Testing invalid 1 minute SLA rejection.', 'en', 'C001', 'D001', 'Nanded', "
                            "'SUBMITTED', 'HIGH', 5, ts.t + interval '1 minute', "
                            "false, false, true, ts.t FROM ts"
                        ),
                        {"cid": citizen_a},
                    )
            except Exception:
                bad_sla_blocked = True

            nested_meta_blocked = False
            try:
                with isolated.engine.begin() as tx:
                    tx.execute(
                        text(
                            "INSERT INTO app.grievance_events("
                            "grievance_id, event_type, new_status, actor_type, "
                            "event_sequence, citizen_visible, metadata"
                            ") VALUES ("
                            ":gid, 'ROUTED', 'SUBMITTED', 'SYSTEM', 2, false, "
                            "'{\"detail\":{\"email\":\"canary@example.invalid\"}}'::jsonb"
                            ")"
                        ),
                        {"gid": g1_id},
                    )
            except Exception:
                nested_meta_blocked = True

            results.record(
                "docker_event_immutability",
                ev_blocked and priv_downgrade_blocked and bad_sla_blocked and nested_meta_blocked,
            )

            with isolated.engine.connect() as conn:
                conn.execute(text("SET TRANSACTION READ ONLY"))
                fk_ok, fk_diag = _verify_schema_constraints_and_fks(conn)
                idx_ok, idx_diag = _verify_indexes_and_triggers(conn)
                priv_ok, priv_diag = _verify_rls_and_privileges(conn)
                _data_ok, _data_diag = _verify_grievance_data_integrity(conn)
            results.record(
                "docker_schema_constraints_and_fks",
                fk_ok and _data_ok,
                diagnostic=fk_diag or _data_diag,
            )
            results.record("docker_indexes_and_triggers", idx_ok, diagnostic=idx_diag)
            results.record("docker_rls_and_privileges", priv_ok, diagnostic=priv_diag)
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
            after_parent = capture_grievance_db_fingerprint(bootstrap.engine)
            bootstrap.engine.dispose()
    results.record(
        "docker_parent_preserved_and_cleaned_up",
        cleaned and before_parent == after_parent,
    )


def _run_hosted_checks(results: VerificationResults) -> None:
    if os.getenv("RUN_HOSTED_GRIEVANCE_VERIFICATION", "").lower() != "true":
        raise RuntimeError(
            "Set RUN_HOSTED_GRIEVANCE_VERIFICATION=true to run read-only hosted verification."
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
        except Exception as exc:
            session.rollback()
            results.record(
                "hosted_read_only_transaction",
                False,
                diagnostic=sanitized_exception_diagnostic("hosted_read_only_transaction", exc),
            )
            return

        def _run_stage(check_name: str, fn):
            try:
                ok, diag = fn(session.connection())
                results.record(check_name, ok, diagnostic=diag)
            except SQLAlchemyError as exc:
                session.rollback()
                conn_after = session.connection()
                conn_after.execute(text("SET TRANSACTION READ ONLY"))
                results.record(
                    check_name,
                    False,
                    diagnostic=sanitized_exception_diagnostic(check_name, exc),
                )

        _run_stage("hosted_schema_constraints_and_fks", _verify_schema_constraints_and_fks)
        _run_stage("hosted_indexes_and_triggers", _verify_indexes_and_triggers)
        _run_stage("hosted_rls_and_privileges", _verify_rls_and_privileges)
        _run_stage("hosted_grievance_data_integrity", _verify_grievance_data_integrity)

        def _check_refs(c):
            ref_counts = c.execute(
                text(
                    "SELECT "
                    "(SELECT count(*) FROM app.department_directory), "
                    "(SELECT count(*) FROM app.grievance_category_master), "
                    "(SELECT count(*) FROM app.mock_grievance_history), "
                    "(SELECT count(*) FROM app.talukas)"
                )
            ).one()
            ok = tuple(int(x) for x in ref_counts) == (20, 30, 800, 16)
            return ok, None if ok else "Reference table counts do not match baseline."

        _run_stage("hosted_reference_data_preservation", _check_refs)
    finally:
        if session is not None:
            session.close()
        dispose_engine()


def verify_grievances(
    *,
    mode: str = "offline",
    output: TextIO | None = None,
) -> int:
    stream = output or sys.stdout
    if mode == "offline":
        required = OFFLINE_MANDATORY_CHECKS
    elif mode == "docker":
        required = DOCKER_MANDATORY_CHECKS
    elif mode == "hosted":
        required = HOSTED_MANDATORY_CHECKS
    else:
        raise ValueError(f"Unsupported verification mode: {mode}")

    results = VerificationResults(required)
    stage_error: str | None = None
    try:
        if mode in {"offline", "docker"}:
            _run_offline_checks(results)
        if mode == "docker":
            _run_docker_checks(results)
        if mode == "hosted":
            _run_hosted_checks(results)
    except Exception as exc:
        stage_error = f"Verification raised {type(exc).__name__}."

    print(f"PHASE 5A GRIEVANCE VERIFICATION ({mode.upper()})", file=stream)
    for name in sorted(required):
        _status(stream, name, results.checks.get(name))
        if results.checks.get(name) is False and name in results.diagnostics:
            print(f"  diagnostic[{name}]: {results.diagnostics[name]}", file=stream)
    if stage_error is not None:
        print(f"  stage_error: {stage_error}", file=stream)
    passed_count = sum(1 for name in required if results.checks.get(name) is True)
    print(f"Mandatory checks passed: {passed_count}/{len(required)}", file=stream)
    ok = stage_error is None and results.complete()
    print(f"FINAL RESULT: {'PASS' if ok else 'FAIL'}", file=stream)
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify Nyay Saathi Phase 5A grievance management foundation."
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--offline", action="store_true", help="Run offline checks (default).")
    group.add_argument("--docker", action="store_true", help="Run offline + isolated Docker PostgreSQL checks.")
    group.add_argument("--hosted", action="store_true", help="Run read-only hosted Supabase verification.")
    args = parser.parse_args(argv)
    mode = "docker" if args.docker else "hosted" if args.hosted else "offline"
    return verify_grievances(mode=mode)


if __name__ == "__main__":
    raise SystemExit(main())
