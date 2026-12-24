from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
import json
import os
import sys
from types import SimpleNamespace
from typing import TextIO
import uuid

from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
import httpx
import jwt
from jwt.algorithms import ECAlgorithm
from pydantic import ValidationError
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import backend.app.api.auth_dependencies as auth_dependencies
import backend.app.api.dependencies as api_dependencies
from backend.app.core.config import Settings, get_settings
from backend.app.core.security import SupabaseJwksClient, SupabaseJwtVerifier
from backend.app.database.base import Base
from backend.app.database.connection import dispose_engine
from backend.app.database.session import get_session_factory
from backend.app.main import app
from backend.app.models import Department, DepartmentMembership, Profile, Taluka
from backend.app.repositories.identity import IdentityRepository
from backend.app.schemas.identity import PreferredLanguage
from backend.app.schemas.profile import (
    CitizenProfileResponse,
    CitizenProfileUpdateRequest,
)
from backend.app.services.profile import compute_missing_profile_fields
from scripts.verify_auth import _IsolatedSettings
from scripts.verify_identity import _decode_update_columns, _trigger_contract

OFFLINE_MANDATORY_CHECKS = frozenset(
    {
        "application_import",
        "profile_schemas_validation",
        "profile_completion_logic",
        "profile_routes_registered",
        "profile_requires_auth_401",
        "profile_citizen_only_403",
        "profile_unauthorized_field_422",
        "profile_response_projection",
        "profile_error_sanitization",
        "profile_openapi_contract",
    }
)

DOCKER_MANDATORY_CHECKS = OFFLINE_MANDATORY_CHECKS | frozenset(
    {
        "docker_disposable_db_validated",
        "docker_profile_persistence",
        "docker_partial_update_and_rollback",
        "docker_staff_provisioning_lifecycle",
        "docker_department_isolation_and_auth_me",
        "docker_identity_tables_and_triggers",
        "docker_rls_and_privileges",
        "docker_profile_consistency",
        "docker_parent_preserved_and_cleaned_up",
    }
)

