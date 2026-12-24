from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
import uuid

from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
import httpx
import jwt
from jwt.algorithms import ECAlgorithm
import pytest
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

import backend.app.api.auth_dependencies as auth_dependencies
from backend.app.core.config import Settings
from backend.app.core.security import SupabaseJwksClient, SupabaseJwtVerifier
from backend.app.main import app
from backend.app.repositories.identity import IdentityRepository
from backend.tests.auth_db_support import (
    cleanup_isolated_auth_database,
    provision_isolated_auth_database,
    validate_disposable_identity_bootstrap,
)

ADMIN_SQL_DIR = Path(__file__).resolve().parents[2] / "scripts" / "sql" / "admin"


def _render_operator_script(filename: str, params: dict[str, str]) -> str:
    body = (ADMIN_SQL_DIR / filename).read_text(encoding="utf-8")
    if not params:
        return body
    lines = []
    for key, value in params.items():
        if not key.startswith("app.") or "\x00" in value:
            raise ValueError("Invalid configuration parameter")
        escaped = value.replace("'", "''")
        lines.append(f"SET LOCAL {key} = '{escaped}';")
    injection = "\n".join(lines)
    if "\nDO $$" in body:
        return body.replace("\nDO $$", f"\n{injection}\n\nDO $$", 1)
    if "\nWITH raw_params AS" in body:
        return body.replace("\nWITH raw_params AS", f"\n{injection}\n\nWITH raw_params AS", 1)
    raise ValueError(f"Unsupported SQL block layout in {filename}")


def _exec_operator_script(engine, filename: str, params: dict[str, str] | None = None):
    rendered = _render_operator_script(filename, params or {})
    with engine.connect().execution_options(
        isolation_level="AUTOCOMMIT",
        no_parameters=True,
    ) as conn:
        try:
            if filename == "phase_4c_preview_staff.sql":
                # Execute BEGIN READ ONLY -> SET LOCAL -> SELECT -> ROLLBACK cleanly
                # Use raw psycopg cursor multi-statement result traversal to fetch SELECT row
                raw_cursor = conn.connection.cursor()
                try:
                    raw_cursor.execute(rendered)
                    while raw_cursor.description is None:
                        if not raw_cursor.nextset():
                            raise RuntimeError("Preview script produced no result set")
                    columns = [col.name for col in raw_cursor.description]
                    row = raw_cursor.fetchone()
                    return dict(zip(columns, row))
                finally:
                    raw_cursor.close()
            conn.exec_driver_sql(rendered)
            return None
        except BaseException:
            try:
                conn.exec_driver_sql("ROLLBACK;")
            except Exception:
                pass
            raise


def _snapshot_state(engine):
    with engine.connect() as conn:
        profiles = conn.execute(
            text(
                "SELECT id, display_name, platform_role, is_active, created_at, updated_at "
                "FROM app.profiles ORDER BY id"
            )
        ).all()
        memberships = conn.execute(
            text(
                "SELECT id, user_id, department_id, department_role, is_active, created_at, updated_at "
                "FROM app.department_memberships ORDER BY id"
            )
        ).all()
    return profiles, memberships


@pytest.fixture(scope="module")
def isolated_provisioning_db():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip("Set RUN_DB_INTEGRATION_TESTS=true to run Docker provisioning integration tests.")
    bootstrap = validate_disposable_identity_bootstrap()
    isolated = provision_isolated_auth_database(bootstrap)
    try:
        yield isolated
    finally:
        try:
            cleanup_isolated_auth_database(bootstrap, isolated)
        finally:
            bootstrap.engine.dispose()


