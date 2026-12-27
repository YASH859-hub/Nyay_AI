"""Isolated Docker Compose + PostgreSQL 17 TLS & Bootstrap Reliability Verifier (Phase 6.4).

Exercises TEST-01 through TEST-10 against a dedicated disposable Compose project with
unique volumes and non-conflicting loopback ports. Never uses hosted Supabase credentials
and never modifies developer volumes in `nyay-saathi-notifications-local`.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

import httpx
from sqlalchemy import create_engine, text

from backend.app.automation.events import signature
from backend.app.core.config import Settings
from backend.app.core.exceptions import InvalidDatabaseUrlError
from backend.app.database.connection import normalize_database_url
from backend.tests.grievance_feedback_db_support import compute_canonical_rows_digest
from backend.tests.notification_db_support import collect_phase6_2_table_fingerprints
from scripts.ci.verify_phase_6_2_postgres import evaluate_notification_sql_file

_REPO_ROOT = Path(__file__).resolve().parents[2]
_COMPOSE_FILE = _REPO_ROOT / "docker-compose.notifications.yml"
_AUDIT_010_SQL = _REPO_ROOT / "scripts" / "sql" / "verification" / "phase_6_2_notifications.sql"

_EXTRA_FINGERPRINT_TABLES: dict[str, tuple[str, str]] = {
    "talukas": ("SELECT name FROM app.talukas ORDER BY name", "name"),
    "department_directory": (
        "SELECT department_id, department_name, is_real_contact FROM app.department_directory ORDER BY department_id",
        "department_id,department_name,is_real_contact",
    ),
    "grievance_category_master": (
        "SELECT category_id, category, subcategory, responsible_department_id, sla_days, sensitive "
        "FROM app.grievance_category_master ORDER BY category_id",
        "category_id,category,subcategory,responsible_department_id,sla_days,sensitive",
    ),
    "mock_grievance_history": (
        "SELECT grievance_id, complaint_text, category_id, department_id, citizen_feedback, data_origin "
        "FROM app.mock_grievance_history ORDER BY grievance_id",
        "grievance_id,complaint_text,category_id,department_id,citizen_feedback,data_origin",
    ),
}


def _run_compose(
    project: str,
    env: dict[str, str],
    args: list[str],
    *,
    check: bool = True,
    timeout: int = 300,
) -> subprocess.CompletedProcess[str]:
    cmd = ["docker", "compose", "-p", project, "-f", str(_COMPOSE_FILE), *args]
    proc = subprocess.run(
        cmd,
        cwd=str(_REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if check and proc.returncode != 0:
        raise RuntimeError(
            f"Compose command failed ({' '.join(args)}): rc={proc.returncode}\n"
            f"STDOUT:\n{proc.stdout[-2000:]}\nSTDERR:\n{proc.stderr[-2000:]}"
        )
    return proc


def _wait_postgres_healthy(project: str, env: dict[str, str], *, timeout: int = 90) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        proc = _run_compose(
            project,
            env,
            ["ps", "--format", "json", "postgres"],
            check=False,
            timeout=20,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            for line in proc.stdout.strip().splitlines():
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if str(item.get("Health", "")).lower() == "healthy":
                    return
        time.sleep(2)
    raise RuntimeError("Timed out waiting for isolated postgres service to become healthy.")


def _wait_http_200(url: str, *, timeout: int = 180) -> httpx.Response:
    deadline = time.monotonic() + timeout
    last_err = ""
    while time.monotonic() < deadline:
        try:
            resp = httpx.get(url, timeout=5.0)
            if resp.status_code == 200:
                return resp
            last_err = f"HTTP {resp.status_code}"
        except Exception as exc:
            last_err = type(exc).__name__
        time.sleep(2)
    raise RuntimeError(f"Timed out waiting for {url} -> HTTP 200 (last: {last_err})")


def _wait_exec_ready(
    project: str,
    env: dict[str, str],
    service: str,
    python_expr: str,
    *,
    timeout: int = 180,
) -> None:
    deadline = time.monotonic() + timeout
    last_err = ""
    while time.monotonic() < deadline:
        proc = _run_compose(
            project,
            env,
            ["exec", "-T", service, "python", "-c", python_expr],
            check=False,
            timeout=20,
        )
        if proc.returncode == 0:
            return
        last_err = (proc.stderr or proc.stdout).strip()[-200:]
        time.sleep(3)
    raise RuntimeError(f"Timed out waiting for service {service} readiness: {last_err}")


def _capture_full_fingerprints(db_url: str) -> dict[str, object]:
    engine = create_engine(normalize_database_url(db_url), pool_pre_ping=True)
    try:
        with engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            counts, digests = collect_phase6_2_table_fingerprints(conn, include_notifications=True)
            for name, (query, cols) in _EXTRA_FINGERPRINT_TABLES.items():
                rows = conn.execute(text(query)).all()
                counts[name] = len(rows)
                digests[name] = compute_canonical_rows_digest(cols, rows)
            conn.rollback()
        return {"counts": counts, "digests": digests}
    finally:
        engine.dispose()


def _seed_controlled_preservation_fixtures(db_url: str) -> dict[str, str]:
    """Insert synthetic fixtures across identity, grievance, notification, and modified history."""
    now = datetime.now(UTC)
    citizen_id = uuid.uuid4()
    officer_id = uuid.uuid4()
    membership_id = uuid.uuid4()
    grievance_id = uuid.uuid4()
    event_row_id = uuid.uuid4()
    outbox_id = uuid.uuid4()
    delivery_id_pk = uuid.uuid4()
    delivery_id = f"dlv-p64-{uuid.uuid4().hex[:12]}"
    event_id = f"evt-p64-{uuid.uuid4().hex[:12]}"
    action_key = f"p64:pres:{uuid.uuid4().hex[:16]}"
    canonical_payload = json.dumps(
        {
            "action_key": action_key,
            "alias": "citizen-demo",
            "channel": "email",
            "delivery_id": delivery_id,
            "event_id": event_id,
            "locale": "mr",
            "template": "grievance_registered",
            "trace_id": "trc-p64-pres-001",
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    payload_hash = hashlib.sha256(canonical_payload.encode("utf-8")).hexdigest()
    receipt_fp = hashlib.sha256(f"{delivery_id}:delivered:1".encode("utf-8")).hexdigest()

    engine = create_engine(normalize_database_url(db_url), pool_pre_ping=True)
    try:
        with engine.begin() as conn:
            # Citizen + officer auth.users (triggers auto-provision app.profiles)
            conn.execute(
                text(
                    "INSERT INTO auth.users (id, email, raw_user_meta_data, created_at) "
                    "VALUES (:cid, 'p64-citizen@example.invalid', '{}'::jsonb, :now), "
                    "       (:oid, 'p64-officer@example.invalid', '{}'::jsonb, :now)"
                ),
                {"cid": citizen_id, "oid": officer_id, "now": now},
            )
            conn.execute(
                text(
                    "UPDATE app.profiles SET display_name = 'Phase64 Citizen', taluka_name = 'Hadgaon', "
                    "preferred_language = 'mr', is_active = true WHERE id = :cid"
                ),
                {"cid": citizen_id},
            )
            conn.execute(
                text(
                    "UPDATE app.profiles SET platform_role = 'STAFF', display_name = 'Phase64 Officer', "
                    "taluka_name = 'Hadgaon', preferred_language = 'en', is_active = true WHERE id = :oid"
                ),
                {"oid": officer_id},
            )
            conn.execute(
                text(
                    "INSERT INTO app.department_memberships (id, user_id, department_id, department_role, is_active, created_at, updated_at) "
                    "VALUES (:mid, :oid, 'D001', 'OFFICER', true, :now, :now)"
                ),
                {"mid": membership_id, "oid": officer_id, "now": now},
            )
            conn.execute(
                text(
                    "INSERT INTO app.grievances ("
                    "id, tracking_number, citizen_id, title, description, original_language, "
                    "category_id, department_id, taluka_name, status, priority, sla_days, sla_due_at, "
                    "is_sensitive, identity_hiding, auto_resolution_allowed, submission_channel, "
                    "submitted_at, created_at, updated_at, version"
                    ") VALUES ("
                    ":gid, :trk, :cid, 'Phase 6.4 preservation grievance', "
                    "'Controlled synthetic grievance verifying restart and db-init preservation.', "
                    "'mr', 'C001', 'D001', 'Hadgaon', 'SUBMITTED', 'HIGH', 5, :due, "
                    "false, false, true, 'WEB', :now, :now, :now, 1)"
                ),
                {
                    "gid": grievance_id,
                    "trk": f"NYAY-2026-P64{uuid.uuid4().hex[:9].upper()}",
                    "cid": citizen_id,
                    "due": now + timedelta(days=5),
                    "now": now,
                },
            )
            conn.execute(
                text(
                    "INSERT INTO app.grievance_events ("
                    "id, grievance_id, event_type, actor_type, actor_user_id, actor_role_snapshot, "
                    "visibility, event_metadata, created_at"
                    ") VALUES (:eid, :gid, 'SUBMITTED', 'CITIZEN', :cid, 'CITIZEN', 'CITIZEN', '{}'::jsonb, :now)"
                ),
                {"eid": event_row_id, "gid": grievance_id, "cid": citizen_id, "now": now},
            )
            conn.execute(
                text(
                    "INSERT INTO app.notification_outbox ("
                    "id, event_id, action_key, grievance_id, source_event_id, event_type, "
                    "recipient_alias, preferred_language, template, trace_id, is_sensitive_masked"
                    ") VALUES ("
                    ":oid, :evid, :ak, :gid, :seid, 'GRIEVANCE_REGISTERED', "
                    "'citizen-demo', 'mr', 'grievance_registered', 'trc-p64-pres-001', false)"
                ),
                {
                    "oid": outbox_id,
                    "evid": event_id,
                    "ak": action_key,
                    "gid": grievance_id,
                    "seid": event_row_id,
                },
            )
            conn.execute(
                text(
                    "INSERT INTO app.notification_deliveries ("
                    "id, delivery_id, outbox_id, channel, canonical_payload, payload_hash, "
                    "status, attempt_count, max_attempts, last_attempt_at, delivered_at"
                    ") VALUES ("
                    ":pk, :did, :oid, 'email', :payload, :phash, 'DELIVERED', 1, 5, :now, :now)"
                ),
                {
                    "pk": delivery_id_pk,
                    "did": delivery_id,
                    "oid": outbox_id,
                    "payload": canonical_payload,
                    "phash": payload_hash,
                    "now": now,
                },
            )
            conn.execute(
                text(
                    "INSERT INTO app.notification_delivery_attempts ("
                    "id, delivery_id, attempt_number, started_at, completed_at, result_status, http_status, callback_received_at"
                    ") VALUES (:aid, :did, 1, :now, :now, 'DELIVERED', 200, :now)"
                ),
                {"aid": uuid.uuid4(), "did": delivery_id, "now": now},
            )
            conn.execute(
                text(
                    "INSERT INTO app.notification_callback_receipts ("
                    "id, delivery_id, receipt_fingerprint, reported_status, callback_timestamp, replay_flag, processing_outcome"
                    ") VALUES (:rid, :did, :fp, 'delivered', :ts, false, 'APPLIED')"
                ),
                {"rid": uuid.uuid4(), "did": delivery_id, "fp": receipt_fp, "ts": int(now.timestamp())},
            )
            conn.execute(
                text(
                    "INSERT INTO app.sla_alert_claims (id, grievance_id, deadline_at, threshold, outbox_id) "
                    "VALUES (:cid, :gid, :due, 'WARNING_24H', :oid)"
                ),
                {"cid": uuid.uuid4(), "gid": grievance_id, "due": now + timedelta(days=5), "oid": outbox_id},
            )
            # Controlled modification of an existing historical grievance row to prove db-init preserves it
            conn.execute(
                text(
                    "UPDATE app.mock_grievance_history "
                    "SET citizen_feedback = 'PHASE64_PRESERVED_HISTORICAL_MODIFICATION' "
                    "WHERE grievance_id = 'H0001'"
                )
            )
        return {
            "grievance_id": str(grievance_id),
            "outbox_id": str(outbox_id),
            "delivery_id": delivery_id,
        }
    finally:
        engine.dispose()


def _create_isolated_sub_db(admin_url: str, target_db: str) -> None:
    engine = create_engine(normalize_database_url(admin_url), isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql(f'DROP DATABASE IF EXISTS "{target_db}"')
            conn.exec_driver_sql(f'CREATE DATABASE "{target_db}"')
    finally:
        engine.dispose()


def _drop_isolated_sub_db(admin_url: str, target_db: str) -> None:
    engine = create_engine(normalize_database_url(admin_url), isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql(
                f"SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                f"WHERE datname = '{target_db}' AND pid <> pg_backend_pid()"
            )
            conn.exec_driver_sql(f'DROP DATABASE IF EXISTS "{target_db}"')
    finally:
        engine.dispose()


def _run_db_init_against_db(
    project: str,
    env: dict[str, str],
    target_db: str,
    *,
    check: bool = False,
) -> subprocess.CompletedProcess[str]:
    return _run_compose(
        project,
        env,
        ["run", "--rm", "-e", f"PGDATABASE={target_db}", "db-init"],
        check=check,
        timeout=180,
    )


def run_suite(
    *,
    project: str,
    pg_port: int,
    backend_port: int,
    n8n_port: int,
    output_path: Path | None,
) -> dict[str, object]:
    pg_user = "nyay_grievance_test"
    pg_db = "nyay_grievance_test"
    pg_pass = "nyay_ci_p64_disposable_pass"
    event_secret = "ci-p64-disposable-event-secret-01"
    callback_secret = "ci-p64-disposable-callback-secret-02"
    webhook_key = "ci-p64-disposable-webhook-key-03"
    n8n_enc_key = "ci-p64-disposable-n8n-enc-key-04"

    env = dict(os.environ)
    env.update(
        {
            "POSTGRES_USER": pg_user,
            "POSTGRES_DB": pg_db,
            "POSTGRES_PASSWORD": pg_pass,
            "POSTGRES_HOST_PORT": str(pg_port),
            "BACKEND_HOST_PORT": str(backend_port),
            "N8N_HOST_PORT": str(n8n_port),
            "N8N_EVENT_SECRET": event_secret,
            "N8N_CALLBACK_SECRET": callback_secret,
            "N8N_WEBHOOK_HEADER_NAME": "X-Nyay-Webhook-Key",
            "N8N_WEBHOOK_HEADER_VALUE": webhook_key,
            "N8N_ENCRYPTION_KEY": n8n_enc_key,
        }
    )

    host_db_url = f"postgresql+psycopg://{pg_user}:{pg_pass}@127.0.0.1:{pg_port}/{pg_db}?sslmode=require"
    report: dict[str, object] = {
        "project": project,
        "generated_at": datetime.now(UTC).isoformat(),
        "tests": {},
    }
    tests: dict[str, object] = report["tests"]  # type: ignore[assignment]

    try:
        # Ensure clean isolated project before starting
        _run_compose(project, env, ["down", "-v", "--remove-orphans"], check=False, timeout=120)

        # TEST-01: Fresh startup (TLS init + postgres + db-init)
        _run_compose(project, env, ["up", "-d", "postgres"])
        _wait_postgres_healthy(project, env)
        init1 = _run_compose(project, env, ["run", "--rm", "db-init"], check=True)
        assert "fresh disposable database detected" in init1.stdout
        assert "complete database contract verified (PASS)" in init1.stdout

        eng = create_engine(normalize_database_url(host_db_url))
        try:
            sql_audit = evaluate_notification_sql_file(eng, _AUDIT_010_SQL)
            assert sql_audit["overall_ready"] is True, f"Phase 6.2 SQL audit failed: {sql_audit}"
        finally:
            eng.dispose()
        tests["TEST-01_fresh_startup"] = "PASS"

        # TEST-02: Immediate second initialization (idempotent read-only verification)
        init2 = _run_compose(project, env, ["run", "--rm", "db-init"], check=True)
        assert "existing database detected; skipping bootstrap and migrations 004-010" in init2.stdout
        assert "complete database contract verified (PASS)" in init2.stdout
        tests["TEST-02_second_initialization"] = "PASS"

        # TEST-03: Populated database preservation (exact BEFORE/AFTER fingerprints)
        _seed_controlled_preservation_fixtures(host_db_url)
        fp_before = _capture_full_fingerprints(host_db_url)
        init3 = _run_compose(project, env, ["run", "--rm", "db-init"], check=True)
        assert "existing database detected" in init3.stdout
        fp_after_init = _capture_full_fingerprints(host_db_url)
        assert fp_before == fp_after_init, "Fingerprints drifted after re-running db-init!"
        tests["TEST-03_populated_preservation"] = "PASS"
        report["fingerprint_before"] = fp_before
        report["fingerprint_after_reinit"] = fp_after_init

        # TEST-04: PostgreSQL restart with existing disposable volume
        _run_compose(project, env, ["restart", "postgres"])
        _wait_postgres_healthy(project, env)
        init4 = _run_compose(project, env, ["run", "--rm", "db-init"], check=True)
        assert "existing database detected" in init4.stdout
        fp_after_restart = _capture_full_fingerprints(host_db_url)
        assert fp_before == fp_after_restart, "Fingerprints drifted after PostgreSQL restart!"
        tests["TEST-04_postgres_restart"] = "PASS"

        # TEST-05: Complete Compose recreation (down WITHOUT -v, then up -d)
        _run_compose(project, env, ["up", "-d"])
        h1 = _wait_http_200(f"http://127.0.0.1:{backend_port}/api/v1/health/database")
        assert h1.json()["status"] == "healthy"
        _wait_http_200(f"http://127.0.0.1:{n8n_port}/healthz")

        # Recreate stack preserving volumes (never -v!)
        _run_compose(project, env, ["down", "--remove-orphans"])
        _run_compose(project, env, ["up", "-d"])
        _wait_postgres_healthy(project, env)
        h2 = _wait_http_200(f"http://127.0.0.1:{backend_port}/api/v1/health/database")
        assert h2.json()["status"] == "healthy"
        _wait_http_200(f"http://127.0.0.1:{n8n_port}/healthz")
        fp_after_recreate = _capture_full_fingerprints(host_db_url)
        assert fp_before == fp_after_recreate, "Fingerprints drifted after full Compose recreation!"
        tests["TEST-05_compose_recreation"] = "PASS"
        report["fingerprint_after_recreation"] = fp_after_recreate

        # TEST-06: TLS verification (pg_stat_ssl + normalize_database_url + no backend/.env mounted)
        eng_tls = create_engine(normalize_database_url(host_db_url))
        try:
            with eng_tls.connect() as conn:
                ssl_row = conn.execute(
                    text(
                        "SELECT ssl, version, cipher FROM pg_catalog.pg_stat_ssl "
                        "WHERE pid = pg_catalog.pg_backend_pid()"
                    )
                ).first()
                assert ssl_row is not None and ssl_row[0] is True and ssl_row[1] and ssl_row[2]
                host_tls_info = {"ssl": bool(ssl_row[0]), "version": str(ssl_row[1]), "cipher": str(ssl_row[2])}
        finally:
            eng_tls.dispose()

        # Verify inside backend container using actual normalize_database_url + check no /workspace/backend/.env
        in_container = _run_compose(
            project,
            env,
            [
                "exec",
                "-T",
                "backend",
                "python",
                "-c",
                (
                    "import json; from pathlib import Path; from sqlalchemy import text; "
                    "from backend.app.core.config import get_settings; "
                    "from backend.app.database.connection import get_engine; "
                    "assert not Path('/workspace/backend/.env').exists(), 'backend/.env must not exist in container'; "
                    "s = get_settings(); assert s.supabase_url is None; "
                    "eng = get_engine(s); "
                    "with eng.connect() as c: "
                    "  r = c.execute(text('SELECT ssl, version, cipher FROM pg_catalog.pg_stat_ssl WHERE pid = pg_catalog.pg_backend_pid()')).first(); "
                    "print(json.dumps({'ssl': bool(r[0]), 'version': str(r[1]), 'cipher': str(r[2])}))"
                ),
            ],
            check=True,
        )
        backend_tls_info = json.loads(in_container.stdout.strip().splitlines()[-1])
        assert backend_tls_info["ssl"] is True and backend_tls_info["version"] and backend_tls_info["cipher"]

        # Verify normalize_database_url rejects sslmode=disable for postgres hostname
        try:
            normalize_database_url("postgresql+psycopg://u:p@postgres:5432/nyay_grievance_test?sslmode=disable")
            raise AssertionError("normalize_database_url unexpectedly allowed sslmode=disable on postgres!")
        except InvalidDatabaseUrlError:
            pass

        tests["TEST-06_tls_verification"] = "PASS"
        report["tls"] = {"host_connection": host_tls_info, "backend_container_connection": backend_tls_info}

        # TEST-07: Missing / invalid environment marker fails safely without mutating DB
        bad_marker_db = "nyay_grievance_test_badmarker"
        _create_isolated_sub_db(host_db_url, bad_marker_db)
        try:
            _run_db_init_against_db(project, env, bad_marker_db, check=True)
            bad_marker_url = f"postgresql+psycopg://{pg_user}:{pg_pass}@127.0.0.1:{pg_port}/{bad_marker_db}?sslmode=require"
            em = create_engine(normalize_database_url(bad_marker_url))
            try:
                with em.begin() as conn:
                    conn.execute(text("DELETE FROM app.test_environment_marker"))
            finally:
                em.dispose()
            res_bad_marker = _run_db_init_against_db(project, env, bad_marker_db, check=False)
            assert res_bad_marker.returncode != 0
            assert "marker" in (res_bad_marker.stderr + res_bad_marker.stdout).lower()
        finally:
            _drop_isolated_sub_db(host_db_url, bad_marker_db)
        tests["TEST-07_missing_marker_rejected"] = "PASS"

        # TEST-08: Incomplete migration (missing required notification table) fails safely
        partial_db = "nyay_grievance_test_partial"
        _create_isolated_sub_db(host_db_url, partial_db)
        try:
            _run_db_init_against_db(project, env, partial_db, check=True)
            partial_url = f"postgresql+psycopg://{pg_user}:{pg_pass}@127.0.0.1:{pg_port}/{partial_db}?sslmode=require"
            ep = create_engine(normalize_database_url(partial_url))
            try:
                with ep.begin() as conn:
                    conn.execute(text("DROP TABLE app.sla_alert_claims"))
            finally:
                ep.dispose()
            res_partial = _run_db_init_against_db(project, env, partial_db, check=False)
            assert res_partial.returncode != 0
            assert "sla_alert_claims" in (res_partial.stderr + res_partial.stdout)
        finally:
            _drop_isolated_sub_db(host_db_url, partial_db)
        tests["TEST-08_incomplete_migration_rejected"] = "PASS"

        # TEST-09: Concurrent initialization serialized safely by session advisory lock
        conc_db = "nyay_grievance_test_concurrent"
        _create_isolated_sub_db(host_db_url, conc_db)
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(_run_db_init_against_db, project, env, conc_db, check=False)
                f2 = pool.submit(_run_db_init_against_db, project, env, conc_db, check=False)
                r1 = f1.result(timeout=180)
                r2 = f2.result(timeout=180)
            assert r1.returncode == 0 and r2.returncode == 0, f"Concurrent init failed: rc=({r1.returncode},{r2.returncode})"
            modes = [
                "fresh" if "fresh disposable database detected" in r.stdout else "existing"
                for r in (r1, r2)
            ]
            assert sorted(modes) == ["existing", "fresh"], f"Expected one fresh + one existing, got {modes}"
        finally:
            _drop_isolated_sub_db(host_db_url, conc_db)
        tests["TEST-09_concurrent_initialization"] = "PASS"

        # TEST-10: Notification regression (simulator, valid/invalid/duplicate callbacks, dispatcher/SLA non-duplication)
        now_ts = int(time.time())
        dlv_test_id = f"dlv-p64-cb-{uuid.uuid4().hex[:10]}"
        evt_test_id = f"evt-p64-cb-{uuid.uuid4().hex[:10]}"
        ak_test = f"p64:cb:{uuid.uuid4().hex[:14]}"
        payload_cb = json.dumps(
            {
                "action_key": ak_test,
                "alias": "citizen-demo",
                "channel": "sms",
                "delivery_id": dlv_test_id,
                "event_id": evt_test_id,
                "locale": "mr",
                "template": "grievance_registered",
                "trace_id": "trc-p64-cb-001",
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        phash_cb = hashlib.sha256(payload_cb.encode("utf-8")).hexdigest()
        eng_cb = create_engine(normalize_database_url(host_db_url))
        try:
            with eng_cb.begin() as conn:
                ob_id = uuid.uuid4()
                conn.execute(
                    text(
                        "INSERT INTO app.notification_outbox ("
                        "id, event_id, action_key, event_type, recipient_alias, preferred_language, template, trace_id, is_sensitive_masked"
                        ") VALUES (:oid, :eid, :ak, 'GRIEVANCE_REGISTERED', 'citizen-demo', 'mr', 'grievance_registered', 'trc-p64-cb-001', false)"
                    ),
                    {"oid": ob_id, "eid": evt_test_id, "ak": ak_test},
                )
                conn.execute(
                    text(
                        "INSERT INTO app.notification_deliveries ("
                        "id, delivery_id, outbox_id, channel, canonical_payload, payload_hash, "
                        "status, attempt_count, max_attempts, last_attempt_at"
                        ") VALUES (:pk, :did, :oid, 'sms', :pl, :ph, 'AWAITING_CALLBACK', 1, 5, NOW())"
                    ),
                    {"pk": uuid.uuid4(), "did": dlv_test_id, "oid": ob_id, "pl": payload_cb, "ph": phash_cb},
                )
                conn.execute(
                    text(
                        "INSERT INTO app.notification_delivery_attempts ("
                        "id, delivery_id, attempt_number, started_at, result_status, http_status"
                        ") VALUES (:aid, :did, 1, NOW(), 'AWAITING_CALLBACK', 200)"
                    ),
                    {"aid": uuid.uuid4(), "did": dlv_test_id},
                )
        finally:
            eng_cb.dispose()

        # 10a. Invalid callback signature -> HTTP 401
        inner_cb = json.dumps({"delivery_id": dlv_test_id, "status": "delivered", "replay": False}, separators=(",", ":"))
        bad_resp = httpx.post(
            f"http://127.0.0.1:{backend_port}/api/v1/callbacks/n8n",
            json={"payload": inner_cb, "timestamp": now_ts, "signature": "0" * 64},
            timeout=10.0,
        )
        assert bad_resp.status_code == 401, f"Expected 401 on invalid callback signature, got {bad_resp.status_code}"

        # 10b. Valid callback signature -> HTTP 200 & status DELIVERED
        good_sig = signature(inner_cb.encode("utf-8"), now_ts, callback_secret)
        ok_resp = httpx.post(
            f"http://127.0.0.1:{backend_port}/api/v1/callbacks/n8n",
            json={"payload": inner_cb, "timestamp": now_ts, "signature": good_sig},
            timeout=10.0,
        )
        assert ok_resp.status_code == 200, f"Expected 200 on valid callback, got {ok_resp.status_code}: {ok_resp.text}"

        # 10c. Duplicate callback replay -> HTTP 200 idempotent, single receipt
        dup_resp = httpx.post(
            f"http://127.0.0.1:{backend_port}/api/v1/callbacks/n8n",
            json={"payload": inner_cb, "timestamp": now_ts, "signature": good_sig},
            timeout=10.0,
        )
        assert dup_resp.status_code == 200

        # Wait for worker containers & simulator to finish dependency install and bind listeners
        _wait_exec_ready(
            project,
            env,
            "notification-dispatcher",
            "import httpx, sqlalchemy; r = httpx.get('http://notification-simulator:8000/openapi.json', timeout=3); assert r.status_code in (200, 404)",
        )
        _wait_exec_ready(
            project,
            env,
            "sla-monitor",
            "import sqlalchemy, psycopg",
        )

        # 10d. Simulator signed event acceptance inside Compose network
        sim_check = _run_compose(
            project,
            env,
            [
                "exec",
                "-T",
                "notification-dispatcher",
                "python",
                "-c",
                (
                    "import json, os, time, httpx; "
                    "from backend.app.automation.events import signature; "
                    "body = json.dumps({'action_key':'p64:sim:1','alias':'citizen-demo','channel':'email',"
                    "'delivery_id':'dlv-p64-sim-1','event_id':'evt-p64-sim-1','locale':'mr',"
                    "'template':'grievance_registered','trace_id':'trc-sim-1'}, sort_keys=True, separators=(',',':')).encode(); "
                    "ts = int(time.time()); sig = signature(body, ts, os.environ['N8N_EVENT_SECRET']); "
                    "r = httpx.post('http://notification-simulator:8000/internal/n8n/citizen', content=body, "
                    "headers={'Content-Type':'application/json','X-Event-Timestamp':str(ts),'X-Event-Signature':sig}, timeout=10); "
                    "assert r.status_code == 200, f'simulator failed: {r.status_code} {r.text}'; "
                    "print('SIMULATOR_OK')"
                ),
            ],
            check=True,
        )
        assert "SIMULATOR_OK" in sim_check.stdout

        # 10e. One-shot dispatcher & SLA monitor run cleanly without duplicating delivered rows
        _run_compose(
            project,
            env,
            ["exec", "-T", "notification-dispatcher", "python", "-m", "scripts.run_notification_dispatcher", "--once"],
            check=True,
        )
        _run_compose(
            project,
            env,
            ["exec", "-T", "sla-monitor", "python", "-m", "scripts.run_sla_monitor", "--once"],
            check=True,
        )

        eng_v = create_engine(normalize_database_url(host_db_url))
        try:
            with eng_v.connect() as conn:
                st = conn.execute(
                    text("SELECT status, attempt_count FROM app.notification_deliveries WHERE delivery_id = :did"),
                    {"did": dlv_test_id},
                ).first()
                assert st is not None and st[0] == "DELIVERED" and int(st[1]) == 1
                rc_cnt = int(
                    conn.execute(
                        text("SELECT COUNT(*) FROM app.notification_callback_receipts WHERE delivery_id = :did"),
                        {"did": dlv_test_id},
                    ).scalar_one()
                )
                assert rc_cnt == 1
        finally:
            eng_v.dispose()
        tests["TEST-10_notification_regression"] = "PASS"
        report["overall"] = "PASS"
    finally:
        # Always tear down the isolated disposable CI project (NEVER touches developer project!)
        _run_compose(project, env, ["down", "-v", "--remove-orphans"], check=False, timeout=120)

    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Phase 6.4 Compose Bootstrap & TLS Live Verifier")
    parser.add_argument("--project", default=f"nyay_ci_p64_{uuid.uuid4().hex[:8]}")
    parser.add_argument("--pg-port", type=int, default=54343)
    parser.add_argument("--backend-port", type=int, default=18000)
    parser.add_argument("--n8n-port", type=int, default=15678)
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args(argv)

    if args.project == "nyay-saathi-notifications-local":
        print("Refusing to run destructive/isolated test suite against developer Compose project.", file=sys.stderr)
        return 2

    report = run_suite(
        project=args.project,
        pg_port=args.pg_port,
        backend_port=args.backend_port,
        n8n_port=args.n8n_port,
        output_path=args.output,
    )
    print(json.dumps({"overall": report["overall"], "tests": report["tests"], "tls": report.get("tls")}, indent=2))
    return 0 if report.get("overall") == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