HOSTED_MANDATORY_CHECKS = frozenset(
    {
        "hosted_opt_in_verified",
        "hosted_db_connection",
        "hosted_read_only_transaction",
        "hosted_identity_tables_and_triggers",
        "hosted_rls_and_privileges",
        "hosted_reference_data_integrity",
        "hosted_profile_consistency",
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
    print(f"{label:<40} {state}", file=output)


def _make_signed_context(sub_map: dict[str, uuid.UUID]):
    priv = ec.generate_private_key(ec.SECP256R1())
    pub_jwk = json.loads(ECAlgorithm.to_jwk(priv.public_key()))
    pub_jwk.update({"kid": "profile-verify-kid", "use": "sig", "alg": "ES256"})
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
            headers={"kid": "profile-verify-kid"},
        )

    tokens = {label: _sign(uid) for label, uid in sub_map.items()}
    return verifier, tokens


@contextmanager
def _sqlite_profile_app_overrides(verifier: SupabaseJwtVerifier):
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

    Base.metadata.create_all(
        engine,
        tables=[
            Department.__table__,
            Taluka.__table__,
            Profile.__table__,
            DepartmentMembership.__table__,
        ],
    )
    citizen_id = uuid.uuid4()
    staff_id = uuid.uuid4()
    now = datetime.now(UTC)
    with Session(engine) as seed:
        seed.add(Taluka(name="Nanded"))
        seed.add(
            Department(
                department_id="D001",
                department_name="Dept One",
                service_scope="District",
                jurisdiction_type="District-wide",
                jurisdiction_mapping="All 16 talukas: Nanded",
                is_real_contact=False,
            )
        )
        seed.add_all(
            [
                Profile(
                    id=citizen_id,
                    display_name=None,
                    platform_role="CITIZEN",
                    preferred_language="mr",
                    taluka_name=None,
                    is_active=True,
                    created_at=now,
                    updated_at=now,
                ),
                Profile(
                    id=staff_id,
                    display_name="Staff Verify",
                    platform_role="STAFF",
                    preferred_language="en",
                    taluka_name=None,
                    is_active=True,
                    created_at=now,
                    updated_at=now,
                ),
            ]
        )
        seed.commit()

    SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    def _override_repo():
        session = SessionLocal()
        try:
            yield IdentityRepository(session)
        finally:
            session.close()

    def _override_db():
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
    app.dependency_overrides[auth_dependencies.get_identity_repository] = _override_repo
    app.dependency_overrides[api_dependencies.get_reference_db] = _override_db
    app.dependency_overrides[api_dependencies.get_writable_db] = _override_db
    try:
        yield citizen_id, staff_id
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(prev)
        engine.dispose()


def _run_offline_checks(results: VerificationResults) -> None:
    results.record("application_import", app is not None)

    # Schema validation checks
    schema_ok = True
    try:
        valid_patch = CitizenProfileUpdateRequest(
            display_name="  संजय पाटील  ",
            preferred_language="hi",
            taluka_name="  nanded ",
        )
        if valid_patch.display_name != "संजय पाटील" or valid_patch.taluka_name != "nanded":
            schema_ok = False
    except Exception:
        schema_ok = False

    for bad_payload in (
        {},
        {"display_name": None},
        {"display_name": "A"},
        {"display_name": "   "},
        {"preferred_language": "fr"},
        {"display_name": "Valid Name", "platform_role": "ADMIN"},
        {"user_id": str(uuid.uuid4())},
    ):
        try:
            CitizenProfileUpdateRequest.model_validate(bad_payload)
            schema_ok = False
        except ValidationError:
            pass
    results.record("profile_schemas_validation", schema_ok)

    # Completion logic ordering
    missing_all = compute_missing_profile_fields(
        display_name=None,
        preferred_language="mr",
        taluka_is_valid=False,
    )
    missing_none = compute_missing_profile_fields(
        display_name="Rahul Patil",
        preferred_language="mr",
        taluka_is_valid=True,
    )
    results.record(
        "profile_completion_logic",
        missing_all == ("display_name", "taluka_name") and missing_none == (),
    )

    client = TestClient(app)
    spec = client.get("/openapi.json").json()
    profile_path = spec.get("paths", {}).get("/api/v1/profiles/me", {})
    get_op = profile_path.get("get", {})
    patch_op = profile_path.get("patch", {})
    results.record(
        "profile_routes_registered",
        get_op.get("operationId") == "getCitizenProfile"
        and patch_op.get("operationId") == "updateCitizenProfile"
        and "Citizen Profiles" in get_op.get("tags", [])
        and "Citizen Profiles" in patch_op.get("tags", []),
    )
    results.record(
        "profile_openapi_contract",
        {"HTTPBearer": []} in get_op.get("security", [])
        and {"HTTPBearer": []} in patch_op.get("security", [])
        and {"200", "401", "403", "422", "503"}.issubset(patch_op.get("responses", {}).keys()),
    )

    # HTTP unauthenticated check without touching DB
    unauth_get = client.get("/api/v1/profiles/me")
    unauth_patch = client.patch("/api/v1/profiles/me", json={"display_name": "Rahul"})
    results.record(
        "profile_requires_auth_401",
        unauth_get.status_code == 401
        and unauth_patch.status_code == 401
        and unauth_get.headers.get("www-authenticate") == "Bearer",
    )

    priv = ec.generate_private_key(ec.SECP256R1())
    pub_jwk = json.loads(ECAlgorithm.to_jwk(priv.public_key()))
    pub_jwk.update({"kid": "profile-verify-kid", "use": "sig", "alg": "ES256"})
    settings = _IsolatedSettings(
        _env_file=None,
        supabase_url="https://synthetic.supabase.co",
        supabase_jwt_issuer=None,
        supabase_jwks_url=None,
        supabase_auth_verification_mode="jwks",
        supabase_jwt_audience="authenticated",
        supabase_jwt_allowed_algorithms=["ES256", "RS256"],
    )
    verifier = SupabaseJwtVerifier(
        settings=settings,
        jwks_client=SupabaseJwksClient(
            jwks_url=settings.resolved_supabase_jwks_url,
            http_client_factory=lambda: httpx.Client(
                transport=httpx.MockTransport(
                    lambda _r: httpx.Response(200, json={"keys": [pub_jwk]})
                )
            ),
        ),
    )

    def _sign(uid: uuid.UUID) -> str:
        now = datetime.now(UTC)
        return jwt.encode(
            {
                "iss": settings.resolved_supabase_jwt_issuer,
                "sub": str(uid),
                "aud": "authenticated",
                "role": "authenticated",
                "iat": int((now - timedelta(seconds=5)).timestamp()),
                "exp": int((now + timedelta(seconds=300)).timestamp()),
            },
            priv,
            algorithm="ES256",
            headers={"kid": "profile-verify-kid"},
        )

    with _sqlite_profile_app_overrides(verifier) as (citizen_id, staff_id):
        citizen_headers = {"Authorization": f"Bearer {_sign(citizen_id)}"}
        staff_headers = {"Authorization": f"Bearer {_sign(staff_id)}"}

        # Staff denied 403
        staff_get = client.get("/api/v1/profiles/me", headers=staff_headers)
        staff_patch = client.patch(
            "/api/v1/profiles/me",
            headers=staff_headers,
            json={"display_name": "Updated"},
        )
        results.record(
            "profile_citizen_only_403",
            staff_get.status_code == 403 and staff_patch.status_code == 403,
        )

        # Unauthorized field rejected 422 without updating DB
        bad_patch = client.patch(
            "/api/v1/profiles/me",
            headers=citizen_headers,
            json={"display_name": "Rahul Patil", "platform_role": "ADMIN"},
        )
        results.record("profile_unauthorized_field_422", bad_patch.status_code == 422)

        # Valid GET -> PATCH -> GET projection check
        g1 = client.get("/api/v1/profiles/me", headers=citizen_headers)
        p1 = client.patch(
            "/api/v1/profiles/me",
            headers=citizen_headers,
            json={"display_name": "  Rahul Patil ", "taluka_name": " nanded "},
        )
        g2 = client.get("/api/v1/profiles/me", headers=citizen_headers)
        allowed_keys = {
            "user_id",
            "display_name",
            "preferred_language",
            "taluka_name",
            "profile_complete",
            "missing_fields",
        }
        results.record(
            "profile_response_projection",
            g1.status_code == 200
            and g1.json()["profile_complete"] is False
            and p1.status_code == 200
            and set(p1.json().keys()) == allowed_keys
            and p1.json()["taluka_name"] == "Nanded"
            and p1.json()["profile_complete"] is True
            and g2.status_code == 200
            and g2.json()["display_name"] == "Rahul Patil",
        )

        # Error sanitization & response schema redaction
        bad_taluka = client.patch(
            "/api/v1/profiles/me",
            headers=citizen_headers,
            json={"taluka_name": "CANARY_INVALID_TALUKA"},
        )
        sample_resp = CitizenProfileResponse.model_validate(g2.json())
        redacted_text = repr(sample_resp) + str(sample_resp)
        results.record(
            "profile_error_sanitization",
            bad_taluka.status_code == 422
            and "CANARY_INVALID_TALUKA" not in bad_taluka.text
            and str(citizen_id) not in redacted_text
            and "Rahul Patil" not in redacted_text,
        )


def _run_docker_checks(results: VerificationResults) -> None:
    from pathlib import Path
    from backend.tests.auth_db_support import (
        cleanup_isolated_auth_database,
        provision_isolated_auth_database,
        validate_disposable_identity_bootstrap,
    )

    bootstrap = validate_disposable_identity_bootstrap()
    results.record("docker_disposable_db_validated", True)
    isolated = None
    cleaned = False
    try:
        isolated = provision_isolated_auth_database(bootstrap)
        citizen_id = uuid.uuid4()
        target_staff_id = uuid.uuid4()

        with isolated.engine.begin() as conn:
            conn.execute(text("INSERT INTO app.talukas(name) VALUES ('Nanded'), ('Mukhed')"))
            conn.execute(
                text(
                    "INSERT INTO app.department_directory("
                    "department_id, department_name, service_scope, jurisdiction_type, "
                    "jurisdiction_mapping, is_real_contact) VALUES "
                    "('D001', 'Verify Dept 1', 'District', 'District-wide', 'All 16 talukas: Nanded', false), "
                    "('D002', 'Verify Dept 2', 'District', 'District-wide', 'All 16 talukas: Mukhed', false)"
                )
            )
            conn.execute(
                text("INSERT INTO auth.users(id, email) VALUES (:c, 'c@example.invalid'), (:s, 's@example.invalid')"),
                {"c": citizen_id, "s": target_staff_id},
            )

        verifier, tokens = _make_signed_context(
            {"citizen": citizen_id, "staff": target_staff_id}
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
            c_headers = {"Authorization": f"Bearer {tokens['citizen']}"}
            s_headers = {"Authorization": f"Bearer {tokens['staff']}"}

            # Profile persistence + partial update
            p1 = client.patch(
                "/api/v1/profiles/me",
                headers=c_headers,
                json={"display_name": "  आयशा शेख  "},
            )
            p2 = client.patch(
                "/api/v1/profiles/me",
                headers=c_headers,
                json={"taluka_name": "  nanded  "},
            )
            results.record(
                "docker_profile_persistence",
                p1.status_code == 200
                and p1.json()["profile_complete"] is False
                and p2.status_code == 200
                and p2.json()["display_name"] == "आयशा शेख"
                and p2.json()["taluka_name"] == "Nanded"
                and p2.json()["profile_complete"] is True,
            )

            # Invalid taluka / prohibited field causes zero mutation
            before_row = None
            with isolated.engine.connect() as conn:
                before_row = conn.execute(
                    text("SELECT display_name, taluka_name, updated_at FROM app.profiles WHERE id = :id"),
                    {"id": citizen_id},
                ).one()
            bad_patch = client.patch(
                "/api/v1/profiles/me",
                headers=c_headers,
                json={"taluka_name": "UnknownTaluka"},
            )
            with isolated.engine.connect() as conn:
                after_row = conn.execute(
                    text("SELECT display_name, taluka_name, updated_at FROM app.profiles WHERE id = :id"),
                    {"id": citizen_id},
                ).one()
            results.record(
                "docker_partial_update_and_rollback",
                bad_patch.status_code == 422 and before_row == after_row,
            )

            # Staff provisioning SQL lifecycle (provision -> idempotent -> role change -> deactivate -> reactivate)
            sql_dir = Path(__file__).resolve().parent / "sql" / "admin"

            def _exec_admin_sql(script_path: Path, params: dict[str, str]) -> None:
                body = script_path.read_text(encoding="utf-8")
                set_local = "\n".join(
                    f"SET LOCAL {k} = '{v.replace(chr(39), chr(39) * 2)}';"
                    for k, v in params.items()
                )
                rendered = body.replace("\nDO $$", f"\n{set_local}\n\nDO $$", 1)
                with isolated.engine.connect().execution_options(
                    isolation_level="AUTOCOMMIT",
                    no_parameters=True,
                ) as conn:
                    try:
                        conn.exec_driver_sql(rendered)
                    except BaseException:
                        try:
                            conn.exec_driver_sql("ROLLBACK;")
                        except Exception:
                            pass
                        raise

            _exec_admin_sql(
                sql_dir / "phase_4c_provision_staff.sql",
                {
                    "app.allow_staff_provisioning": "true",
                    "app.target_user_id": str(target_staff_id),
                    "app.target_department_id": "D001",
                    "app.target_department_role": "OFFICER",
                },
            )
            _exec_admin_sql(
                sql_dir / "phase_4c_change_department_role.sql",
                {
                    "app.allow_staff_provisioning": "true",
                    "app.target_user_id": str(target_staff_id),
                    "app.target_department_id": "D001",
                    "app.expected_current_role": "OFFICER",
                    "app.requested_new_role": "SUPERVISOR",
                },
            )
            me_sup = client.get("/api/v1/auth/me", headers=s_headers)
            prof_denied_staff = client.get("/api/v1/profiles/me", headers=s_headers)
            _exec_admin_sql(
                sql_dir / "phase_4c_deactivate_membership.sql",
                {
                    "app.allow_staff_provisioning": "true",
                    "app.target_user_id": str(target_staff_id),
                    "app.target_department_id": "D001",
                },
            )
            me_deactivated = client.get("/api/v1/auth/me", headers=s_headers)
            _exec_admin_sql(
                sql_dir / "phase_4c_reactivate_membership.sql",
                {
                    "app.allow_staff_provisioning": "true",
                    "app.target_user_id": str(target_staff_id),
                    "app.target_department_id": "D001",
                    "app.expected_department_role": "SUPERVISOR",
                },
            )
            me_reactivated = client.get("/api/v1/auth/me", headers=s_headers)

            results.record(
                "docker_staff_provisioning_lifecycle",
                me_sup.status_code == 200
                and me_sup.json()["department_memberships"]
                == [{"department_id": "D001", "department_role": "SUPERVISOR"}]
                and me_deactivated.json()["department_memberships"] == []
                and me_reactivated.json()["department_memberships"]
                == [{"department_id": "D001", "department_role": "SUPERVISOR"}],
            )
            results.record(
                "docker_department_isolation_and_auth_me",
                prof_denied_staff.status_code == 403
                and me_sup.json()["platform_role"] == "STAFF",
            )
            with isolated.engine.connect() as conn:
                conn.execute(text("SET TRANSACTION READ ONLY"))
                trig_ok, trig_diag = _verify_identity_tables_and_triggers(conn)
                priv_ok, priv_diag = _verify_rls_and_privileges(conn)
                cons_ok, cons_diag = _verify_profile_consistency(conn)
            results.record(
                "docker_identity_tables_and_triggers",
                trig_ok,
                diagnostic=trig_diag,
            )
            results.record(
                "docker_rls_and_privileges",
                priv_ok,
                diagnostic=priv_diag,
            )
            results.record(
                "docker_profile_consistency",
                cons_ok,
                diagnostic=cons_diag,
            )
        finally:
            app.dependency_overrides.clear()
            app.dependency_overrides.update(prev)
            assert isolated.engine.pool.checkedout() == 0
    finally:
        try:
            if isolated is not None:
                cleanup_isolated_auth_database(bootstrap, isolated)
                cleaned = True
        finally:
            bootstrap.engine.dispose()
    results.record("docker_parent_preserved_and_cleaned_up", cleaned)


_REQUIRED_TRIGGER_CONTRACTS: tuple[dict[str, object], ...] = (
    {
        "parent_schema": "auth",
        "parent_table": "users",
        "trigger_name": "provision_app_profile_after_auth_user",
        "function_schema": "app",
        "function_name": "provision_auth_profile",
        "timing": "AFTER",
        "events": {"INSERT"},
        "update_columns": set(),
    },
    {
        "parent_schema": "app",
        "parent_table": "profiles",
        "trigger_name": "profiles_set_updated_at",
        "function_schema": "app",
        "function_name": "set_identity_updated_at",
        "timing": "BEFORE",
        "events": {"UPDATE"},
        "update_columns": set(),
    },
    {
        "parent_schema": "app",
        "parent_table": "profiles",
        "trigger_name": "profiles_incompatible_change_check",
        "function_schema": "app",
        "function_name": "prevent_incompatible_profile_changes",
        "timing": "BEFORE",
        "events": {"UPDATE"},
        "update_columns": {"platform_role", "is_active"},
    },
    {
        "parent_schema": "app",
        "parent_table": "department_memberships",
        "trigger_name": "department_memberships_set_updated_at",
        "function_schema": "app",
        "function_name": "set_identity_updated_at",
        "timing": "BEFORE",
        "events": {"UPDATE"},
        "update_columns": set(),
    },
    {
        "parent_schema": "app",
        "parent_table": "department_memberships",
        "trigger_name": "department_memberships_eligibility_check",
        "function_schema": "app",
        "function_name": "ensure_department_membership_eligible",
        "timing": "BEFORE",
        "events": {"INSERT", "UPDATE"},
        "update_columns": {"user_id", "is_active"},
    },
)

_REQUIRED_FUNCTION_SECURITY: dict[str, bool] = {
    "provision_auth_profile": True,
    "set_identity_updated_at": False,
    "ensure_department_membership_eligible": True,
    "prevent_incompatible_profile_changes": True,
}


def _verify_identity_tables_and_triggers(conn) -> tuple[bool, str | None]:
    existing_tables = set(
        conn.execute(
            text(
                "SELECT table_schema || '.' || table_name "
                "FROM information_schema.tables "
                "WHERE (table_schema = 'app' AND table_name IN ('profiles', 'department_memberships')) "
                "OR (table_schema = 'auth' AND table_name = 'users')"
            )
        ).scalars().all()
    )
    required_tables = {"auth.users", "app.profiles", "app.department_memberships"}
    missing_tables = sorted(required_tables - existing_tables)
    if missing_tables:
        return False, f"Missing identity tables: {', '.join(missing_tables)}"

    trigger_rows = conn.execute(
        text(
            """
            SELECT n.nspname AS parent_schema,
                   c.relname AS parent_table,
                   t.tgname AS trigger_name,
                   t.tgenabled AS enabled,
                   t.tgtype AS tgtype,
                   t.tgattr AS tgattr,
                   t.tgqual AS tgqual,
                   t.tgargs AS tgargs,
                   ARRAY(
                       SELECT att.attname
                       FROM pg_catalog.pg_attribute att
                       WHERE att.attrelid = c.oid
                         AND att.attnum = ANY(t.tgattr::smallint[])
                       ORDER BY att.attnum
                   ) AS update_columns,
                   p.proname AS function_name,
                   pn.nspname AS function_schema
            FROM pg_catalog.pg_trigger t
            JOIN pg_catalog.pg_class c ON c.oid = t.tgrelid
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            JOIN pg_catalog.pg_proc p ON p.oid = t.tgfoid
            JOIN pg_catalog.pg_namespace pn ON pn.oid = p.pronamespace
            WHERE NOT t.tgisinternal
              AND (
                  (n.nspname = 'app' AND c.relname IN ('profiles', 'department_memberships'))
                  OR (n.nspname = 'auth' AND c.relname = 'users')
              )
            """
        )
    ).fetchall()
    by_key = {
        (row.parent_schema, row.parent_table, row.trigger_name): row
        for row in trigger_rows
    }

    missing_triggers: list[str] = []
    disabled_triggers: list[str] = []
    invalid_triggers: list[str] = []
    for contract in _REQUIRED_TRIGGER_CONTRACTS:
        key = (
            str(contract["parent_schema"]),
            str(contract["parent_table"]),
            str(contract["trigger_name"]),
        )
        qualified = f"{key[0]}.{key[1]}.{key[2]}"
        row = by_key.get(key)
        if row is None:
            missing_triggers.append(qualified)
            continue
        if row.enabled not in {"O", "A"}:
            disabled_triggers.append(qualified)
            continue
        contract_ok = _trigger_contract(
            row,
            parent_schema=str(contract["parent_schema"]),
            parent_table=str(contract["parent_table"]),
            function_schema=str(contract["function_schema"]),
            function_name=str(contract["function_name"]),
            timing=str(contract["timing"]),
            events=set(contract["events"]),  # type: ignore[arg-type]
        )
        cols_ok = set(_decode_update_columns(row)) == set(contract["update_columns"])  # type: ignore[arg-type]
        if not (contract_ok and cols_ok):
            invalid_triggers.append(qualified)

    fn_rows = conn.execute(
        text(
            """
            SELECT p.oid AS function_oid,
                   pn.nspname AS function_schema,
                   p.proname AS function_name,
                   p.pronargs AS argument_count,
                   p.prosecdef AS security_definer,
                   p.proconfig AS proconfig,
                   rt.typname AS return_type,
                   (p.proacl IS NOT NULL) AS has_explicit_acl,
                   EXISTS (
                       SELECT 1
                       FROM pg_catalog.aclexplode(COALESCE(p.proacl, ARRAY[]::aclitem[])) AS ax
                       WHERE ax.grantee = 0 AND ax.privilege_type = 'EXECUTE'
                   ) AS public_execute_acl,
                   EXISTS (
                       SELECT 1
                       FROM pg_catalog.pg_roles AS pr
                       WHERE pr.rolname IN ('anon', 'authenticated')
                         AND pg_catalog.has_function_privilege(pr.rolname, p.oid, 'EXECUTE')
                   ) AS client_execute_priv
            FROM pg_catalog.pg_proc p
            JOIN pg_catalog.pg_namespace pn ON pn.oid = p.pronamespace
            JOIN pg_catalog.pg_type rt ON rt.oid = p.prorettype
            WHERE pn.nspname = 'app'
              AND p.proname = ANY(:names)
            """
        ),
        {"names": sorted(_REQUIRED_FUNCTION_SECURITY.keys())},
    ).fetchall()
    fn_by_name = {row.function_name: row for row in fn_rows}

    invalid_functions: list[str] = []
    for fn_name, expected_secdef in sorted(_REQUIRED_FUNCTION_SECURITY.items()):
        row = fn_by_name.get(fn_name)
        if row is None:
            invalid_functions.append(f"app.{fn_name}(missing)")
            continue
        config = [str(v).replace(" ", "") for v in (row.proconfig or ())]
        if (
            row.function_schema != "app"
            or int(row.argument_count) != 0
            or row.return_type != "trigger"
            or bool(row.security_definer) != expected_secdef
            or config != ['search_path=""']
            or not bool(row.has_explicit_acl)
            or bool(row.public_execute_acl)
            or bool(row.client_execute_priv)
        ):
            invalid_functions.append(f"app.{fn_name}")

    issues: list[str] = []
    if missing_triggers:
        issues.append(f"missing_triggers={','.join(missing_triggers)}")
    if disabled_triggers:
        issues.append(f"disabled_triggers={','.join(disabled_triggers)}")
    if invalid_triggers:
        issues.append(f"invalid_triggers={','.join(invalid_triggers)}")
    if invalid_functions:
        issues.append(f"invalid_functions={','.join(invalid_functions)}")
    if issues:
        return False, "; ".join(issues)
    return True, None


def _verify_rls_and_privileges(conn) -> tuple[bool, str | None]:
    rls_rows = conn.execute(
        text(
            """
            SELECT c.relname AS table_name, c.relrowsecurity AS rls_enabled
            FROM pg_catalog.pg_class c
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'app'
              AND c.relname IN ('profiles', 'department_memberships')
            """
        )
    ).fetchall()
    rls_by_table = {row.table_name: bool(row.rls_enabled) for row in rls_rows}
    rls_disabled = [
        f"app.{name}"
        for name in ("department_memberships", "profiles")
        if rls_by_table.get(name) is not True
    ]

    present_roles = set(
        conn.execute(
            text(
                "SELECT rolname FROM pg_catalog.pg_roles "
                "WHERE rolname IN ('anon', 'authenticated')"
            )
        ).scalars().all()
    )
    missing_roles = sorted({"anon", "authenticated"} - present_roles)

    exposed_table_rows = conn.execute(
        text(
            """
            WITH target_tables(table_name) AS (
                VALUES ('app.profiles'), ('app.department_memberships')
            ),
            privileges(priv_name) AS (
                VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('DELETE'),
                       ('TRUNCATE'), ('REFERENCES'), ('TRIGGER')
            )
            SELECT pr.rolname AS role_name, tt.table_name, p.priv_name
            FROM pg_catalog.pg_roles pr
            CROSS JOIN target_tables tt
            CROSS JOIN privileges p
            WHERE pr.rolname IN ('anon', 'authenticated')
              AND pg_catalog.to_regclass(tt.table_name) IS NOT NULL
              AND pg_catalog.has_table_privilege(pr.rolname, tt.table_name, p.priv_name)
            ORDER BY pr.rolname, tt.table_name, p.priv_name
            """
        )
    ).fetchall()
    exposed_table = [
        f"{row.role_name}:{row.table_name}:{row.priv_name}"
        for row in exposed_table_rows
    ]

    exposed_column_rows = conn.execute(
        text(
            """
            WITH target_tables(table_name) AS (
                VALUES ('app.profiles'), ('app.department_memberships')
            ),
            col_privileges(priv_name) AS (
                VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('REFERENCES')
            )
            SELECT pr.rolname AS role_name, tt.table_name, p.priv_name
            FROM pg_catalog.pg_roles pr
            CROSS JOIN target_tables tt
            CROSS JOIN col_privileges p
            WHERE pr.rolname IN ('anon', 'authenticated')
              AND pg_catalog.to_regclass(tt.table_name) IS NOT NULL
              AND pg_catalog.has_any_column_privilege(pr.rolname, tt.table_name, p.priv_name)
            ORDER BY pr.rolname, tt.table_name, p.priv_name
            """
        )
    ).fetchall()
    exposed_column = [
        f"{row.role_name}:{row.table_name}:{row.priv_name}"
        for row in exposed_column_rows
    ]

    public_grants = conn.execute(
        text(
            """
            SELECT 'table' AS scope, table_name, privilege_type
            FROM information_schema.role_table_grants
            WHERE table_schema = 'app'
              AND table_name IN ('profiles', 'department_memberships')
              AND grantee = 'PUBLIC'
            UNION ALL
            SELECT 'column' AS scope, table_name, privilege_type
            FROM information_schema.role_column_grants
            WHERE table_schema = 'app'
              AND table_name IN ('profiles', 'department_memberships')
              AND grantee = 'PUBLIC'
            """
        )
    ).fetchall()
    exposed_public = [
        f"PUBLIC:{row.scope}:app.{row.table_name}:{row.privilege_type}"
        for row in public_grants
    ]

    issues: list[str] = []
    if rls_disabled:
        issues.append(f"rls_disabled={','.join(rls_disabled)}")
    if missing_roles:
        issues.append(f"missing_roles={','.join(missing_roles)}")
    if exposed_table:
        issues.append(f"exposed_table_privileges={','.join(exposed_table)}")
    if exposed_column:
        issues.append(f"exposed_column_privileges={','.join(exposed_column)}")
    if exposed_public:
        issues.append(f"exposed_public_grants={','.join(exposed_public)}")
    if issues:
        return False, "; ".join(issues)
    return True, None


def _verify_profile_consistency(conn) -> tuple[bool, str | None]:
    row = conn.execute(
        text(
            """
            SELECT
                (
                    SELECT count(*)
                    FROM auth.users AS u
                    LEFT JOIN app.profiles AS p ON p.id = u.id
                    WHERE p.id IS NULL
                ) AS missing_profiles,
                (
                    SELECT count(*)
                    FROM app.profiles AS p
                    LEFT JOIN auth.users AS u ON u.id = p.id
                    WHERE u.id IS NULL
                ) AS orphan_profiles,
                (
                    SELECT count(*)
                    FROM app.department_memberships AS m
                    LEFT JOIN app.profiles AS p ON p.id = m.user_id
                    WHERE p.id IS NULL
                ) AS orphan_memberships,
                (
                    SELECT count(*)
                    FROM app.department_memberships AS m
                    LEFT JOIN app.department_directory AS d ON d.department_id = m.department_id
                    WHERE d.department_id IS NULL
                ) AS invalid_departments,
                (
                    SELECT count(*)
                    FROM (
                        SELECT user_id, department_id
                        FROM app.department_memberships
                        GROUP BY user_id, department_id
                        HAVING count(*) > 1
                    ) AS dup
                ) AS duplicate_memberships,
                (
                    SELECT count(*)
                    FROM app.department_memberships AS m
                    JOIN app.profiles AS p ON p.id = m.user_id
                    WHERE m.is_active
                      AND (p.is_active IS NOT TRUE OR p.platform_role NOT IN ('STAFF', 'ADMIN'))
                ) AS invalid_active_memberships,
                (
                    SELECT count(*)
                    FROM app.profiles AS p
                    WHERE p.platform_role NOT IN ('CITIZEN', 'STAFF', 'ADMIN')
                ) AS invalid_platform_roles,
                (
                    SELECT count(*)
                    FROM app.department_memberships AS m
                    WHERE m.department_role NOT IN ('OFFICER', 'SUPERVISOR')
                ) AS invalid_department_roles,
                (
                    SELECT count(*)
                    FROM app.profiles AS p
                    WHERE p.taluka_name IS NOT NULL
                      AND NOT EXISTS (
                          SELECT 1 FROM app.talukas AS t WHERE t.name = p.taluka_name
                      )
                ) AS invalid_taluka_references,
                (
                    SELECT count(*)
                    FROM app.profiles AS p
                    WHERE p.preferred_language NOT IN ('mr', 'hi', 'en')
                ) AS invalid_preferred_languages
            """
        )
    ).mappings().one()
    violations = [
        f"{key}={int(value)}"
        for key, value in row.items()
        if int(value) > 0
    ]
    if violations:
        return False, f"Identity consistency issues: {', '.join(violations)}"
    return True, None


def _run_hosted_checks(results: VerificationResults) -> None:
    if os.getenv("RUN_HOSTED_PROFILE_VERIFICATION", "").lower() != "true":
        raise RuntimeError(
            "Set RUN_HOSTED_PROFILE_VERIFICATION=true to run read-only hosted profile verification."
        )
    results.record("hosted_opt_in_verified", True)

    session = None
    try:
        session = get_session_factory()()
        conn = session.connection()
        conn.execute(text("SELECT 1")).scalar_one()
        results.record("hosted_db_connection", True)

        conn.execute(text("SET TRANSACTION READ ONLY"))
        ro = conn.execute(text("SHOW transaction_read_only")).scalar_one() == "on"
        results.record("hosted_read_only_transaction", ro)

        trig_ok, trig_diag = _verify_identity_tables_and_triggers(conn)
        results.record(
            "hosted_identity_tables_and_triggers",
            trig_ok,
            diagnostic=trig_diag,
        )

        priv_ok, priv_diag = _verify_rls_and_privileges(conn)
        results.record(
            "hosted_rls_and_privileges",
            priv_ok,
            diagnostic=priv_diag,
        )

        ref_counts = conn.execute(
            text(
                "SELECT "
                "(SELECT count(*) FROM app.department_directory), "
                "(SELECT count(*) FROM app.grievance_category_master), "
                "(SELECT count(*) FROM app.mock_grievance_history), "
                "(SELECT count(*) FROM app.talukas)"
            )
        ).one()
        results.record(
            "hosted_reference_data_integrity",
            tuple(int(x) for x in ref_counts) == (20, 30, 800, 16),
        )

        cons_ok, cons_diag = _verify_profile_consistency(conn)
        results.record(
            "hosted_profile_consistency",
            cons_ok,
            diagnostic=cons_diag,
        )
    finally:
        if session is not None:
            session.close()
        dispose_engine()


def verify_profiles(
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

    print(f"PHASE 4C PROFILE VERIFICATION ({mode.upper()})", file=stream)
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
    parser = argparse.ArgumentParser(description="Verify Nyay Saathi Phase 4C profiles and provisioning.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--offline", action="store_true", help="Run offline checks (default).")
    group.add_argument("--docker", action="store_true", help="Run offline + isolated Docker PostgreSQL checks.")
    group.add_argument("--hosted", action="store_true", help="Run read-only hosted Supabase verification.")
    args = parser.parse_args(argv)
    mode = "docker" if args.docker else "hosted" if args.hosted else "offline"
    return verify_profiles(mode=mode)


if __name__ == "__main__":
    raise SystemExit(main())
