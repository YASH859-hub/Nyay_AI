"""Disposable PostgreSQL 17 helpers for Phase 6.2 notification outbox verification."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from backend.tests.ai_checkpoint_db_support import (
    BootstrapGrievanceDatabase,
    IsolatedGrievanceDatabase,
    apply_migration_005,
    apply_migration_009,
    build_role_database_url,
    cleanup_isolated_grievance_database,
    collect_phase6_table_fingerprints,
    provision_isolated_grievance_database,
    provision_isolated_phase6_database,
    validate_disposable_grievance_bootstrap,
)
from backend.tests.grievance_db_support import _quote_ident
from backend.tests.grievance_feedback_db_support import compute_canonical_rows_digest
from backend.tests.grievance_workflow_db_support import strip_outer_transaction_wrapper

_REPO_ROOT = Path(__file__).resolve().parents[2]
MIGRATION_010_PATH = (
    _REPO_ROOT / "scripts" / "sql" / "migrations" / "010_notification_outbox.sql"
)
ROLLBACK_010_PATH = (
    _REPO_ROOT / "scripts" / "sql" / "rollback" / "010_notification_outbox.sql"
)
VERIFICATION_6_2_SQL_PATH = (
    _REPO_ROOT / "scripts" / "sql" / "verification" / "phase_6_2_notifications.sql"
)

NOTIFY_RUNTIME_ROLE = "nyay_notify_runtime"
NOTIFY_RUNTIME_PASSWORD = "nyay_ci_notify_runtime_only"

PHASE_6_2_NOTIFICATION_TABLES: dict[str, tuple[str, str]] = {
    "notification_outbox": (
        "SELECT id, event_id, action_key, grievance_id, source_event_id, event_type, "
        "recipient_alias, preferred_language, template, trace_id, is_sensitive_masked, "
        "created_at, updated_at FROM app.notification_outbox ORDER BY id",
        "id,event_id,action_key,grievance_id,source_event_id,event_type,recipient_alias,"
        "preferred_language,template,trace_id,is_sensitive_masked,created_at,updated_at",
    ),
    "notification_deliveries": (
        "SELECT id, delivery_id, outbox_id, channel, payload_hash, status, attempt_count, "
        "max_attempts, next_attempt_at, last_attempt_at, lease_owner, lease_expires_at, "
        "delivered_at, last_error_code, created_at, updated_at "
        "FROM app.notification_deliveries ORDER BY id",
        "id,delivery_id,outbox_id,channel,payload_hash,status,attempt_count,max_attempts,"
        "next_attempt_at,last_attempt_at,lease_owner,lease_expires_at,delivered_at,"
        "last_error_code,created_at,updated_at",
    ),
    "notification_delivery_attempts": (
        "SELECT id, delivery_id, attempt_number, started_at, completed_at, result_status, "
        "http_status, error_code, callback_received_at, created_at "
        "FROM app.notification_delivery_attempts ORDER BY id",
        "id,delivery_id,attempt_number,started_at,completed_at,result_status,http_status,"
        "error_code,callback_received_at,created_at",
    ),
    "notification_callback_receipts": (
        "SELECT id, delivery_id, receipt_fingerprint, reported_status, callback_timestamp, "
        "replay_flag, processing_outcome, received_at "
        "FROM app.notification_callback_receipts ORDER BY id",
        "id,delivery_id,receipt_fingerprint,reported_status,callback_timestamp,"
        "replay_flag,processing_outcome,received_at",
    ),
    "sla_alert_claims": (
        "SELECT id, grievance_id, deadline_at, threshold, outbox_id, claimed_at "
        "FROM app.sla_alert_claims ORDER BY id",
        "id,grievance_id,deadline_at,threshold,outbox_id,claimed_at",
    ),
}


def apply_migration_010(engine: Engine) -> None:
    sql_text = MIGRATION_010_PATH.read_text(encoding="utf-8")
    with engine.connect().execution_options(
        isolation_level="AUTOCOMMIT",
        no_parameters=True,
    ) as conn:
        conn.exec_driver_sql(sql_text)


def execute_migration_010_in_transaction(conn: Connection) -> None:
    raw_sql = MIGRATION_010_PATH.read_text(encoding="utf-8")
    body = strip_outer_transaction_wrapper(raw_sql)
    conn.exec_driver_sql(body, execution_options={"no_parameters": True})


def build_role_policy_name(prefix: str, role_name: str, table_name: str) -> str:
    """Build a deterministic, collision-safe PostgreSQL policy name <= 63 characters."""
    role_digest = hashlib.sha256(f"{role_name}:{table_name}".encode("utf-8")).hexdigest()[:8]
    raw = f"{prefix}_{role_digest}_{table_name}"
    if len(raw) <= 63:
        return raw
    full_digest = hashlib.sha256(f"{prefix}:{role_name}:{table_name}".encode("utf-8")).hexdigest()[:12]
    budget = max(1, 63 - len(prefix) - len(full_digest) - 2)
    return f"{prefix}_{full_digest}_{table_name[:budget]}"


def ensure_role_table_policy(
    conn: Connection,
    *,
    table_name: str,
    role_name: str,
    policy_name: str,
    cmd: str,
    using_expr: str = "true",
    with_check_expr: str | None = None,
) -> None:
    """Create or strictly validate a role-specific permissive RLS policy on app.<table_name>."""
    expected_cmd = cmd.upper()
    if expected_cmd not in {"ALL", "SELECT", "INSERT", "UPDATE", "DELETE"}:
        raise ValueError(f"Unsupported RLS policy command: {cmd!r}")
    if len(policy_name) > 63:
        raise ValueError(f"Policy name exceeds PostgreSQL 63-byte limit: {policy_name!r}")

    existing = conn.execute(
        text(
            "SELECT permissive, roles, cmd, qual, with_check "
            "FROM pg_catalog.pg_policies "
            "WHERE schemaname = 'app' AND tablename = :t AND policyname = :p"
        ),
        {"t": table_name, "p": policy_name},
    ).first()

    if existing is not None:
        permissive, roles, actual_cmd, qual, actual_with_check = existing
        role_list = list(roles) if roles is not None else []
        if role_list != [role_name]:
            raise RuntimeError(
                f"RLS policy collision on app.{table_name}.{policy_name}: "
                f"expected role [{role_name!r}], found {role_list!r}."
            )
        if str(permissive).upper() != "PERMISSIVE" or str(actual_cmd).upper() != expected_cmd:
            raise RuntimeError(
                f"RLS policy drift on app.{table_name}.{policy_name}: "
                f"expected PERMISSIVE {expected_cmd}, found {permissive} {actual_cmd}."
            )
        if expected_cmd != "INSERT" and qual is None:
            raise RuntimeError(
                f"RLS policy drift on app.{table_name}.{policy_name}: missing USING expression."
            )
        if expected_cmd in {"ALL", "INSERT", "UPDATE"} and with_check_expr is not None:
            if actual_with_check is None:
                raise RuntimeError(
                    f"RLS policy drift on app.{table_name}.{policy_name}: missing WITH CHECK expression."
                )
        return

    tbl_ident = _quote_ident(table_name)
    pol_ident = _quote_ident(policy_name)
    role_ident = _quote_ident(role_name)
    if expected_cmd == "INSERT":
        wc = with_check_expr if with_check_expr is not None else "true"
        sql = f"CREATE POLICY {pol_ident} ON app.{tbl_ident} FOR INSERT TO {role_ident} WITH CHECK ({wc})"
    elif expected_cmd in {"ALL", "UPDATE"}:
        wc = with_check_expr if with_check_expr is not None else using_expr
        sql = (
            f"CREATE POLICY {pol_ident} ON app.{tbl_ident} "
            f"FOR {expected_cmd} TO {role_ident} USING ({using_expr}) WITH CHECK ({wc})"
        )
    else:
        sql = (
            f"CREATE POLICY {pol_ident} ON app.{tbl_ident} "
            f"FOR {expected_cmd} TO {role_ident} USING ({using_expr})"
        )
    conn.exec_driver_sql(sql)


def ensure_notification_runtime_role(
    engine: Engine,
    *,
    role_name: str = NOTIFY_RUNTIME_ROLE,
    password: str = NOTIFY_RUNTIME_PASSWORD,
) -> None:
    """Create non-superuser NOBYPASSRLS role with scoped notification outbox/SLA privileges."""
    role_ident = _quote_ident(role_name)
    pwd_literal = "'" + password.replace("'", "''") + "'"
    with engine.begin() as conn:
        exists = conn.execute(
            text("SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = :rol"),
            {"rol": role_name},
        ).scalar_one_or_none()
        if exists is None:
            conn.exec_driver_sql(
                f"CREATE ROLE {role_ident} WITH LOGIN PASSWORD {pwd_literal} "
                "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOINHERIT NOBYPASSRLS"
            )
        else:
            conn.exec_driver_sql(
                f"ALTER ROLE {role_ident} WITH LOGIN PASSWORD {pwd_literal} "
                "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOINHERIT NOBYPASSRLS"
            )

        conn.exec_driver_sql(f"REVOKE CREATE ON SCHEMA public FROM {role_ident}")
        conn.exec_driver_sql(f"REVOKE CREATE ON SCHEMA app FROM {role_ident}")
        conn.exec_driver_sql(f"GRANT USAGE ON SCHEMA app TO {role_ident}")

        for tbl in (
            "notification_outbox",
            "notification_deliveries",
            "notification_delivery_attempts",
            "notification_callback_receipts",
            "sla_alert_claims",
        ):
            tbl_ident = _quote_ident(tbl)
            conn.exec_driver_sql(
                f"GRANT SELECT, INSERT, UPDATE ON TABLE app.{tbl_ident} TO {role_ident}"
            )
            policy_name = build_role_policy_name("nr", role_name, tbl)
            ensure_role_table_policy(
                conn,
                table_name=tbl,
                role_name=role_name,
                policy_name=policy_name,
                cmd="ALL",
                using_expr="true",
                with_check_expr="true",
            )

        # Operational & reference tables needed for transactional grievance + SLA queries
        for ro_tbl in (
            "talukas",
            "department_directory",
            "grievance_category_master",
            "profiles",
            "department_memberships",
            "grievances",
            "grievance_events",
            "grievance_assignments",
            "grievance_resolutions",
            "grievance_workflow_audit",
            "grievance_workflow_requests",
            "grievance_feedback",
            "grievance_reopenings",
            "grievance_feedback_requests",
        ):
            if conn.execute(
                text("SELECT pg_catalog.to_regclass(:rel)"),
                {"rel": f"app.{ro_tbl}"},
            ).scalar_one_or_none():
                ro_ident = _quote_ident(ro_tbl)
                conn.exec_driver_sql(
                    f"GRANT SELECT ON TABLE app.{ro_ident} TO {role_ident}"
                )
                rls_on = bool(
                    conn.execute(
                        text(
                            "SELECT COALESCE(c.relrowsecurity, false) "
                            "FROM pg_catalog.pg_class c "
                            "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
                            "WHERE n.nspname = 'app' AND c.relname = :t"
                        ),
                        {"t": ro_tbl},
                    ).scalar_one_or_none()
                )
                if rls_on:
                    ro_policy = build_role_policy_name("nr_ro", role_name, ro_tbl)
                    ensure_role_table_policy(
                        conn,
                        table_name=ro_tbl,
                        role_name=role_name,
                        policy_name=ro_policy,
                        cmd="SELECT",
                        using_expr="true",
                    )


def provision_isolated_phase6_2_database(
    bootstrap: BootstrapGrievanceDatabase,
    *,
    apply_migration_010_flag: bool = True,
    create_runtime_role: bool = True,
) -> IsolatedGrievanceDatabase:
    """Provision isolated PG17 DB with 004..009 and optionally Migration 010 + runtime role."""
    isolated = provision_isolated_phase6_database(
        bootstrap,
        apply_migration_005_flag=True,
        apply_migration_009_flag=True,
        create_runtime_role=create_runtime_role,
    )
    try:
        if apply_migration_010_flag:
            apply_migration_010(isolated.engine)
            if create_runtime_role:
                ensure_notification_runtime_role(isolated.engine)
    except BaseException:
        cleanup_isolated_grievance_database(bootstrap, isolated)
        raise
    return isolated


def collect_phase6_2_table_fingerprints(
    conn: Connection,
    *,
    include_notifications: bool = True,
) -> tuple[dict[str, int], dict[str, str]]:
    counts, digests = collect_phase6_table_fingerprints(conn)
    if not include_notifications:
        return counts, digests
    for table_name, (query_sql, col_csv) in PHASE_6_2_NOTIFICATION_TABLES.items():
        present = (
            conn.execute(
                text("SELECT pg_catalog.to_regclass(:rel)"),
                {"rel": f"app.{table_name}"},
            ).scalar_one_or_none()
            is not None
        )
        cols = col_csv.split(",")
        if not present:
            counts[table_name] = -1
            digests[table_name] = hashlib.sha256(
                json.dumps(
                    {"table": table_name, "columns": cols, "present": False},
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest()
            continue
        rows = conn.execute(text(query_sql)).all()
        cnt, digest = compute_canonical_rows_digest(table_name, cols, rows)
        counts[table_name] = cnt
        digests[table_name] = digest
    return counts, digests


__all__ = [
    "BootstrapGrievanceDatabase",
    "IsolatedGrievanceDatabase",
    "MIGRATION_010_PATH",
    "NOTIFY_RUNTIME_PASSWORD",
    "NOTIFY_RUNTIME_ROLE",
    "ROLLBACK_010_PATH",
    "VERIFICATION_6_2_SQL_PATH",
    "apply_migration_010",
    "build_role_database_url",
    "build_role_policy_name",
    "cleanup_isolated_grievance_database",
    "collect_phase6_2_table_fingerprints",
    "ensure_notification_runtime_role",
    "ensure_role_table_policy",
    "execute_migration_010_in_transaction",
    "provision_isolated_phase6_2_database",
    "validate_disposable_grievance_bootstrap",
]
