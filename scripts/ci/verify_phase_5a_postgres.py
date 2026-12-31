"""Disposability, preservation, SQL, JUnit, and summary helpers for Phase 5A PostgreSQL CI.

Executes exclusively against validated local/service PostgreSQL 17 test targets.
Never reads credentials files or prints connection URLs, passwords, raw complaint
text, or personal identifiers.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import UTC, datetime
import hashlib
import json
import os
from pathlib import Path
import sys
from typing import Any
from urllib.parse import urlparse
import uuid
import xml.etree.ElementTree as ET

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from backend.tests.grievance_db_support import (
    EXPECTED_GRIEVANCE_DB_HOST,
    EXPECTED_GRIEVANCE_MARKER,
    EXPECTED_GRIEVANCE_DB_NAME,
    EXPECTED_GRIEVANCE_DB_PORT,
    EXPECTED_GRIEVANCE_DB_USER,
    VERIFICATION_5A_SQL_PATH,
    validate_disposable_grievance_bootstrap,
)


CI_CITIZEN_ID = uuid.UUID("5a000000-0000-4000-8000-000000000001")
CI_STAFF_ID = uuid.UUID("5a000000-0000-4000-8000-000000000002")
CI_MEMBERSHIP_ID = uuid.UUID("5a000000-0000-4000-8000-000000000003")
CI_REGULAR_GRIEVANCE_ID = uuid.UUID("5a000000-0000-4000-8000-000000000011")
CI_SENSITIVE_GRIEVANCE_ID = uuid.UUID("5a000000-0000-4000-8000-000000000012")
CI_REGULAR_EVENT_ID = uuid.UUID("5a000000-0000-4000-8000-000000000021")
CI_SENSITIVE_EVENT_ID = uuid.UUID("5a000000-0000-4000-8000-000000000022")

REQUIRED_SQL_SCHEMA_ZERO_FIELDS = (
    "bad_columns",
    "invalid_checks",
    "invalid_indexes",
    "invalid_triggers",
    "invalid_functions",
    "missing_roles",
    "rls_disabled_tables",
    "unexpected_policies",
    "exposed_table_privileges",
    "exposed_column_privileges",
)

REQUIRED_SQL_DATA_ZERO_FIELDS = (
    "missing_citizens",
    "orphan_events",
    "missing_initial_events",
    "invalid_sla_rows",
    "policy_violations",
    "invalid_event_rows",
)


@dataclass(frozen=True)
class JUnitSuiteResult:
    """Normalized JUnit XML suite statistics."""

    label: str
    path: str
    tests: int
    failures: int
    errors: int
    skipped: int

    @property
    def passed(self) -> int:
        return max(0, self.tests - self.failures - self.errors - self.skipped)

    @property
    def ok(self) -> bool:
        return self.tests > 0 and self.failures == 0 and self.errors == 0 and self.skipped == 0


def _sha256_digest(rows: list[tuple[Any, ...]]) -> str:
    payload = json.dumps([[str(col) for col in row] for row in rows], separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def validate_stage_on_connection(
    conn: Any,
    *,
    stage: str = "post-marker",
) -> dict[str, Any]:
    """Validate pre-marker, post-marker, or identity-ready database state on an active connection."""
    if stage not in {"pre-marker", "post-marker", "identity-ready"}:
        raise ValueError(f"Unsupported preflight stage: {stage}")

    row = conn.execute(
        text(
            "SELECT current_database(), current_user, "
            "current_setting('server_version_num')::integer, "
            "EXISTS (SELECT 1 FROM pg_available_extensions WHERE name = 'vector')"
        )
    ).one()
    current_db, current_user, version_num, has_pgvector = row
    if current_db != EXPECTED_GRIEVANCE_DB_NAME or current_user != EXPECTED_GRIEVANCE_DB_USER:
        raise RuntimeError("Connected PostgreSQL session identity mismatch.")
    if not (170000 <= int(version_num) < 180000):
        raise RuntimeError(f"Expected PostgreSQL 17, found server_version_num={version_num}.")
    if not has_pgvector:
        raise RuntimeError("pgvector ('vector' extension) is not available on the PostgreSQL 17 service.")

    info: dict[str, Any] = {
        "database": current_db,
        "user": current_user,
        "server_version_num": int(version_num),
        "pgvector_available": bool(has_pgvector),
        "stage": stage,
    }
    if stage == "pre-marker":
        return info

    marker_rel = conn.execute(
        text("SELECT pg_catalog.to_regclass('app.test_environment_marker')")
    ).scalar_one_or_none()
    if marker_rel is None:
        raise RuntimeError("Required marker relation app.test_environment_marker is missing.")

    has_marker_col = bool(
        conn.execute(
            text(
                "SELECT EXISTS ("
                "SELECT 1 FROM pg_catalog.pg_attribute "
                "WHERE attrelid = pg_catalog.to_regclass('app.test_environment_marker') "
                "AND attname = 'marker' AND attnum > 0 AND NOT attisdropped)"
            )
        ).scalar_one()
    )
    if not has_marker_col:
        raise RuntimeError("Required column 'marker' missing on app.test_environment_marker.")

    markers = list(
        conn.execute(text("SELECT marker FROM app.test_environment_marker ORDER BY marker"))
        .scalars()
        .all()
    )
    if markers != [EXPECTED_GRIEVANCE_MARKER]:
        raise RuntimeError(
            "Expected exactly one verified disposable environment marker matching "
            f"'{EXPECTED_GRIEVANCE_MARKER}', got {len(markers)} row(s)."
        )

    prereqs = conn.execute(
        text(
            "SELECT "
            "to_regclass('auth.users') IS NOT NULL, "
            "to_regclass('app.talukas') IS NOT NULL, "
            "to_regclass('app.department_directory') IS NOT NULL, "
            "to_regclass('app.grievance_category_master') IS NOT NULL, "
            "to_regclass('app.mock_grievance_history') IS NOT NULL, "
            "EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'anon'), "
            "EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'authenticated'), "
            "to_regclass('app.profiles') IS NOT NULL, "
            "to_regclass('app.department_memberships') IS NOT NULL"
        )
    ).one()
    if not all(prereqs[:7]):
        raise RuntimeError("Required bootstrap tables or client roles are missing after init_grievance_test.sql.")

    counts = conn.execute(
        text(
            "SELECT "
            "(SELECT COUNT(*) FROM app.talukas), "
            "(SELECT COUNT(*) FROM app.department_directory), "
            "(SELECT COUNT(*) FROM app.grievance_category_master), "
            "(SELECT COUNT(*) FROM app.mock_grievance_history)"
        )
    ).one()
    info["reference_counts"] = {
        "talukas": int(counts[0]),
        "departments": int(counts[1]),
        "categories": int(counts[2]),
        "mock_history": int(counts[3]),
    }
    if info["reference_counts"] != {
        "talukas": 16,
        "departments": 20,
        "categories": 30,
        "mock_history": 800,
    }:
        raise RuntimeError("Unexpected bootstrap reference table counts after init_grievance_test.sql.")

    identity_present = bool(prereqs[7] and prereqs[8])
    info["identity_tables_present"] = identity_present

    if stage == "identity-ready":
        if not identity_present:
            raise RuntimeError("Identity tables app.profiles / app.department_memberships missing after migration 004.")
        trig_ok = bool(
            conn.execute(
                text(
                    "SELECT EXISTS ("
                    "SELECT 1 FROM pg_catalog.pg_trigger t "
                    "JOIN pg_catalog.pg_proc p ON p.oid = t.tgfoid "
                    "JOIN pg_catalog.pg_namespace pn ON pn.oid = p.pronamespace "
                    "WHERE t.tgrelid = pg_catalog.to_regclass('auth.users') "
                    "AND NOT t.tgisinternal "
                    "AND t.tgenabled IN ('O', 'A') "
                    "AND pn.nspname = 'app' "
                    "AND p.proname = 'provision_auth_profile')"
                )
            ).scalar_one()
        )
        if not trig_ok:
            raise RuntimeError("Auth signup provisioning trigger on auth.users is missing or disabled.")
        info["identity_trigger_present"] = True

    return info


def validate_ci_environment(
    *,
    require_post_marker: bool = True,
    stage: str | None = None,
) -> tuple[Engine, dict[str, Any]]:
    """Validate that TEST_DATABASE_URL points solely to a disposable PG 17 test service."""
    resolved_stage = stage or ("post-marker" if require_post_marker else "pre-marker")
    if os.getenv("TEST_DISPOSABLE_MUTATION", "").strip().lower() != "true":
        raise RuntimeError("TEST_DISPOSABLE_MUTATION must equal 'true' for Phase 5A PostgreSQL CI.")

    marker_env = os.getenv("TEST_DATABASE_MARKER", "").strip()
    if marker_env != EXPECTED_GRIEVANCE_MARKER:
        raise RuntimeError(
            f"TEST_DATABASE_MARKER must equal '{EXPECTED_GRIEVANCE_MARKER}'."
        )

    for forbidden_env in ("SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY", "SUPABASE_JWT_SECRET"):
        if os.getenv(forbidden_env, "").strip():
            raise RuntimeError(f"Hosted credential env '{forbidden_env}' must not be set in Phase 5A CI.")

    database_url = os.getenv("DATABASE_URL", "").strip()
    if database_url:
        parsed_db = urlparse(database_url)
        if parsed_db.hostname not in {EXPECTED_GRIEVANCE_DB_HOST, "localhost"} or "supabase" in database_url.lower():
            raise RuntimeError("DATABASE_URL is unexpectedly set to a non-disposable target.")

    raw_url = os.getenv("TEST_DATABASE_URL", "").strip()
    if not raw_url:
        raise RuntimeError("TEST_DATABASE_URL must be set for Phase 5A PostgreSQL CI.")

    parsed = urlparse(raw_url)
    if parsed.scheme not in {"postgresql+psycopg", "postgresql"}:
        raise RuntimeError("TEST_DATABASE_URL must use a PostgreSQL driver scheme.")
    if parsed.query or parsed.fragment:
        raise RuntimeError("TEST_DATABASE_URL must not contain query parameters or fragments.")
    if parsed.hostname != EXPECTED_GRIEVANCE_DB_HOST or "supabase" in raw_url.lower():
        raise RuntimeError(
            f"TEST_DATABASE_URL host must be '{EXPECTED_GRIEVANCE_DB_HOST}'."
        )
    if parsed.port != EXPECTED_GRIEVANCE_DB_PORT:
        raise RuntimeError(
            f"TEST_DATABASE_URL port must be {EXPECTED_GRIEVANCE_DB_PORT}."
        )
    if parsed.path.lstrip("/") != EXPECTED_GRIEVANCE_DB_NAME:
        raise RuntimeError(
            f"TEST_DATABASE_URL database must be '{EXPECTED_GRIEVANCE_DB_NAME}'."
        )
    if parsed.username != EXPECTED_GRIEVANCE_DB_USER:
        raise RuntimeError(
            f"TEST_DATABASE_URL username must be '{EXPECTED_GRIEVANCE_DB_USER}'."
        )

    engine = create_engine(
        raw_url,
        pool_pre_ping=True,
        connect_args={"connect_timeout": 5},
    )
    try:
        with engine.connect() as conn:
            info = validate_stage_on_connection(conn, stage=resolved_stage)
        if resolved_stage in {"post-marker", "identity-ready"}:
            bootstrap = validate_disposable_grievance_bootstrap()
            bootstrap.engine.dispose()
        return engine, info
    except Exception:
        engine.dispose()
        raise


def capture_fingerprint(engine: Engine) -> dict[str, Any]:
    """Capture a sanitized, deterministic fingerprint of database state and security posture."""
    with engine.connect() as conn:
        db_name, version_num = conn.execute(
            text("SELECT current_database(), current_setting('server_version_num')::integer")
        ).one()

        counts: dict[str, int] = {}
        digests: dict[str, str] = {}

        base_tables = (
            ("auth_users", "auth.users", "SELECT id::text FROM auth.users ORDER BY id"),
            ("talukas", "app.talukas", "SELECT name FROM app.talukas ORDER BY name"),
            (
                "department_directory",
                "app.department_directory",
                "SELECT department_id, department_name FROM app.department_directory ORDER BY department_id",
            ),
            (
                "grievance_category_master",
                "app.grievance_category_master",
                "SELECT category_id, responsible_department_id, sla_days, sensitive, "
                "identity_hiding, default_priority, auto_resolution_allowed "
                "FROM app.grievance_category_master ORDER BY category_id",
            ),
            (
                "mock_grievance_history",
                "app.mock_grievance_history",
                "SELECT grievance_id FROM app.mock_grievance_history ORDER BY grievance_id",
            ),
        )
        for key, reg, query in base_tables:
            counts[key] = int(conn.execute(text(f"SELECT COUNT(*) FROM {reg}")).scalar_one())
            digests[key] = _sha256_digest(conn.execute(text(query)).fetchall())

        has_profiles = bool(conn.execute(text("SELECT to_regclass('app.profiles') IS NOT NULL")).scalar_one())
        has_memberships = bool(
            conn.execute(text("SELECT to_regclass('app.department_memberships') IS NOT NULL")).scalar_one()
        )
        if has_profiles:
            counts["profiles"] = int(conn.execute(text("SELECT COUNT(*) FROM app.profiles")).scalar_one())
            digests["profiles"] = _sha256_digest(
                conn.execute(
                    text(
                        "SELECT id::text, platform_role, preferred_language, coalesce(taluka_name, ''), "
                        "is_active FROM app.profiles ORDER BY id"
                    )
                ).fetchall()
            )
        if has_memberships:
            counts["department_memberships"] = int(
                conn.execute(text("SELECT COUNT(*) FROM app.department_memberships")).scalar_one()
            )
            digests["department_memberships"] = _sha256_digest(
                conn.execute(
                    text(
                        "SELECT id::text, user_id::text, department_id, department_role, is_active "
                        "FROM app.department_memberships ORDER BY id"
                    )
                ).fetchall()
            )

        has_embeddings = bool(
            conn.execute(text("SELECT to_regclass('app.grievance_history_embeddings') IS NOT NULL")).scalar_one()
        )
        if has_embeddings:
            counts["grievance_history_embeddings"] = int(
                conn.execute(text("SELECT COUNT(*) FROM app.grievance_history_embeddings")).scalar_one()
            )

        has_grievances = bool(conn.execute(text("SELECT to_regclass('app.grievances') IS NOT NULL")).scalar_one())
        has_events = bool(
            conn.execute(text("SELECT to_regclass('app.grievance_events') IS NOT NULL")).scalar_one()
        )
        phase5a_posture: dict[str, Any] = {
            "tables_present": bool(has_grievances and has_events),
            "embeddings_table_present": has_embeddings,
        }
        if has_grievances and has_events:
            counts["grievances"] = int(conn.execute(text("SELECT COUNT(*) FROM app.grievances")).scalar_one())
            counts["grievance_events"] = int(
                conn.execute(text("SELECT COUNT(*) FROM app.grievance_events")).scalar_one()
            )
            digests["grievances"] = _sha256_digest(
                conn.execute(
                    text(
                        "SELECT id::text, tracking_number, citizen_id::text, category_id, "
                        "department_id, coalesce(taluka_name, ''), status, priority, sla_days, "
                        "submitted_at::text, sla_due_at::text, is_sensitive, identity_hiding, "
                        "auto_resolution_allowed, version, coalesce(idempotency_key::text, ''), "
                        "md5(title || '|' || description || '|' || coalesce(location_description, '')) "
                        "FROM app.grievances ORDER BY id"
                    )
                ).fetchall()
            )
            digests["grievance_events"] = _sha256_digest(
                conn.execute(
                    text(
                        "SELECT id::text, grievance_id::text, event_type, coalesce(previous_status, ''), "
                        "new_status, actor_type, coalesce(actor_user_id::text, ''), event_sequence, "
                        "citizen_visible, md5(metadata::text) "
                        "FROM app.grievance_events ORDER BY grievance_id, event_sequence"
                    )
                ).fetchall()
            )
            phase5a_posture["triggers_digest"] = _sha256_digest(
                conn.execute(
                    text(
                        "SELECT c.relname, t.tgname, t.tgenabled::text, pg_get_triggerdef(t.oid) "
                        "FROM pg_trigger t "
                        "JOIN pg_class c ON c.oid = t.tgrelid "
                        "JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "WHERE n.nspname = 'app' AND c.relname IN ('grievances', 'grievance_events') "
                        "AND NOT t.tgisinternal ORDER BY c.relname, t.tgname"
                    )
                ).fetchall()
            )
            phase5a_posture["indexes_digest"] = _sha256_digest(
                conn.execute(
                    text(
                        "SELECT tablename, indexname, indexdef FROM pg_indexes "
                        "WHERE schemaname = 'app' AND tablename IN ('grievances', 'grievance_events') "
                        "ORDER BY tablename, indexname"
                    )
                ).fetchall()
            )
            phase5a_posture["constraints_digest"] = _sha256_digest(
                conn.execute(
                    text(
                        "SELECT c.relname, con.conname, con.contype::text, pg_get_constraintdef(con.oid) "
                        "FROM pg_constraint con "
                        "JOIN pg_class c ON c.oid = con.conrelid "
                        "JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "WHERE n.nspname = 'app' AND c.relname IN ('grievances', 'grievance_events') "
                        "ORDER BY c.relname, con.conname"
                    )
                ).fetchall()
            )
            phase5a_posture["rls_digest"] = _sha256_digest(
                conn.execute(
                    text(
                        "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity, "
                        "(SELECT COUNT(*) FROM pg_policies pol WHERE pol.schemaname = 'app' AND pol.tablename = c.relname) "
                        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "WHERE n.nspname = 'app' AND c.relname IN ('grievances', 'grievance_events') "
                        "ORDER BY c.relname"
                    )
                ).fetchall()
            )
            phase5a_posture["privileges_digest"] = _sha256_digest(
                conn.execute(
                    text(
                        "SELECT r.rolname, t.tbl, p.priv, has_table_privilege(r.rolname, t.tbl, p.priv) "
                        "FROM (VALUES ('anon'), ('authenticated')) AS r(rolname) "
                        "CROSS JOIN (VALUES ('app.grievances'), ('app.grievance_events')) AS t(tbl) "
                        "CROSS JOIN (VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('DELETE'), ('TRUNCATE'), ('REFERENCES'), ('TRIGGER')) AS p(priv) "
                        "ORDER BY 1, 2, 3"
                    )
                ).fetchall()
            )

        synthetic_roles = [
            row[0]
            for row in conn.execute(
                text(
                    "SELECT rolname FROM pg_roles "
                    "WHERE rolname LIKE 'syn!_%' ESCAPE '!' OR rolname LIKE 'nyay!_griev!_%' ESCAPE '!' "
                    "ORDER BY rolname"
                )
            ).fetchall()
        ]
        unexpected_child_dbs = [
            row[0]
            for row in conn.execute(
                text(
                    "SELECT datname FROM pg_database "
                    "WHERE datname LIKE 'nyay!_grievance!_session!_%' ESCAPE '!' "
                    "ORDER BY datname"
                )
            ).fetchall()
        ]
        idle_in_tx = int(
            conn.execute(
                text(
                    "SELECT COUNT(*) FROM pg_stat_activity "
                    "WHERE datname = current_database() AND pid <> pg_backend_pid() "
                    "AND state = 'idle in transaction'"
                )
            ).scalar_one()
        )

    return {
        "database": db_name,
        "server_version_num": int(version_num),
        "counts": counts,
        "digests": digests,
        "phase5a_posture": phase5a_posture,
        "synthetic_roles": synthetic_roles,
        "unexpected_child_dbs": unexpected_child_dbs,
        "idle_in_transaction_count": idle_in_tx,
    }


def compare_fingerprints(
    baseline: dict[str, Any],
    current: dict[str, Any],
    *,
    scope: str = "full",
) -> list[str]:
    """Return a list of sanitized mismatch messages between baseline and current fingerprints."""
    diffs: list[str] = []
    if scope not in {"shared", "full"}:
        raise ValueError("scope must be 'shared' or 'full'")

    if current.get("database") != baseline.get("database"):
        diffs.append(f"database mismatch: {baseline.get('database')} != {current.get('database')}")

    if current.get("synthetic_roles"):
        diffs.append(f"leaked synthetic roles: {current['synthetic_roles']}")
    if current.get("unexpected_child_dbs"):
        diffs.append(f"leaked isolated child databases: {current['unexpected_child_dbs']}")
    if int(current.get("idle_in_transaction_count", 0)) != 0:
        diffs.append(f"unexpected idle-in-transaction sessions: {current['idle_in_transaction_count']}")

    shared_keys = (
        "auth_users",
        "talukas",
        "department_directory",
        "grievance_category_master",
        "mock_grievance_history",
        "profiles",
        "department_memberships",
        "grievance_history_embeddings",
    )
    keys_to_check = shared_keys if scope == "shared" else (*shared_keys, "grievances", "grievance_events")

    base_counts = baseline.get("counts", {})
    curr_counts = current.get("counts", {})
    base_digests = baseline.get("digests", {})
    curr_digests = current.get("digests", {})

    for key in keys_to_check:
        if key in base_counts and curr_counts.get(key) != base_counts.get(key):
            diffs.append(f"row count mismatch for '{key}': baseline={base_counts.get(key)}, current={curr_counts.get(key)}")
        if key in base_digests and curr_digests.get(key) != base_digests.get(key):
            diffs.append(f"content digest mismatch for '{key}'")

    if scope == "full":
        if baseline.get("phase5a_posture") != current.get("phase5a_posture"):
            diffs.append("phase5a schema/security posture digest changed")

    return diffs


def seed_preservation_fixture(engine: Engine) -> dict[str, Any]:
    """Insert deterministic non-colliding synthetic preservation records after migration 006."""
    submitted_at = datetime(2026, 4, 1, 10, 0, 0, tzinfo=UTC)
    with engine.begin() as conn:
        taluka = conn.execute(text("SELECT name FROM app.talukas ORDER BY name LIMIT 1")).scalar_one()
        reg_cat = conn.execute(
            text(
                "SELECT category_id, responsible_department_id, sla_days, sensitive, "
                "identity_hiding, default_priority, auto_resolution_allowed "
                "FROM app.grievance_category_master "
                "WHERE sensitive IS FALSE AND identity_hiding IS FALSE "
                "ORDER BY category_id LIMIT 1"
            )
        ).mappings().one()
        sens_cat = conn.execute(
            text(
                "SELECT category_id, responsible_department_id, sla_days, sensitive, "
                "identity_hiding, default_priority, auto_resolution_allowed "
                "FROM app.grievance_category_master "
                "WHERE sensitive IS TRUE "
                "ORDER BY category_id LIMIT 1"
            )
        ).mappings().one()

        for uid, email in (
            (CI_CITIZEN_ID, "ci-citizen-preservation@example.invalid"),
            (CI_STAFF_ID, "ci-staff-preservation@example.invalid"),
        ):
            conn.execute(
                text(
                    "INSERT INTO auth.users (id, email) VALUES (:id, :email) "
                    "ON CONFLICT (id) DO NOTHING"
                ),
                {"id": uid, "email": email},
            )

        conn.execute(
            text(
                "UPDATE app.profiles "
                "SET display_name = 'CI Preservation Citizen', preferred_language = 'en', "
                "taluka_name = :taluka, platform_role = 'CITIZEN', is_active = true "
                "WHERE id = :uid"
            ),
            {"uid": CI_CITIZEN_ID, "taluka": taluka},
        )
        conn.execute(
            text(
                "UPDATE app.profiles "
                "SET display_name = 'CI Preservation Officer', preferred_language = 'mr', "
                "taluka_name = :taluka, platform_role = 'STAFF', is_active = true "
                "WHERE id = :uid"
            ),
            {"uid": CI_STAFF_ID, "taluka": taluka},
        )
        conn.execute(
            text(
                "INSERT INTO app.department_memberships "
                "(id, user_id, department_id, department_role, is_active) "
                "VALUES (:mid, :uid, :dept, 'OFFICER', true) "
                "ON CONFLICT (user_id, department_id) DO NOTHING"
            ),
            {
                "mid": CI_MEMBERSHIP_ID,
                "uid": CI_STAFF_ID,
                "dept": reg_cat["responsible_department_id"],
            },
        )

        fixtures = (
            (
                CI_REGULAR_GRIEVANCE_ID,
                CI_REGULAR_EVENT_ID,
                "NYAY-2026-CIPRESERVE01",
                "CI synthetic regular preservation grievance",
                "Synthetic baseline grievance record used strictly to detect unintended deletions.",
                reg_cat,
                bool(reg_cat["auto_resolution_allowed"]),
            ),
            (
                CI_SENSITIVE_GRIEVANCE_ID,
                CI_SENSITIVE_EVENT_ID,
                "NYAY-2026-CIPRESERVE02",
                "CI synthetic sensitive preservation grievance",
                "Synthetic baseline sensitive grievance record used strictly to verify privacy immutability.",
                sens_cat,
                False if (sens_cat["sensitive"] or sens_cat["identity_hiding"]) else bool(sens_cat["auto_resolution_allowed"]),
            ),
        )
        for gid, eid, tracking, title, desc, cat, auto_res in fixtures:
            conn.execute(
                text(
                    "INSERT INTO app.grievances ("
                    "id, tracking_number, citizen_id, title, description, original_language, "
                    "category_id, department_id, taluka_name, status, priority, sla_days, "
                    "sla_due_at, is_sensitive, identity_hiding, auto_resolution_allowed, submitted_at"
                    ") VALUES ("
                    ":gid, :tracking, :cid, :title, :desc, 'en', "
                    ":cat_id, :dept_id, :taluka, 'SUBMITTED', :priority, CAST(:sla_days AS integer), "
                    "CAST(:submitted_at AS timestamptz) + (CAST(:sla_days AS integer) * interval '24 hours'), "
                    ":is_sensitive, :identity_hiding, :auto_res, CAST(:submitted_at AS timestamptz)"
                    ") ON CONFLICT (id) DO NOTHING"
                ),
                {
                    "gid": gid,
                    "tracking": tracking,
                    "cid": CI_CITIZEN_ID,
                    "title": title,
                    "desc": desc,
                    "cat_id": cat["category_id"],
                    "dept_id": cat["responsible_department_id"],
                    "taluka": taluka,
                    "priority": cat["default_priority"],
                    "sla_days": int(cat["sla_days"]),
                    "submitted_at": submitted_at,
                    "is_sensitive": bool(cat["sensitive"]),
                    "identity_hiding": bool(cat["identity_hiding"]),
                    "auto_res": auto_res,
                },
            )
            conn.execute(
                text(
                    "INSERT INTO app.grievance_events ("
                    "id, grievance_id, event_type, new_status, actor_type, actor_user_id, "
                    "event_sequence, citizen_visible, metadata"
                    ") VALUES ("
                    ":eid, :gid, 'SUBMITTED', 'SUBMITTED', 'CITIZEN', :cid, 1, true, '{}'::jsonb"
                    ") ON CONFLICT (grievance_id, event_sequence) DO NOTHING"
                ),
                {"eid": eid, "gid": gid, "cid": CI_CITIZEN_ID},
            )

        totals = conn.execute(
            text(
                "SELECT "
                "(SELECT COUNT(*) FROM app.grievances), "
                "(SELECT COUNT(*) FROM app.grievance_events), "
                "(SELECT COUNT(*) FROM app.profiles)"
            )
        ).one()

    return {
        "seeded_grievances": 2,
        "seeded_events": 2,
        "total_grievances": int(totals[0]),
        "total_events": int(totals[1]),
        "total_profiles": int(totals[2]),
    }


def evaluate_sql_verification(
    engine: Engine,
    sql_path: Path = VERIFICATION_5A_SQL_PATH,
) -> tuple[bool, dict[str, Any], list[str]]:
    """Run phase_5a_grievances.sql in READ ONLY mode and assert all summary booleans/counts."""
    sql_text = sql_path.read_text(encoding="utf-8")
    raw_conn = engine.raw_connection()
    result_sets: list[tuple[list[str], list[tuple[Any, ...]]]] = []
    try:
        raw_conn.autocommit = True
        with raw_conn.cursor() as cur:
            cur.execute(sql_text)
            while True:
                if cur.description is not None:
                    cols = [desc.name for desc in cur.description]
                    rows = cur.fetchall()
                    result_sets.append((cols, rows))
                if not cur.nextset():
                    break
    finally:
        raw_conn.close()

    errors: list[str] = []
    if len(result_sets) < 2:
        return False, {}, ["Expected schema summary and data summary result sets from phase_5a_grievances.sql."]

    schema_cols, schema_rows = result_sets[-2]
    data_cols, data_rows = result_sets[-1]
    if len(schema_rows) != 1 or len(data_rows) != 1:
        return False, {}, ["Unexpected row count in SQL verification summary result sets."]

    schema_summary = dict(zip(schema_cols, schema_rows[0]))
    data_summary = dict(zip(data_cols, data_rows[0]))

    if "phase_5a_schema_and_security_ready" not in schema_summary or "data_integrity_ready" not in data_summary:
        return False, {}, ["SQL verification result sets did not contain expected summary columns."]

    ref_summary: dict[str, Any] = {}
    if len(result_sets) >= 3:
        ref_cols, ref_rows = result_sets[-3]
        if len(ref_rows) == 1:
            candidate_ref = dict(zip(ref_cols, ref_rows[0]))
            if "embeddings_table_present" in candidate_ref:
                ref_summary = candidate_ref

    if schema_summary.get("phase_5a_schema_and_security_ready") is not True:
        errors.append("phase_5a_schema_and_security_ready is not true")
    if schema_summary.get("reference_data_valid") is not True:
        errors.append("reference_data_valid is not true")
    if int(schema_summary.get("valid_fks") if schema_summary.get("valid_fks") is not None else -1) != 6:
        errors.append(f"valid_fks expected 6, got {schema_summary.get('valid_fks')}")
    if int(schema_summary.get("valid_uniques") if schema_summary.get("valid_uniques") is not None else -1) != 3:
        errors.append(f"valid_uniques expected 3, got {schema_summary.get('valid_uniques')}")
    for field in REQUIRED_SQL_SCHEMA_ZERO_FIELDS:
        if field not in schema_summary or schema_summary.get(field) is None or int(schema_summary[field]) != 0:
            errors.append(f"schema field '{field}' expected 0, got {schema_summary.get(field)}")

    if data_summary.get("operational_tables_present") is not True:
        errors.append("operational_tables_present is not true")
    if data_summary.get("data_integrity_ready") is not True:
        errors.append("data_integrity_ready is not true")
    for field in REQUIRED_SQL_DATA_ZERO_FIELDS:
        if field not in data_summary or data_summary.get(field) is None or int(data_summary[field]) != 0:
            errors.append(f"data field '{field}' expected 0, got {data_summary.get(field)}")

    sanitized_summary = {
        "phase_5a_schema_and_security_ready": bool(schema_summary.get("phase_5a_schema_and_security_ready") is True),
        "reference_data_valid": bool(schema_summary.get("reference_data_valid") is True),
        "valid_fks": int(schema_summary.get("valid_fks") or 0),
        "valid_uniques": int(schema_summary.get("valid_uniques") or 0),
        "operational_tables_present": bool(data_summary.get("operational_tables_present") is True),
        "data_integrity_ready": bool(data_summary.get("data_integrity_ready") is True),
        "total_grievances": int(data_summary.get("total_grievances") or 0),
        "total_events": int(data_summary.get("total_events") or 0),
        "embeddings_table_present": ref_summary.get("embeddings_table_present"),
        "embeddings_count": ref_summary.get("embeddings_count"),
        "errors": errors,
    }
    return len(errors) == 0, sanitized_summary, errors


def parse_junit_xml(label: str, xml_path: Path) -> JUnitSuiteResult:
    """Parse pytest JUnit XML output into aggregate test counts."""
    if not xml_path.exists():
        raise FileNotFoundError(f"Expected JUnit XML file does not exist: {xml_path}")
    tree = ET.parse(xml_path)
    root = tree.getroot()

    suites = list(root.findall("testsuite")) if root.tag == "testsuites" else [root]
    if not suites or root.tag not in {"testsuites", "testsuite"}:
        raise ValueError(f"Invalid JUnit XML root element '{root.tag}' in {xml_path}")

    tests = sum(int(s.attrib.get("tests", 0)) for s in suites)
    failures = sum(int(s.attrib.get("failures", 0)) for s in suites)
    errors = sum(int(s.attrib.get("errors", 0)) for s in suites)
    skipped = sum(int(s.attrib.get("skipped", 0)) for s in suites)
    return JUnitSuiteResult(
        label=label,
        path=str(xml_path),
        tests=tests,
        failures=failures,
        errors=errors,
        skipped=skipped,
    )


def evaluate_junit_reports(
    specs: list[tuple[str, Path]],
) -> tuple[bool, list[JUnitSuiteResult], list[str]]:
    """Validate that every required JUnit suite executed >0 tests with 0 failures/errors/skips."""
    results: list[JUnitSuiteResult] = []
    problems: list[str] = []
    for label, path in specs:
        try:
            suite = parse_junit_xml(label, path)
        except (OSError, ET.ParseError, ValueError) as exc:
            problems.append(f"{label}: unreadable JUnit XML ({exc.__class__.__name__})")
            continue
        results.append(suite)
        if suite.tests <= 0:
            problems.append(f"{label}: collected zero tests")
        if suite.failures > 0 or suite.errors > 0:
            problems.append(f"{label}: failures={suite.failures}, errors={suite.errors}")
        if suite.skipped > 0:
            problems.append(f"{label}: unexpected skipped tests={suite.skipped}")
    return len(problems) == 0, results, problems


def render_step_summary(
    *,
    stages: list[dict[str, str]],
    junit_results: list[JUnitSuiteResult],
    sql_initial: dict[str, Any] | None = None,
    sql_final: dict[str, Any] | None = None,
    preservation_ok: bool | None = None,
    verifier_runs: int = 0,
    verifier_passed: bool | None = None,
) -> str:
    """Render sanitized Markdown summary for GITHUB_STEP_SUMMARY."""
    summary = None
    lines = [
        "## Phase 5A — PostgreSQL 17 Verification Summary",
        "",
        f"- **Generated (UTC)**: `{datetime.now(UTC).strftime('%Y-%m-%d %H:%M:%S UTC')}`",
        "- **Database Target**: Disposable PostgreSQL 17 service (`nyay_grievance_test`, local loopback service)",
        "- **Hosted Supabase Connection**: `NONE` (strictly excluded)",
        "",
        "### Verification Stages",
        "",
        "| Stage | Status | Details |",
        "| --- | --- | --- |",
    ]
    for stage in stages:
        lines.append(f"| {stage['name']} | {stage['status']} | {stage['details']} |")

    if summary is not None and not summary.get("not_run"):
        pass
    lines.extend(["", "### Pytest Suite Accounting (JUnit XML)", ""])
    if junit_results:
        lines.extend(
            [
                "| Suite | Total | Passed | Failed | Errors | Skipped | Status |",
                "| --- | ---: | ---: | ---: | ---: | ---: | --- |",
            ]
        )
        for item in junit_results:
            if item.path == "__NOT_RUN__":
                status = "NOT RUN"
            elif item.ok:
                status = "PASS"
            else:
                status = "FAIL"
            lines.append(
                f"| `{item.label}` | {item.tests} | {item.passed} | "
                f"{item.failures} | {item.errors} | {item.skipped} | {status} |"
            )
    else:
        lines.append("_NOT RUN — JUnit XML reports unavailable._")

    lines.extend(["", "### Read-Only SQL & Preservation Checks", ""])
    for label, payload in (("Initial SQL Audit", sql_initial), ("Final SQL Audit", sql_final)):
        if payload is None:
            lines.append(f"- **{label}**: `NOT RUN`")
        else:
            ready = payload.get("phase_5a_schema_and_security_ready") and payload.get("data_integrity_ready")
            lines.append(
                f"- **{label}**: `{'PASS' if ready else 'FAIL'}` "
                f"(schema_ready={payload.get('phase_5a_schema_and_security_ready')}, "
                f"data_ready={payload.get('data_integrity_ready')}, "
                f"grievances={payload.get('total_grievances')}, "
                f"events={payload.get('total_events')})"
            )

    if preservation_ok is None:
        lines.append("- **Preservation & Cleanup Verification**: `NOT RUN`")
    else:
        lines.append(
            f"- **Preservation & Cleanup Verification**: `{'PASS' if preservation_ok else 'FAIL'}`"
        )

    if verifier_passed is None:
        lines.append("- **`verify_grievances --docker` (Repeated Runs)**: `NOT RUN`")
    else:
        lines.append(
            f"- **`verify_grievances --docker` ({verifier_runs} runs)**: `{'PASS' if verifier_passed else 'FAIL'}`"
        )

    lines.append("")
    return "\n".join(lines)


def _cmd_preflight(args: argparse.Namespace) -> int:
    engine, info = validate_ci_environment(stage=args.stage)
    engine.dispose()
    print(json.dumps(info, sort_keys=True))
    return 0


def _cmd_capture_fingerprint(args: argparse.Namespace) -> int:
    engine, _ = validate_ci_environment(require_post_marker=True)
    try:
        fp = capture_fingerprint(engine)
    finally:
        engine.dispose()
    Path(args.output).write_text(json.dumps(fp, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "database": fp["database"],
                "counts": fp["counts"],
                "tables_present": fp["phase5a_posture"]["tables_present"],
            },
            sort_keys=True,
        )
    )
    return 0


def _cmd_compare_fingerprint(args: argparse.Namespace) -> int:
    baseline = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
    engine, _ = validate_ci_environment(require_post_marker=True)
    try:
        current = capture_fingerprint(engine)
    finally:
        engine.dispose()
    diffs = compare_fingerprints(baseline, current, scope=args.scope)
    if args.result_file:
        Path(args.result_file).write_text(
            json.dumps({"label": args.label, "ok": len(diffs) == 0, "diffs": diffs}, indent=2) + "\n",
            encoding="utf-8",
        )
    if diffs:
        for diff in diffs:
            print(f"PRESERVATION FAILURE [{args.label}]: {diff}", file=sys.stderr)
        return 1
    print(json.dumps({"label": args.label, "scope": args.scope, "preserved": True}, sort_keys=True))
    return 0


def _cmd_seed_preservation(_args: argparse.Namespace) -> int:
    engine, _ = validate_ci_environment(require_post_marker=True)
    try:
        summary = seed_preservation_fixture(engine)
    finally:
        engine.dispose()
    print(json.dumps(summary, sort_keys=True))
    return 0


def _cmd_verify_sql(args: argparse.Namespace) -> int:
    engine, _ = validate_ci_environment(require_post_marker=True)
    try:
        ok, summary, errors = evaluate_sql_verification(engine, Path(args.sql_file))
    finally:
        engine.dispose()
    if args.output:
        Path(args.output).write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(summary, sort_keys=True))
    if not ok:
        for err in errors:
            print(f"SQL VERIFICATION FAILURE: {err}", file=sys.stderr)
        return 1
    return 0


def _cmd_check_junit(args: argparse.Namespace) -> int:
    specs: list[tuple[str, Path]] = []
    for raw in args.suite:
        if "=" not in raw:
            raise ValueError(f"Expected label=path for --suite, got '{raw}'")
        label, path_str = raw.split("=", 1)
        specs.append((label.strip(), Path(path_str.strip())))
    ok, results, problems = evaluate_junit_reports(specs)
    payload = {
        "ok": ok,
        "suites": [
            {
                "label": r.label,
                "tests": r.tests,
                "passed": r.passed,
                "failures": r.failures,
                "errors": r.errors,
                "skipped": r.skipped,
                "ok": r.ok,
            }
            for r in results
        ],
        "problems": problems,
    }
    if args.output:
        Path(args.output).write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(payload, sort_keys=True))
    if not ok:
        for problem in problems:
            print(f"JUNIT VALIDATION FAILURE: {problem}", file=sys.stderr)
        return 1
    return 0


def _cmd_write_summary(args: argparse.Namespace) -> int:
    def _load_optional(path_str: str | None) -> dict[str, Any] | None:
        if not path_str:
            return None
        p = Path(path_str)
        if not p.exists():
            return None
        return json.loads(p.read_text(encoding="utf-8"))

    junit_results: list[JUnitSuiteResult] = []
    for raw in args.suite or []:
        label, path_str = raw.split("=", 1)
        p = Path(path_str.strip())
        if p.exists():
            try:
                junit_results.append(parse_junit_xml(label.strip(), p))
            except Exception:
                junit_results.append(JUnitSuiteResult(label=label.strip(), path=str(p), tests=0, failures=0, errors=1, skipped=0))
        else:
            junit_results.append(
                JUnitSuiteResult(label=label.strip(), path="__NOT_RUN__", tests=0, failures=0, errors=0, skipped=0)
            )

    sql_initial = _load_optional(args.sql_initial)
    sql_final = _load_optional(args.sql_final)
    pres = _load_optional(args.preservation_json)
    stages = _load_optional(args.stages_json)
    stage_rows = stages.get("stages", []) if isinstance(stages, dict) else []
    outcome_map = {
        "success": "PASS",
        "failure": "FAIL",
        "skipped": "SKIPPED",
        "cancelled": "CANCELLED",
        "": "NOT RUN",
    }
    for raw_stage in args.stage or []:
        parts = raw_stage.split("=", 2)
        name = parts[0].strip()
        raw_status = parts[1].strip().lower() if len(parts) > 1 else ""
        details = parts[2].strip() if len(parts) > 2 else ""
        stage_rows.append(
            {
                "name": name,
                "status": outcome_map.get(raw_status, raw_status.upper() or "NOT RUN"),
                "details": details or f"outcome={raw_status or 'not_run'}",
            }
        )

    preservation_ok = None if pres is None else bool(pres.get("ok"))
    verifier_info = _load_optional(args.verifier_json)
    verifier_runs = int(verifier_info.get("runs", 0)) if verifier_info else 0
    verifier_passed = None if verifier_info is None else bool(verifier_info.get("ok"))

    markdown = render_step_summary(
        stages=stage_rows,
        junit_results=junit_results,
        sql_initial=sql_initial,
        sql_final=sql_final,
        preservation_ok=preservation_ok,
        verifier_runs=verifier_runs,
        verifier_passed=verifier_passed,
    )
    summary_target = args.output or os.getenv("GITHUB_STEP_SUMMARY", "")
    if summary_target:
        with Path(summary_target).open("a", encoding="utf-8") as fh:
            fh.write(markdown + "\n")
    else:
        print(markdown)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Phase 5A PostgreSQL 17 CI helper")
    sub = parser.add_subparsers(dest="command", required=True)

    p_pre = sub.add_parser("preflight")
    p_pre.add_argument("--stage", choices=("pre-marker", "post-marker", "identity-ready"), default="post-marker")
    p_pre.set_defaults(func=_cmd_preflight)

    p_cap = sub.add_parser("capture-fingerprint")
    p_cap.add_argument("--output", required=True)
    p_cap.set_defaults(func=_cmd_capture_fingerprint)

    p_cmp = sub.add_parser("compare-fingerprint")
    p_cmp.add_argument("--baseline", required=True)
    p_cmp.add_argument("--label", required=True)
    p_cmp.add_argument("--scope", choices=("shared", "full"), default="full")
    p_cmp.add_argument("--result-file", default="")
    p_cmp.set_defaults(func=_cmd_compare_fingerprint)

    p_seed = sub.add_parser("seed-preservation")
    p_seed.set_defaults(func=_cmd_seed_preservation)

    p_sql = sub.add_parser("verify-sql")
    p_sql.add_argument("--sql-file", default=str(VERIFICATION_5A_SQL_PATH))
    p_sql.add_argument("--output", default="")
    p_sql.set_defaults(func=_cmd_verify_sql)

    p_jun = sub.add_parser("check-junit")
    p_jun.add_argument("--suite", action="append", required=True)
    p_jun.add_argument("--output", default="")
    p_jun.set_defaults(func=_cmd_check_junit)

    p_sum = sub.add_parser("write-summary")
    p_sum.add_argument("--suite", action="append", default=[])
    p_sum.add_argument("--sql-initial", default="")
    p_sum.add_argument("--sql-final", default="")
    p_sum.add_argument("--preservation-json", default="")
    p_sum.add_argument("--verifier-json", default="")
    p_sum.add_argument("--stages-json", default="")
    p_sum.add_argument("--stage", action="append", default=[])
    p_sum.add_argument("--output", default="")
    p_sum.set_defaults(func=_cmd_write_summary)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