@pytest.mark.integration
def test_staff_provisioning_sql_fault_injection_display_names_and_lifecycle(
    isolated_provisioning_db,
):
    officer_a = uuid.uuid4()
    supervisor_b = uuid.uuid4()
    admin_user = uuid.uuid4()
    inactive_user = uuid.uuid4()
    citizen_user = uuid.uuid4()
    unicode_staff = uuid.uuid4()
    hindi_staff = uuid.uuid4()
    missing_profile_auth = uuid.uuid4()
    unknown_auth_user = uuid.uuid4()

    with isolated_provisioning_db.engine.begin() as conn:
        conn.execute(text("INSERT INTO app.talukas(name) VALUES ('Nanded'), ('Mukhed')"))
        conn.execute(
            text(
                "INSERT INTO app.department_directory("
                "department_id, department_name, service_scope, jurisdiction_type, "
                "jurisdiction_mapping, is_real_contact) VALUES "
                "('D001', 'Synthetic Water', 'District', 'District-wide', 'All 16 talukas: Nanded', false), "
                "('D002', 'Synthetic Roads', 'District', 'District-wide', 'All 16 talukas: Mukhed', false)"
            )
        )
        for uid, email in (
            (officer_a, "off_a@example.invalid"),
            (supervisor_b, "sup_b@example.invalid"),
            (admin_user, "adm@example.invalid"),
            (inactive_user, "inact@example.invalid"),
            (citizen_user, "cit@example.invalid"),
            (unicode_staff, "uni@example.invalid"),
            (hindi_staff, "hin@example.invalid"),
            (missing_profile_auth, "noprof@example.invalid"),
        ):
            conn.execute(
                text("INSERT INTO auth.users(id, email) VALUES (:id, :email)"),
                {"id": uid, "email": email},
            )
        conn.execute(text("UPDATE app.profiles SET platform_role = 'ADMIN' WHERE id = :id"), {"id": admin_user})
        conn.execute(text("UPDATE app.profiles SET is_active = false WHERE id = :id"), {"id": inactive_user})
        conn.execute(text("DELETE FROM app.profiles WHERE id = :id"), {"id": missing_profile_auth})

    # Preview checks 21-22: missing department / missing role / malformed / placeholder UUID
    assert (
        _exec_operator_script(
            isolated_provisioning_db.engine,
            "phase_4c_preview_staff.sql",
            {"app.target_user_id": str(officer_a), "app.target_department_role": "OFFICER"},
        )["eligibility_status"]
        == "REJECTED_MISSING_DEPARTMENT_ID"
    )
    assert (
        _exec_operator_script(
            isolated_provisioning_db.engine,
            "phase_4c_preview_staff.sql",
            {"app.target_user_id": str(officer_a), "app.target_department_id": "D001"},
        )["eligibility_status"]
        == "REJECTED_MISSING_ROLE"
    )
    assert (
        _exec_operator_script(
            isolated_provisioning_db.engine,
            "phase_4c_preview_staff.sql",
            {"app.target_user_id": "not-a-uuid", "app.target_department_id": "D001", "app.target_department_role": "OFFICER"},
        )["eligibility_status"]
        == "REJECTED_MALFORMED_UUID"
    )
    assert (
        _exec_operator_script(
            isolated_provisioning_db.engine,
            "phase_4c_preview_staff.sql",
            {"app.target_user_id": "00000000-0000-0000-0000-000000000000", "app.target_department_id": "D001", "app.target_department_role": "OFFICER"},
        )["eligibility_status"]
        == "REJECTED_PLACEHOLDER_UUID"
    )

    preview = _exec_operator_script(
        isolated_provisioning_db.engine,
        "phase_4c_preview_staff.sql",
        {
            "app.target_user_id": str(officer_a),
            "app.target_department_id": "D001",
            "app.target_department_role": "OFFICER",
        },
    )
    assert preview["eligibility_status"] == "ELIGIBLE_NEW_MEMBERSHIP"

    # Valid provisioning: Officer A (D001 OFFICER + English display name), Supervisor B (D002 SUPERVISOR)
    _exec_operator_script(
        isolated_provisioning_db.engine,
        "phase_4c_provision_staff.sql",
        {
            "app.allow_staff_provisioning": "true",
            "app.target_user_id": str(officer_a),
            "app.target_department_id": "D001",
            "app.target_department_role": "OFFICER",
            "app.target_display_name": "  Officer Alpha  ",
        },
    )
    _exec_operator_script(
        isolated_provisioning_db.engine,
        "phase_4c_provision_staff.sql",
        {
            "app.allow_staff_provisioning": "true",
            "app.target_user_id": str(supervisor_b),
            "app.target_department_id": "D002",
            "app.target_department_role": "SUPERVISOR",
        },
    )
    # Valid Unicode Marathi & Hindi display names during provisioning
    _exec_operator_script(
        isolated_provisioning_db.engine,
        "phase_4c_provision_staff.sql",
        {
            "app.allow_staff_provisioning": "true",
            "app.target_user_id": str(unicode_staff),
            "app.target_department_id": "D001",
            "app.target_department_role": "OFFICER",
            "app.target_display_name": "  संजय पाटील  ",
        },
    )
    _exec_operator_script(
        isolated_provisioning_db.engine,
        "phase_4c_provision_staff.sql",
        {
            "app.allow_staff_provisioning": "true",
            "app.target_user_id": str(hindi_staff),
            "app.target_department_id": "D002",
            "app.target_department_role": "SUPERVISOR",
            "app.target_display_name": "आयशा शेख",
        },
    )

    # Idempotent re-run with matching display name preserves timestamps; differing name fails closed
    with isolated_provisioning_db.engine.connect() as conn:
        prof_ts_before, mem_ts_before = conn.execute(
            text(
                "SELECT p.updated_at, m.updated_at "
                "FROM app.profiles p JOIN app.department_memberships m ON m.user_id = p.id "
                "WHERE p.id = :id AND m.department_id = 'D001'"
            ),
            {"id": unicode_staff},
        ).one()
    _exec_operator_script(
        isolated_provisioning_db.engine,
        "phase_4c_provision_staff.sql",
        {
            "app.allow_staff_provisioning": "true",
            "app.target_user_id": str(unicode_staff),
            "app.target_department_id": "D001",
            "app.target_department_role": "OFFICER",
            "app.target_display_name": "संजय पाटील",
        },
    )
    with isolated_provisioning_db.engine.connect() as conn:
        prof_ts_after, mem_ts_after, stored_name = conn.execute(
            text(
                "SELECT p.updated_at, m.updated_at, p.display_name "
                "FROM app.profiles p JOIN app.department_memberships m ON m.user_id = p.id "
                "WHERE p.id = :id AND m.department_id = 'D001'"
            ),
            {"id": unicode_staff},
        ).one()
    assert stored_name == "संजय पाटील"
    assert prof_ts_before == prof_ts_after
    assert mem_ts_before == mem_ts_after

    # Differing display name cannot silently overwrite existing name
    before_overwrite = _snapshot_state(isolated_provisioning_db.engine)
    with pytest.raises(SQLAlchemyError):
        _exec_operator_script(
            isolated_provisioning_db.engine,
            "phase_4c_provision_staff.sql",
            {
                "app.allow_staff_provisioning": "true",
                "app.target_user_id": str(unicode_staff),
                "app.target_department_id": "D002",
                "app.target_department_role": "OFFICER",
                "app.target_display_name": "Overwritten Name",
            },
        )
    assert _snapshot_state(isolated_provisioning_db.engine) == before_overwrite

    # Invalid display names (too short, blank, >120 chars, control chars) rejected without partial promotion
    for bad_name in ("A", "   ", "X" * 121, "Bad\nName"):
        with pytest.raises(SQLAlchemyError):
            _exec_operator_script(
                isolated_provisioning_db.engine,
                "phase_4c_provision_staff.sql",
                {
                    "app.allow_staff_provisioning": "true",
                    "app.target_user_id": str(citizen_user),
                    "app.target_department_id": "D001",
                    "app.target_department_role": "OFFICER",
                    "app.target_display_name": bad_name,
                },
            )
    assert _snapshot_state(isolated_provisioning_db.engine) == before_overwrite

    # Multi-department assignment for Officer A (D002 OFFICER)
    _exec_operator_script(
        isolated_provisioning_db.engine,
        "phase_4c_provision_staff.sql",
        {
            "app.allow_staff_provisioning": "true",
            "app.target_user_id": str(officer_a),
            "app.target_department_id": "D002",
            "app.target_department_role": "OFFICER",
        },
    )

    # Mandatory negative fault-injection matrix (cases 1-20, 23-24) verifying exact state preservation!
    baseline_snapshot = _snapshot_state(isolated_provisioning_db.engine)

    negative_runs: list[tuple[str, dict[str, str]]] = [
        # 1-4: Missing/blank department ID or role in provision
        ("phase_4c_provision_staff.sql", {"app.allow_staff_provisioning": "true", "app.target_user_id": str(citizen_user), "app.target_department_role": "OFFICER"}),
        ("phase_4c_provision_staff.sql", {"app.allow_staff_provisioning": "true", "app.target_user_id": str(citizen_user), "app.target_department_id": "   ", "app.target_department_role": "OFFICER"}),
        ("phase_4c_provision_staff.sql", {"app.allow_staff_provisioning": "true", "app.target_user_id": str(citizen_user), "app.target_department_id": "D001"}),
        ("phase_4c_provision_staff.sql", {"app.allow_staff_provisioning": "true", "app.target_user_id": str(citizen_user), "app.target_department_id": "D001", "app.target_department_role": "   "}),
        # 5-7, 24: Role change missing expected_current_role, requested_new_role, department_id
        ("phase_4c_change_department_role.sql", {"app.allow_staff_provisioning": "true", "app.target_user_id": str(officer_a), "app.target_department_id": "D001", "app.requested_new_role": "SUPERVISOR"}),
        ("phase_4c_change_department_role.sql", {"app.allow_staff_provisioning": "true", "app.target_user_id": str(officer_a), "app.target_department_id": "D001", "app.expected_current_role": "OFFICER"}),
        ("phase_4c_change_department_role.sql", {"app.allow_staff_provisioning": "true", "app.target_user_id": str(officer_a), "app.expected_current_role": "OFFICER", "app.requested_new_role": "SUPERVISOR"}),
        # 8: Deactivation without department ID
        ("phase_4c_deactivate_membership.sql", {"app.allow_staff_provisioning": "true", "app.target_user_id": str(officer_a)}),
        # 9-10: Reactivation without department ID or expected role
        ("phase_4c_reactivate_membership.sql", {"app.allow_staff_provisioning": "true", "app.target_user_id": str(officer_a), "app.expected_department_role": "OFFICER"}),
        ("phase_4c_reactivate_membership.sql", {"app.allow_staff_provisioning": "true", "app.target_user_id": str(officer_a), "app.target_department_id": "D001"}),
        # 11-14: Missing, empty, false, invalid authorization flag
        ("phase_4c_provision_staff.sql", {"app.target_user_id": str(citizen_user), "app.target_department_id": "D001", "app.target_department_role": "OFFICER"}),
        ("phase_4c_provision_staff.sql", {"app.allow_staff_provisioning": "", "app.target_user_id": str(citizen_user), "app.target_department_id": "D001", "app.target_department_role": "OFFICER"}),
        ("phase_4c_provision_staff.sql", {"app.allow_staff_provisioning": "false", "app.target_user_id": str(citizen_user), "app.target_department_id": "D001", "app.target_department_role": "OFFICER"}),
        ("phase_4c_provision_staff.sql", {"app.allow_staff_provisioning": "yes", "app.target_user_id": str(citizen_user), "app.target_department_id": "D001", "app.target_department_role": "OFFICER"}),
        # 15-17: Missing, zero, malformed UUID
        ("phase_4c_provision_staff.sql", {"app.allow_staff_provisioning": "true", "app.target_department_id": "D001", "app.target_department_role": "OFFICER"}),
        ("phase_4c_provision_staff.sql", {"app.allow_staff_provisioning": "true", "app.target_user_id": "00000000-0000-0000-0000-000000000000", "app.target_department_id": "D001", "app.target_department_role": "OFFICER"}),
        ("phase_4c_provision_staff.sql", {"app.allow_staff_provisioning": "true", "app.target_user_id": "not-a-uuid", "app.target_department_id": "D001", "app.target_department_role": "OFFICER"}),
        # Unknown auth, missing profile, unknown dept, unsupported role, admin, inactive
        ("phase_4c_provision_staff.sql", {"app.allow_staff_provisioning": "true", "app.target_user_id": str(unknown_auth_user), "app.target_department_id": "D001", "app.target_department_role": "OFFICER"}),
        ("phase_4c_provision_staff.sql", {"app.allow_staff_provisioning": "true", "app.target_user_id": str(missing_profile_auth), "app.target_department_id": "D001", "app.target_department_role": "OFFICER"}),
        ("phase_4c_provision_staff.sql", {"app.allow_staff_provisioning": "true", "app.target_user_id": str(citizen_user), "app.target_department_id": "D999", "app.target_department_role": "OFFICER"}),
        ("phase_4c_provision_staff.sql", {"app.allow_staff_provisioning": "true", "app.target_user_id": str(citizen_user), "app.target_department_id": "D001", "app.target_department_role": "ADMIN"}),
        ("phase_4c_provision_staff.sql", {"app.allow_staff_provisioning": "true", "app.target_user_id": str(admin_user), "app.target_department_id": "D001", "app.target_department_role": "OFFICER"}),
        ("phase_4c_provision_staff.sql", {"app.allow_staff_provisioning": "true", "app.target_user_id": str(inactive_user), "app.target_department_id": "D001", "app.target_department_role": "OFFICER"}),
    ]

    for script_name, params in negative_runs:
        with pytest.raises(SQLAlchemyError):
            _exec_operator_script(isolated_provisioning_db.engine, script_name, params)
        assert _snapshot_state(isolated_provisioning_db.engine) == baseline_snapshot

    # 18-20 & 23: Stale session-level GUCs (auth flag, dept D001, role OFFICER, target UUID) are reset by Step 1!
    with isolated_provisioning_db.engine.connect().execution_options(
        isolation_level="AUTOCOMMIT",
        no_parameters=True,
    ) as stale_conn:
        try:
            stale_conn.execute(
                text(
                    "SELECT "
                    "pg_catalog.set_config('app.allow_staff_provisioning', 'true', false), "
                    "pg_catalog.set_config('app.target_user_id', :uid, false), "
                    "pg_catalog.set_config('app.target_department_id', 'D001', false), "
                    "pg_catalog.set_config('app.target_department_role', 'OFFICER', false)"
                ),
                {"uid": str(citizen_user)},
            )
            # Execute the UNEDITED provision script verbatim on the same connection
            unedited_sql = (ADMIN_SQL_DIR / "phase_4c_provision_staff.sql").read_text(encoding="utf-8")
            with pytest.raises(SQLAlchemyError):
                stale_conn.exec_driver_sql(unedited_sql)
            try:
                stale_conn.exec_driver_sql("ROLLBACK;")
            except Exception:
                pass
            # Also preview with stale session values returns REJECTED_MISSING_USER_ID
            cur = stale_conn.connection.cursor()
            try:
                cur.execute((ADMIN_SQL_DIR / "phase_4c_preview_staff.sql").read_text(encoding="utf-8"))
                while cur.description is None:
                    cur.nextset()
                cols = [c.name for c in cur.description]
                preview_stale = dict(zip(cols, cur.fetchone()))
                assert preview_stale["eligibility_status"] == "REJECTED_MISSING_USER_ID"
            finally:
                cur.close()
        finally:
            stale_conn.exec_driver_sql(
                "SELECT pg_catalog.set_config(k, '', false) "
                "FROM unnest(ARRAY['app.allow_staff_provisioning','app.target_user_id','app.target_department_id','app.target_department_role']) AS k;"
            )
    assert _snapshot_state(isolated_provisioning_db.engine) == baseline_snapshot

    # Valid promotion, demotion, deactivation, reactivation, and /api/v1/auth/me check
    _exec_operator_script(
        isolated_provisioning_db.engine,
        "phase_4c_change_department_role.sql",
        {
            "app.allow_staff_provisioning": "true",
            "app.target_user_id": str(officer_a),
            "app.target_department_id": "D001",
            "app.expected_current_role": "OFFICER",
            "app.requested_new_role": "SUPERVISOR",
        },
    )
    _exec_operator_script(
        isolated_provisioning_db.engine,
        "phase_4c_change_department_role.sql",
        {
            "app.allow_staff_provisioning": "true",
            "app.target_user_id": str(officer_a),
            "app.target_department_id": "D001",
            "app.expected_current_role": "SUPERVISOR",
            "app.requested_new_role": "OFFICER",
        },
    )
    _exec_operator_script(
        isolated_provisioning_db.engine,
        "phase_4c_deactivate_membership.sql",
        {
            "app.allow_staff_provisioning": "true",
            "app.target_user_id": str(officer_a),
            "app.target_department_id": "D001",
        },
    )

    priv = ec.generate_private_key(ec.SECP256R1())
    pub_jwk = json.loads(ECAlgorithm.to_jwk(priv.public_key()))
    pub_jwk.update({"kid": "pg-prov-kid", "use": "sig", "alg": "ES256"})
    settings = Settings(
        _env_file=None,
        supabase_url="https://synthetic-project.supabase.co",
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
    SessionLocal = sessionmaker(bind=isolated_provisioning_db.engine)

    def _repo_dep():
        session = SessionLocal()
        try:
            session.execute(text("SET TRANSACTION READ ONLY"))
            yield IdentityRepository(session)
        finally:
            session.close()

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
            },
            priv,
            algorithm="ES256",
            headers={"kid": "pg-prov-kid"},
        )

    prev = dict(app.dependency_overrides)
    app.dependency_overrides[auth_dependencies.get_jwt_verifier] = lambda: verifier
    app.dependency_overrides[auth_dependencies.get_identity_repository] = _repo_dep
    try:
        client = TestClient(app)
        me_deact = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {_sign(officer_a)}"})
        assert me_deact.status_code == 200
        assert me_deact.json()["display_name"] == "Officer Alpha"
        assert me_deact.json()["department_memberships"] == [
            {"department_id": "D002", "department_role": "OFFICER"}
        ]

        _exec_operator_script(
            isolated_provisioning_db.engine,
            "phase_4c_reactivate_membership.sql",
            {
                "app.allow_staff_provisioning": "true",
                "app.target_user_id": str(officer_a),
                "app.target_department_id": "D001",
                "app.expected_department_role": "OFFICER",
            },
        )
        me_react = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {_sign(officer_a)}"})
        assert me_react.status_code == 200
        assert me_react.json()["department_memberships"] == [
            {"department_id": "D001", "department_role": "OFFICER"},
            {"department_id": "D002", "department_role": "OFFICER"},
        ]

        # /api/v1/auth/me exposes Unicode display_name accurately
        me_uni = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {_sign(unicode_staff)}"})
        assert me_uni.status_code == 200
        assert me_uni.json()["display_name"] == "संजय पाटील"
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(prev)

    assert isolated_provisioning_db.engine.pool.checkedout() == 0
