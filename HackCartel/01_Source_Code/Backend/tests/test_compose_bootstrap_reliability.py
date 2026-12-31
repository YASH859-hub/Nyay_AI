"""Offline behavioral and contract regression tests for Phase 6.4 Compose & bootstrap reliability."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import time
from types import SimpleNamespace
import uuid

from fastapi.testclient import TestClient
import pytest
import yaml

from backend.app.automation.events import DeliveryEvent, render_message, signature, verify
from backend.app.automation.mock_api import app as simulator_app
from backend.app.core import config as config_mod
from backend.app.core.config import Settings, get_settings
from backend.app.core.exceptions import InvalidDatabaseUrlError
from backend.app.database.connection import normalize_database_url
from backend.app.intelligence.prediction.deadline import Alert
from scripts import run_notification_dispatcher as disp_cli
from scripts.ci import verify_phase_6_4_compose_bootstrap as p64_mod
from scripts.ci.verify_phase_6_4_compose_bootstrap import (
    ALL_EMBEDDED_PYTHON_PROBES,
    COMPOSE_PROJECT_LABEL_KEY,
    DISPOSABLE_PHASE_LABEL_KEY,
    DISPOSABLE_PHASE_LABEL_VALUE,
    DISPOSABLE_RUN_LABEL_KEY,
    EXTRA_FINGERPRINT_TABLES,
    PRESERVATION_GRIEVANCE_EVENT_INSERT_SQL,
    STRIPPED_DOCKER_OVERRIDE_ENVS,
    UnsafeComposeIsolationError,
    build_isolated_subprocess_env,
    capture_full_fingerprints_from_connection,
    generate_local_disposable_project,
    generate_run_token,
    inspect_and_verify_disposable_resources,
    resolve_and_pin_local_docker_endpoint,
    run_ci_fallback_cleanup,
    safe_destructive_compose_cleanup,
    sanitize_diagnostic,
    validate_disposable_compose_project,
    validate_local_docker_endpoint,
    validate_rendered_disposable_compose_config,
    verify_no_preexisting_project_resources,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_COMPOSE_PATH = _REPO_ROOT / "docker-compose.notifications.yml"
_INIT_PSQL_PATH = _REPO_ROOT / "scripts" / "sql" / "test" / "init_notifications_local.psql"
_WORKFLOW_PATH = _REPO_ROOT / ".github" / "workflows" / "phase-6-4-compose-bootstrap.yml"
_MIGRATION_006_PATH = _REPO_ROOT / "scripts" / "sql" / "migrations" / "006_grievance_foundation.sql"
_MIGRATION_010_PATH = _REPO_ROOT / "scripts" / "sql" / "migrations" / "010_notification_outbox.sql"
_TEMPLATES_DIR = _REPO_ROOT / "automation" / "n8n" / "templates"

_EXPECTED_SERVICES = {
    "postgres-tls-init",
    "postgres",
    "db-init",
    "backend",
    "notification-dispatcher",
    "sla-monitor",
    "notification-simulator",
    "n8n",
}

_EXPECTED_MIGRATION_ORDER = [
    "init_grievance_test.sql",
    "init_phase_6_test.sql",
    "../migrations/004_identity_schema.sql",
    "../migrations/005_history_embeddings.sql",
    "../migrations/006_grievance_foundation.sql",
    "../migrations/007_grievance_workflow.sql",
    "../migrations/008_grievance_feedback.sql",
    "../migrations/009_ai_checkpoints.sql",
    "../migrations/010_notification_outbox.sql",
]

_TRK_RE = re.compile(r"^NYAY-[0-9]{4}-[A-Z0-9]{12}$")


def test_compose_services_volumes_and_dependencies_preserved() -> None:
    raw = _COMPOSE_PATH.read_text(encoding="utf-8")
    data = yaml.safe_load(raw)
    services = data["services"]
    volumes = data["volumes"]

    assert set(services.keys()) == _EXPECTED_SERVICES
    for vol_name in (
        "nyay_notifications_pg_data",
        "nyay_notifications_pg_tls",
        "nyay_simulator_sqlite",
        "nyay_n8n_data",
    ):
        assert vol_name in volumes

    assert services["postgres"]["depends_on"]["postgres-tls-init"]["condition"] == "service_completed_successfully"
    assert services["db-init"]["depends_on"]["postgres"]["condition"] == "service_healthy"
    for app_svc in ("backend", "notification-dispatcher", "sla-monitor"):
        deps = services[app_svc]["depends_on"]
        assert deps["postgres"]["condition"] == "service_healthy"
        assert deps["db-init"]["condition"] == "service_completed_successfully"

    assert not services["n8n"]["image"].endswith(":latest")
    assert "N8N_ENCRYPTION_KEY" in services["n8n"]["environment"]
    assert "nyay_n8n_data:/home/node/.n8n" in services["n8n"]["volumes"]


def test_compose_fix01_no_shell_variable_interpolation_and_direct_psql_driver() -> None:
    raw = _COMPOSE_PATH.read_text(encoding="utf-8")
    data = yaml.safe_load(raw)
    db_init = data["services"]["db-init"]

    assert db_init["restart"] == "no"
    assert db_init["entrypoint"] == [
        "psql",
        "-h",
        "postgres",
        "-p",
        "5432",
        "-X",
        "-w",
        "-v",
        "ON_ERROR_STOP=1",
        "-f",
        "/sql/test/init_notifications_local.psql",
    ]
    assert "$POSTGRES_USER" not in raw
    assert "$POSTGRES_DB" not in raw
    assert '"$f"' not in raw

    env = db_init["environment"]
    assert env["PGSSLMODE"] == "require"
    assert "PGUSER" in env and "PGDATABASE" in env and "PGPASSWORD" in env
    assert db_init["volumes"] == ["./scripts/sql:/sql:ro"]


def test_compose_fix02_postgres_tls_and_no_global_tls_relaxation() -> None:
    data = yaml.safe_load(_COMPOSE_PATH.read_text(encoding="utf-8"))
    tls_init = data["services"]["postgres-tls-init"]
    pg = data["services"]["postgres"]

    assert tls_init["restart"] == "no"
    assert not tls_init["image"].endswith(":latest")
    assert "nyay_notifications_pg_tls:/certs" in tls_init["volumes"]
    tls_script = "\n".join(tls_init["entrypoint"])
    assert "DNS:postgres" in tls_script
    assert "chmod 600 /certs/server.key" in tls_script
    assert "chown 999:999" in tls_script
    assert "$" not in tls_script

    assert "entrypoint" not in pg
    assert pg["command"] == [
        "postgres",
        "-c",
        "ssl=on",
        "-c",
        "ssl_cert_file=/etc/postgresql/certs/server.crt",
        "-c",
        "ssl_key_file=/etc/postgresql/certs/server.key",
    ]
    assert "nyay_notifications_pg_tls:/etc/postgresql/certs:ro" in pg["volumes"]
    assert "nyay_notifications_pg_data:/var/lib/postgresql/data" in pg["volumes"]
    assert all(str(p).startswith("127.0.0.1:") for p in pg["ports"])
    assert "54333" in pg["ports"][0]

    hc_cmd = " ".join(pg["healthcheck"]["test"])
    assert "pg_isready" in hc_cmd and "-h 127.0.0.1" in hc_cmd and "-p 5432" in hc_cmd

    for app_svc in ("backend", "notification-dispatcher", "sla-monitor"):
        db_url = str(data["services"][app_svc]["environment"]["DATABASE_URL"])
        assert "sslmode=require" in db_url
        assert "sslmode=disable" not in db_url

    pg_url = normalize_database_url("postgresql+psycopg://u:p@postgres:5432/nyay_grievance_test")
    assert pg_url.query["sslmode"] == "require"
    with pytest.raises(InvalidDatabaseUrlError):
        normalize_database_url("postgresql+psycopg://u:p@postgres:5432/nyay_grievance_test?sslmode=disable")
    with pytest.raises(InvalidDatabaseUrlError):
        normalize_database_url("postgresql+psycopg://u:p@db.example.supabase.co:5432/postgres?sslmode=disable")


def test_compose_blocks_host_env_file_exposure_and_settings_ignore_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = yaml.safe_load(_COMPOSE_PATH.read_text(encoding="utf-8"))

    for svc_name, svc in data["services"].items():
        assert "env_file" not in svc, f"{svc_name} must not declare env_file"
        for vol in svc.get("volumes", []):
            vol_str = str(vol)
            assert not vol_str.startswith(".:/workspace"), f"{svc_name} must not bind-mount repo root"
            assert "backend/.env" not in vol_str, f"{svc_name} must not bind-mount backend/.env"

    for py_svc in ("backend", "notification-dispatcher", "sla-monitor", "notification-simulator"):
        env = data["services"][py_svc]["environment"]
        assert env.get("NYAY_IGNORE_ENV_FILE") == "true"
        assert env.get("PYTHONDONTWRITEBYTECODE") == "1"

    assert data["services"]["notification-dispatcher"]["environment"]["NYAY_NOTIFICATION_COMPOSE_LOCAL"] == "true"
    assert "NYAY_NOTIFICATION_COMPOSE_LOCAL" not in data["services"]["backend"]["environment"]
    assert "NYAY_NOTIFICATION_COMPOSE_LOCAL" not in data["services"]["sla-monitor"]["environment"]

    fake_env = tmp_path / ".env"
    fake_env.write_text(
        "SUPABASE_URL=https://leaked-hosted.supabase.co\n"
        "SUPABASE_SECRET_KEY=sb_secret_should_never_load\n",
        encoding="utf-8",
    )
    assert Settings(_env_file=fake_env).supabase_url == "https://leaked-hosted.supabase.co"
    monkeypatch.setenv("NYAY_IGNORE_ENV_FILE", "true")
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_SECRET_KEY", raising=False)
    monkeypatch.setattr(config_mod, "ENV_FILE", fake_env)
    get_settings.cache_clear()
    try:
        isolated_settings = get_settings()
        assert isolated_settings.supabase_url is None
        assert isolated_settings.supabase_secret_key is None
    finally:
        get_settings.cache_clear()


def test_init_notifications_local_psql_migration_order_and_safety_contracts() -> None:
    sql = _INIT_PSQL_PATH.read_text(encoding="utf-8")
    ir_targets = re.findall(r"^\\ir\s+(\S+)\s*$", sql, flags=re.MULTILINE)
    assert ir_targets == _EXPECTED_MIGRATION_ORDER
    for rel in ir_targets:
        resolved = (_INIT_PSQL_PATH.parent / rel).resolve()
        assert resolved.is_file(), f"Missing SQL include target: {resolved}"

    assert r"\set ON_ERROR_STOP on" in sql
    assert "pg_advisory_lock(640064001)" in sql
    assert "pg_advisory_unlock(640064001)" in sql
    assert "BEGIN TRANSACTION READ ONLY;" in sql
    assert "nyay_grievance_test_v1" in sql
    assert "pg_stat_ssl" in sql

    upper_sql = sql.upper()
    for forbidden in ("DROP TABLE", "DROP SCHEMA", "TRUNCATE ", "DELETE FROM "):
        assert forbidden not in upper_sql
    assert "dept_cnt <> 20 OR cat_cnt <> 30 OR hist_cnt <> 800 OR taluka_cnt <> 16" in sql


# ---------------------------------------------------------------------------
# Phase 6.4 Corrective Regression Tests (FIX-01 through FIX-08)
# ---------------------------------------------------------------------------


def test_fix01_fix03_fix04_preservation_fixture_matches_migrations_006_and_010(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Behavioral verification of _seed_controlled_preservation_fixtures SQL, SLA threshold, and timestamps."""
    # 1. Verify Migration 006 grievance_events column list exactly matches PRESERVATION_GRIEVANCE_EVENT_INSERT_SQL
    mig006 = _MIGRATION_006_PATH.read_text(encoding="utf-8")
    ev_cols = re.search(r"INSERT INTO app\.grievance_events \(([^)]+)\)", PRESERVATION_GRIEVANCE_EVENT_INSERT_SQL)
    assert ev_cols is not None
    parsed_cols = [c.strip() for c in ev_cols.group(1).split(",")]
    assert parsed_cols == [
        "id",
        "grievance_id",
        "event_type",
        "previous_status",
        "new_status",
        "actor_type",
        "actor_user_id",
        "occurred_at",
        "event_sequence",
        "citizen_visible",
        "metadata",
    ]
    verifier_src = Path(p64_mod.__file__).read_text(encoding="utf-8")
    for nonexistent in ("actor_role_snapshot", "event_metadata", "WARNING_24H"):
        assert nonexistent not in verifier_src
    for col in parsed_cols:
        assert f"\n    {col} " in mig006

    # 2. Verify Alert enum matches Migration 010 sla_alert_claims CHECK constraint
    mig010 = _MIGRATION_010_PATH.read_text(encoding="utf-8")
    assert "CHECK (threshold IN ('warning', 'overdue'))" in mig010
    assert Alert.WARNING.value == "warning"
    assert Alert.OVERDUE.value == "overdue"

    # 3. Behaviorally run _seed_controlled_preservation_fixtures against a recording mock engine
    db_clock = datetime(2026, 7, 10, 12, 30, 0, tzinfo=UTC)
    recorded: list[tuple[str, dict[str, object] | None]] = []

    class _FakeRes:
        def __init__(self, val=None):
            self._val = val

        def scalar_one(self):
            return self._val

    class _FakeConn:
        def execute(self, stmt, params=None):
            sql = str(stmt)
            recorded.append((sql, dict(params) if isinstance(params, dict) else None))
            if "SELECT pg_catalog.now()" in sql:
                return _FakeRes(db_clock)
            return _FakeRes(1)

    class _FakeTx:
        def __enter__(self):
            return _FakeConn()

        def __exit__(self, *_a):
            return False

    class _FakeEngine:
        def __init__(self):
            self.disposed = False

        def begin(self):
            return _FakeTx()

        def dispose(self):
            self.disposed = True

    fake_engine = _FakeEngine()
    monkeypatch.setattr(p64_mod, "create_engine", lambda *_a, **_kw: fake_engine)
    out = p64_mod._seed_controlled_preservation_fixtures(
        "postgresql+psycopg://nyay_grievance_test:pass@127.0.0.1:54343/nyay_grievance_test?sslmode=require"
    )
    assert fake_engine.disposed is True
    assert set(out.keys()) == {"grievance_id", "outbox_id", "delivery_id"}

    # Verify PostgreSQL server timestamp queried first and reused consistently across all rows
    assert "SELECT pg_catalog.now()" in recorded[0][0]
    by_target = {sql: params for sql, params in recorded}

    grv_params = next(p for s, p in recorded if "INSERT INTO app.grievances" in s)
    assert grv_params is not None
    assert _TRK_RE.fullmatch(str(grv_params["trk"]))
    assert grv_params["now"] == db_clock
    assert grv_params["due"] == db_clock + timedelta(days=5)

    ev_sql, ev_params = next((s, p) for s, p in recorded if "INSERT INTO app.grievance_events" in s)
    assert ev_params is not None and ev_params["now"] == db_clock
    assert "'SUBMITTED', NULL, 'SUBMITTED', 'CITIZEN'" in ev_sql
    assert "'{}'::jsonb" in ev_sql

    dlv_sql, dlv_params = next((s, p) for s, p in recorded if "INSERT INTO app.notification_deliveries" in s)
    assert dlv_params is not None and dlv_params["now"] == db_clock
    assert "created_at, updated_at" in dlv_sql
    assert "last_attempt_at, delivered_at" in dlv_sql

    sla_params = next(p for s, p in recorded if "INSERT INTO app.sla_alert_claims" in s)
    assert sla_params is not None
    assert sla_params["threshold"] in {"warning", "overdue"}
    assert sla_params["due"] == db_clock + timedelta(days=5)
    assert sla_params["now"] == db_clock
    assert len(by_target) >= 11


def test_fix02_canonical_fingerprint_invocation_empty_tables_and_mutation_detection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Behavioral verification of FIX-02: exact 3-arg compute_canonical_rows_digest & mutation sensitivity."""
    monkeypatch.setattr(
        p64_mod,
        "collect_phase6_2_table_fingerprints",
        lambda _conn, include_notifications=True: (
            {"notification_outbox": 1, "sla_alert_claims": 1},
            {"notification_outbox": "a" * 64, "sla_alert_claims": "b" * 64},
        ),
    )

    class _FakeRows:
        def __init__(self, rows):
            self._rows = rows

        def all(self):
            return list(self._rows)

    def _make_conn(history_feedback: str, *, empty_talukas: bool = False):
        class _Conn:
            def execute(self, stmt):
                sql = str(stmt)
                if "FROM app.talukas" in sql:
                    return _FakeRows([] if empty_talukas else [("Hadgaon",), ("Nanded",)])
                if "FROM app.department_directory" in sql:
                    return _FakeRows([("D001", "Public Works Department", False)])
                if "FROM app.grievance_category_master" in sql:
                    return _FakeRows([("C001", "Roads", "Potholes", "D001", 5, False)])
                if "FROM app.mock_grievance_history" in sql:
                    return _FakeRows([("H0001", "Pothole report", "C001", "D001", history_feedback, "SYNTHETIC_DEMO")])
                raise AssertionError(f"Unexpected SQL: {sql}")

        return _Conn()

    fp1 = capture_full_fingerprints_from_connection(_make_conn("Original feedback"))
    fp2 = capture_full_fingerprints_from_connection(_make_conn("Original feedback"))
    fp_mutated = capture_full_fingerprints_from_connection(_make_conn("PHASE64_PRESERVED_HISTORICAL_MODIFICATION"))
    fp_empty = capture_full_fingerprints_from_connection(_make_conn("Original feedback", empty_talukas=True))

    # Deterministic equality & types
    assert fp1 == fp2
    for table_name in EXTRA_FINGERPRINT_TABLES:
        assert isinstance(fp1["counts"][table_name], int)  # type: ignore[index]
        digest = fp1["digests"][table_name]  # type: ignore[index]
        assert isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest)

    # Single-cell mutation changes ONLY mock_grievance_history digest
    assert fp1["digests"]["mock_grievance_history"] != fp_mutated["digests"]["mock_grievance_history"]  # type: ignore[index]
    assert fp1["digests"]["talukas"] == fp_mutated["digests"]["talukas"]  # type: ignore[index]

    # Empty table produces count=0 and valid deterministic SHA-256 digest
    assert fp_empty["counts"]["talukas"] == 0  # type: ignore[index]
    assert re.fullmatch(r"[0-9a-f]{64}", fp_empty["digests"]["talukas"])  # type: ignore[index]
    assert fp_empty["digests"]["talukas"] != fp1["digests"]["talukas"]  # type: ignore[index]


def test_fix05_all_embedded_python_probes_compile_cleanly() -> None:
    """Every embedded Python probe string executed inside Compose containers must compile without SyntaxError."""
    assert len(ALL_EMBEDDED_PYTHON_PROBES) >= 5
    for name, src in ALL_EMBEDDED_PYTHON_PROBES.items():
        compiled = compile(src, f"<phase64:{name}>", "exec")
        assert compiled is not None


def test_fix06_simulator_template_mount_and_multilingual_api_behavior(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify read-only template mount in Compose and real multilingual rendering/auth/replay in simulator."""
    data = yaml.safe_load(_COMPOSE_PATH.read_text(encoding="utf-8"))
    sim_vols = [str(v) for v in data["services"]["notification-simulator"]["volumes"]]
    assert "./automation/n8n/templates:/workspace/automation/n8n/templates:ro" in sim_vols
    for fname in ("en.json", "hi.json", "mr.json"):
        assert (_TEMPLATES_DIR / fname).is_file()

    # Behavioral simulator API test across en/mr/hi, replay, invalid signature 401, and mismatch 422
    sim_db = tmp_path / "sim.sqlite"
    event_secret = "unit-sim-event-secret"
    callback_secret = "unit-sim-callback-secret"
    monkeypatch.setenv("N8N_EVENT_SECRET", event_secret)
    monkeypatch.setenv("N8N_CALLBACK_SECRET", callback_secret)
    monkeypatch.setenv("N8N_SIMULATOR_DB", str(sim_db))
    monkeypatch.setenv("SIMULATE_SMS_FAILURE", "0")

    now_ts = int(time.time())
    expected_texts = {
        "en": "Grievance registered.",
        "mr": "तक्रार नोंदवली आहे.",
        "hi": "शिकायत दर्ज हो गई है।",
    }
    with TestClient(simulator_app) as client:
        for locale, expected_msg in expected_texts.items():
            evt = DeliveryEvent(
                event_id=f"evt-{locale}",
                action_key=f"ak-{locale}",
                delivery_id=f"dlv-{locale}",
                trace_id=f"trc-{locale}",
                alias="citizen-demo",
                locale=locale,  # type: ignore[arg-type]
                template="grievance_registered",
                channel="email",
            )
            assert render_message(evt) == expected_msg
            body = evt.model_dump_json().encode("utf-8")
            sig = signature(body, now_ts, event_secret)
            resp = client.post(
                "/internal/n8n/citizen",
                content=body,
                headers={
                    "Content-Type": "application/json",
                    "X-Event-Timestamp": str(now_ts),
                    "X-Event-Signature": sig,
                },
            )
            assert resp.status_code == 200
            cb = resp.json()
            verify(cb["payload"].encode("utf-8"), int(cb["timestamp"]), cb["signature"], callback_secret, int(time.time()))
            assert json.loads(cb["payload"])["replay"] is False

        # Duplicate replay -> HTTP 200 with replay=True
        mr_body = DeliveryEvent(
            event_id="evt-mr",
            action_key="ak-mr",
            delivery_id="dlv-mr",
            trace_id="trc-mr",
            alias="citizen-demo",
            locale="mr",
            template="grievance_registered",
            channel="email",
        ).model_dump_json().encode("utf-8")
        mr_sig = signature(mr_body, now_ts, event_secret)
        dup = client.post(
            "/internal/n8n/citizen",
            content=mr_body,
            headers={"Content-Type": "application/json", "X-Event-Timestamp": str(now_ts), "X-Event-Signature": mr_sig},
        )
        assert dup.status_code == 200 and json.loads(dup.json()["payload"])["replay"] is True

        # Invalid signature -> HTTP 401
        bad_sig = client.post(
            "/internal/n8n/citizen",
            content=mr_body,
            headers={"Content-Type": "application/json", "X-Event-Timestamp": str(now_ts), "X-Event-Signature": "0" * 64},
        )
        assert bad_sig.status_code == 401

        # Alias / route mismatch -> HTTP 422
        bad_route = client.post(
            "/internal/n8n/supervisor",
            content=mr_body,
            headers={"Content-Type": "application/json", "X-Event-Timestamp": str(now_ts), "X-Event-Signature": mr_sig},
        )
        assert bad_route.status_code == 422

    # Verify rendered multilingual messages persisted in mock_inbox without duplicates
    with sqlite3.connect(sim_db) as conn:
        inbox = dict(conn.execute("SELECT delivery_id, message FROM mock_inbox").fetchall())
    assert inbox == {f"dlv-{loc}": msg for loc, msg in expected_texts.items()}


def test_fix07_compose_synthetic_enqueue_validation_and_rejection_matrix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Behavioral verification of Compose disposable synthetic enqueue validation and rejection cases."""
    valid_url = "postgresql+psycopg://nyay_grievance_test:disposable@postgres:5432/nyay_grievance_test?sslmode=require"
    monkeypatch.setenv("TEST_DISPOSABLE_MUTATION", "true")
    monkeypatch.setenv("TEST_DATABASE_MARKER", "nyay_grievance_test_v1")
    monkeypatch.setenv("NYAY_NOTIFICATION_COMPOSE_LOCAL", "true")
    monkeypatch.delenv("TEST_DATABASE_URL", raising=False)

    good_settings = Settings(_env_file=None, app_env="development", database_url=valid_url)
    validated = disp_cli.validate_compose_synthetic_database_url(good_settings)
    assert validated.host == "postgres" and validated.port == 5432 and validated.query["sslmode"] == "require"

    # Reject hosted Supabase settings, production/staging, bad host/port/db/user/sslmode/query/conflict
    bad_settings_cases = [
        Settings(_env_file=None, app_env="production", cors_allowed_origins=["https://nyay.example"], database_url=valid_url),
        Settings(_env_file=None, app_env="staging", database_url=valid_url),
        Settings(_env_file=None, app_env="development", database_url=valid_url, supabase_url="https://x.supabase.co"),
        Settings(_env_file=None, app_env="development", database_url="postgresql+psycopg://nyay_grievance_test:p@db.example.supabase.co:5432/nyay_grievance_test?sslmode=require"),
        Settings(_env_file=None, app_env="development", database_url="postgresql+psycopg://nyay_grievance_test:p@127.0.0.1:54333/nyay_grievance_test?sslmode=require"),
        Settings(_env_file=None, app_env="development", database_url="postgresql+psycopg://nyay_grievance_test:p@postgres:5433/nyay_grievance_test?sslmode=require"),
        Settings(_env_file=None, app_env="development", database_url="postgresql+psycopg://postgres:p@postgres:5432/postgres?sslmode=require"),
        Settings(_env_file=None, app_env="development", database_url="postgresql+psycopg://nyay_grievance_test:p@postgres:5432/nyay_grievance_test?sslmode=disable"),
        Settings(_env_file=None, app_env="development", database_url="postgresql+psycopg://nyay_grievance_test:p@postgres:5432/nyay_grievance_test?sslmode=require&options=-csearch_path=evil"),
    ]
    for cfg in bad_settings_cases:
        with pytest.raises((RuntimeError, InvalidDatabaseUrlError)):
            disp_cli.validate_compose_synthetic_database_url(cfg)

    # Reject missing opt-in / missing compose flag / wrong marker / conflicting TEST_DATABASE_URL
    for env_key, bad_val in (
        ("TEST_DISPOSABLE_MUTATION", "false"),
        ("NYAY_NOTIFICATION_COMPOSE_LOCAL", "false"),
        ("TEST_DATABASE_MARKER", "wrong_marker"),
        ("TEST_DATABASE_URL", "postgresql+psycopg://nyay_grievance_test:p@127.0.0.1:54331/nyay_grievance_test"),
    ):
        with monkeypatch.context() as mp:
            mp.setenv(env_key, bad_val)
            with pytest.raises(RuntimeError):
                disp_cli.validate_compose_synthetic_database_url(good_settings)

    # Behavioral verify_connected_disposable_session on the exact active write session
    class _FakeSess:
        def __init__(self, *, db="nyay_grievance_test", user="nyay_grievance_test", ssl=True, markers=None):
            self._db = db
            self._user = user
            self._ssl = ssl
            self._markers = ["nyay_grievance_test_v1"] if markers is None else markers

        def execute(self, stmt):
            sql = str(stmt)
            if "current_database()" in sql:
                return SimpleNamespace(one=lambda: (self._db, self._user))
            if "pg_stat_ssl" in sql:
                return SimpleNamespace(scalar_one_or_none=lambda: self._ssl)
            if "to_regclass" in sql:
                return SimpleNamespace(scalar_one_or_none=lambda: "app.test_environment_marker")
            if "FROM app.test_environment_marker" in sql:
                return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: list(self._markers)))
            raise AssertionError(f"Unexpected SQL: {sql}")

    disp_cli.verify_connected_disposable_session(
        _FakeSess(),  # type: ignore[arg-type]
        expected_db="nyay_grievance_test",
        expected_user="nyay_grievance_test",
        require_ssl=True,
    )
    for bad_sess in (
        _FakeSess(ssl=False),
        _FakeSess(db="postgres"),
        _FakeSess(user="postgres"),
        _FakeSess(markers=[]),
        _FakeSess(markers=["wrong_marker"]),
    ):
        with pytest.raises(RuntimeError):
            disp_cli.verify_connected_disposable_session(
                bad_sess,  # type: ignore[arg-type]
                expected_db="nyay_grievance_test",
                expected_user="nyay_grievance_test",
                require_ssl=True,
            )


def test_fix08_strict_project_allowlist_and_mocked_destructive_cleanup_guards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify FIX-08 positive allowlist, env stripping, ownership verification, and zero unsafe subprocess calls."""
    # 1. Valid CI and local disposable projects
    ci_env = {"GITHUB_ACTIONS": "true", "GITHUB_RUN_ID": "987654", "GITHUB_RUN_ATTEMPT": "2"}
    assert validate_disposable_compose_project("nyay_ci_p64_987654_2", env=ci_env) == "nyay_ci_p64_987654_2"
    with pytest.raises(UnsafeComposeIsolationError):
        validate_disposable_compose_project("nyay_ci_p64_111111_1", env=ci_env)

    local_proj = generate_local_disposable_project()
    assert validate_disposable_compose_project(
        local_proj,
        env={"NYAY_ALLOW_LOCAL_DESTRUCTIVE_COMPOSE_TEST": "true"},
    ) == local_proj

    # Local run WITHOUT explicit destructive opt-in MUST fail
    with pytest.raises(UnsafeComposeIsolationError):
        validate_disposable_compose_project(local_proj, env={})

    # Reserved, arbitrary, empty, whitespace, or traversal names MUST fail
    for bad_proj in (
        "nyay-saathi-notifications-local",
        "",
        "   ",
        "nyay_local_p64_../escape",
        "nyay_local_p64_short",
        "arbitrary_dev_project",
        "nyay_local_p64_0123456789ab ",
    ):
        with pytest.raises(UnsafeComposeIsolationError):
            validate_disposable_compose_project(
                bad_proj,
                env={"NYAY_ALLOW_LOCAL_DESTRUCTIVE_COMPOSE_TEST": "true"},
            )

    # 2. Subprocess env strips ALL 10 dangerous Docker/Compose redirect variables
    clean_env = build_isolated_subprocess_env(
        {
            "PATH": "/usr/bin",
            "DOCKER_HOST": "tcp://remote.example:2375",
            "DOCKER_CONTEXT": "prod-context",
            "DOCKER_TLS_VERIFY": "1",
            "DOCKER_CERT_PATH": "/tmp/certs",
            "DOCKER_CONFIG": "/tmp/docker-cfg",
            "COMPOSE_PROJECT_NAME": "nyay-saathi-notifications-local",
            "COMPOSE_FILE": "/evil/compose.yml",
            "COMPOSE_PROFILES": "all",
            "COMPOSE_ENV_FILES": "/evil/.env",
            "COMPOSE_PATH_SEPARATOR": ";",
        },
        {"POSTGRES_HOST_PORT": "54343"},
    )
    for stripped in STRIPPED_DOCKER_OVERRIDE_ENVS:
        assert stripped not in clean_env

    # 3. Mocked subprocess proves rejected projects & unowned volumes NEVER invoke destructive Docker commands
    calls: list[list[str]] = []
    valid_token = generate_run_token()

    def _recording_run(cmd, **_kwargs):
        calls.append(list(cmd))
        if cmd[:3] == ["docker", "ps", "-a"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=f"existing-cid\t{local_proj}-postgres-1\n", stderr="")
        if cmd[:3] == ["docker", "volume", "ls"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{local_proj}_nyay_notifications_pg_data\n", stderr="")
        if cmd[:3] == ["docker", "network", "ls"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        if cmd[:3] == ["docker", "volume", "inspect"]:
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout=json.dumps(
                    [
                        {
                            "Name": f"{local_proj}_nyay_notifications_pg_data",
                            "Labels": {COMPOSE_PROJECT_LABEL_KEY: "nyay-saathi-notifications-local"},
                        }
                    ]
                ),
                stderr="",
            )
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(p64_mod.subprocess, "run", _recording_run)
    local_env = {
        "NYAY_ALLOW_LOCAL_DESTRUCTIVE_COMPOSE_TEST": "true",
        "DOCKER_HOST": "unix:///var/run/docker.sock",
    }

    # Rejected project -> ZERO subprocess calls at all
    with pytest.raises(UnsafeComposeIsolationError):
        safe_destructive_compose_cleanup("nyay-saathi-notifications-local", local_env, run_token=valid_token)
    assert calls == []

    # Invalid run token -> ZERO subprocess calls at all
    with pytest.raises(UnsafeComposeIsolationError):
        safe_destructive_compose_cleanup(local_proj, local_env, run_token="not-a-valid-token")
    assert calls == []

    # Pre-existing resources detected -> refuses BEFORE any compose up or destructive removal
    with pytest.raises(UnsafeComposeIsolationError):
        verify_no_preexisting_project_resources(local_proj, local_env)
    assert not any(c[:2] == ["docker", "rm"] or c[:3] in (["docker", "volume", "rm"], ["docker", "network", "rm"]) or "down" in c for c in calls)

    # Foreign volume label -> refuses BEFORE any destructive command
    calls.clear()
    with pytest.raises(UnsafeComposeIsolationError):
        safe_destructive_compose_cleanup(local_proj, local_env, run_token=valid_token)
    assert not any(c[:2] == ["docker", "rm"] or c[:3] in (["docker", "volume", "rm"], ["docker", "network", "rm"]) or "down" in c for c in calls)

    # 4. Sanitizer redacts passwords, URLs with userinfo, and secrets
    sanitized = sanitize_diagnostic(
        "postgresql+psycopg://user:supersecret@postgres:5432/db password=rawpass secret=my_tok",
        secrets_to_redact=("supersecret", "my_tok"),
    )
    assert "supersecret" not in sanitized
    assert "rawpass" not in sanitized
    assert "my_tok" not in sanitized


def _expected_compose_build_contexts(repo_root: Path) -> set[str]:
    """Return strictly accepted host paths for backend.build.context (POSIX or exact wslpath -w)."""
    expected = {str(repo_root)}
    wslpath_bin = shutil.which("wslpath")
    if wslpath_bin is not None:
        proc = subprocess.run(
            [wslpath_bin, "-w", str(repo_root)],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        translated = proc.stdout.strip()
        if proc.returncode == 0 and translated:
            expected.add(translated)
    return expected


def test_expected_compose_build_contexts_accepts_posix_and_exact_wslpath(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = Path("/home/example/repo")
    wsl_path = r"\\wsl.localhost\SomeDistro\home\example\repo"

    def _fake_run(cmd, **_kwargs):
        assert cmd == ["/usr/bin/wslpath", "-w", str(repo)]
        return subprocess.CompletedProcess(cmd, 0, stdout=f"{wsl_path}\n", stderr="")

    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/wslpath" if name == "wslpath" else None)
    monkeypatch.setattr(subprocess, "run", _fake_run)

    accepted = _expected_compose_build_contexts(repo)
    assert accepted == {str(repo), wsl_path}
    assert r"\\wsl.localhost\OtherDistro\home\example\repo" not in accepted


def test_build_isolated_subprocess_env_preserves_disposable_run_id_override() -> None:
    run_token = generate_run_token()
    env = build_isolated_subprocess_env(
        {
            "PATH": "/usr/bin",
            "DOCKER_HOST": "tcp://remote.example:2375",
            "COMPOSE_FILE": "/evil/compose.yml",
            "NYAY_DISPOSABLE_RUN_ID": "stale-inherited-run-id",
        },
        {"NYAY_DISPOSABLE_RUN_ID": run_token},
    )
    assert env["NYAY_DISPOSABLE_RUN_ID"] == run_token
    for stripped in STRIPPED_DOCKER_OVERRIDE_ENVS:
        assert stripped not in env


def test_compose_renders_cleanly_when_docker_cli_available() -> None:
    docker_bin = shutil.which("docker")
    if docker_bin is None:
        pytest.skip("docker CLI not available in PATH")

    run_token = generate_run_token()
    env = build_isolated_subprocess_env(
        dict(os.environ),
        {
            "NYAY_DISPOSABLE_RUN_ID": run_token,
            "N8N_EVENT_SECRET": "offline-test-event-secret-01",
            "N8N_CALLBACK_SECRET": "offline-test-callback-secret-02",
            "N8N_WEBHOOK_HEADER_VALUE": "offline-test-webhook-key-03",
            "N8N_ENCRYPTION_KEY": "offline-test-n8n-enc-key-04",
        },
    )
    assert env["NYAY_DISPOSABLE_RUN_ID"] == run_token
    proc = subprocess.run(
        [
            docker_bin,
            "compose",
            "-p",
            "nyay_local_p64_0123456789abcdef",
            "-f",
            str(_COMPOSE_PATH),
            "-f",
            str(_REPO_ROOT / "scripts" / "ci" / "docker-compose.notifications.ownership.yml"),
            "config",
        ],
        cwd=str(_REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    rendered = yaml.safe_load(proc.stdout)
    db_init = rendered["services"]["db-init"]
    assert db_init["entrypoint"] == [
        "psql",
        "-h",
        "postgres",
        "-p",
        "5432",
        "-X",
        "-w",
        "-v",
        "ON_ERROR_STOP=1",
        "-f",
        "/sql/test/init_notifications_local.psql",
    ]
    assert db_init["environment"]["PGUSER"] == "nyay_grievance_test"
    assert db_init["environment"]["PGDATABASE"] == "nyay_grievance_test"
    assert db_init["environment"]["PGSSLMODE"] == "require"
    assert db_init["labels"][DISPOSABLE_PHASE_LABEL_KEY] == DISPOSABLE_PHASE_LABEL_VALUE
    assert db_init["labels"][DISPOSABLE_RUN_LABEL_KEY] == run_token
    assert "ssl=on" in rendered["services"]["postgres"]["command"]
    backend = rendered["services"]["backend"]
    assert backend["build"]["context"] in _expected_compose_build_contexts(_REPO_ROOT)
    assert backend["build"]["dockerfile"] == "backend/Dockerfile"
    assert backend["image"] == f"nyay-p64-backend:{run_token}"
    assert backend["working_dir"] == "/workspace"
    assert backend["command"][:3] == ["python", "-m", "uvicorn"]
    assert "pip install" not in " ".join(backend["command"])
    assert backend["environment"]["NYAY_IGNORE_ENV_FILE"] == "true"
    assert "postgres" in backend["depends_on"]
    assert "db-init" in backend["depends_on"]
    backend_mounts = {volume["target"]: volume for volume in backend["volumes"]}
    assert set(backend_mounts) >= {
        "/workspace/backend/__init__.py",
        "/workspace/backend/app",
        "/workspace/backend/requirements.txt",
        "/workspace/data",
    }
    assert backend_mounts["/workspace/backend/app"]["read_only"] is True
    assert backend["ports"][0]["target"] == 8000
    assert rendered["services"]["notification-dispatcher"]["environment"]["NYAY_NOTIFICATION_COMPOSE_LOCAL"] == "true"
    sim_targets = {v["target"]: v.get("read_only") for v in rendered["services"]["notification-simulator"]["volumes"]}
    assert sim_targets["/workspace/automation/n8n/templates"] is True
    for vol_key in ("nyay_notifications_pg_data", "nyay_notifications_pg_tls", "nyay_simulator_sqlite", "nyay_n8n_data"):
        vol_labels = rendered["volumes"][vol_key]["labels"]
        assert vol_labels[DISPOSABLE_PHASE_LABEL_KEY] == DISPOSABLE_PHASE_LABEL_VALUE
        assert vol_labels[DISPOSABLE_RUN_LABEL_KEY] == run_token
    assert rendered["networks"]["default"]["labels"][DISPOSABLE_RUN_LABEL_KEY] == run_token


def test_phase64_ci_workflow_contract() -> None:
    wf_raw = _WORKFLOW_PATH.read_text(encoding="utf-8")
    wf = yaml.safe_load(wf_raw)
    assert wf["name"] == "Phase 6.4 Local Compose Bootstrap & TLS Integration"
    assert wf["permissions"] == {"contents": "read"}
    assert "continue-on-error" not in wf_raw
    assert "verify_phase_6_4_compose_bootstrap" in wf_raw
    assert "--fallback-cleanup" in wf_raw
    assert "docker-compose.notifications.ownership.yml" in wf_raw
    assert "preservation.json" in wf_raw
    assert "tls.json" in wf_raw
    assert "secrets." not in wf_raw


# ---------------------------------------------------------------------------
# Phase 6.4 FIX-08 Deep Behavioral Cleanup Ownership Regression Suite (TEST-01..TEST-16)
# ---------------------------------------------------------------------------


def _is_destructive_docker_cmd(cmd: list[str]) -> bool:
    if cmd[:2] == ["docker", "rm"]:
        return True
    if cmd[:3] in (["docker", "volume", "rm"], ["docker", "network", "rm"]):
        return True
    if cmd[:2] == ["docker", "compose"] and ("down" in cmd or "rm" in cmd):
        return True
    return False


class _MockDockerDaemon:
    """In-memory mock Docker Engine for deterministic behavioral ownership & cleanup testing."""

    def __init__(
        self,
        *,
        context_host: str = "unix:///var/run/docker.sock",
        containers: list[dict[str, object]] | None = None,
        volumes: list[dict[str, object]] | None = None,
        networks: list[dict[str, object]] | None = None,
        fail_rm: bool = False,
    ) -> None:
        self.context_host = context_host
        self.containers: dict[str, dict[str, object]] = {str(c["Id"]): dict(c) for c in (containers or [])}
        self.volumes: dict[str, dict[str, object]] = {str(v["Name"]): dict(v) for v in (volumes or [])}
        self.networks: dict[str, dict[str, object]] = {str(n["Id"]): dict(n) for n in (networks or [])}
        self.fail_rm = fail_rm
        self.calls: list[list[str]] = []

    @property
    def destructive_calls(self) -> list[list[str]]:
        return [c for c in self.calls if _is_destructive_docker_cmd(c)]

    def run(self, cmd: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(cmd))
        if cmd[:3] == ["docker", "context", "inspect"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{self.context_host}\n", stderr="")

        if cmd[:3] == ["docker", "ps", "-a"]:
            # Support --filter label=k=v and --filter volume=name
            flt = None
            if "--filter" in cmd:
                flt = cmd[cmd.index("--filter") + 1]
            fmt = cmd[cmd.index("--format") + 1] if "--format" in cmd else "{{.ID}}"
            matched: list[dict[str, object]] = []
            for c in self.containers.values():
                labels = ((c.get("Config") or {}).get("Labels")) or {}  # type: ignore[union-attr]
                if flt is None:
                    matched.append(c)
                elif flt.startswith("label="):
                    k, v = flt[len("label=") :].split("=", 1)
                    if labels.get(k) == v:
                        matched.append(c)
                elif flt.startswith("volume="):
                    vname = flt[len("volume=") :]
                    mounts = c.get("Mounts") or []
                    if any(str(m.get("Name", "")) == vname for m in mounts):  # type: ignore[union-attr]
                        matched.append(c)
            lines = []
            for c in matched:
                if "{{.Names}}" in fmt:
                    lines.append(f"{c['Id']}\t{str(c['Name']).lstrip('/')}")
                else:
                    lines.append(str(c["Id"]))
            return subprocess.CompletedProcess(cmd, 0, stdout="\n".join(lines) + ("\n" if lines else ""), stderr="")

        if cmd[:3] == ["docker", "volume", "ls"]:
            flt = cmd[cmd.index("--filter") + 1] if "--filter" in cmd else None
            names: list[str] = []
            for v in self.volumes.values():
                labels = v.get("Labels") or {}
                if flt is None:
                    names.append(str(v["Name"]))
                elif flt.startswith("label="):
                    k, val = flt[len("label=") :].split("=", 1)
                    if isinstance(labels, dict) and labels.get(k) == val:
                        names.append(str(v["Name"]))
            return subprocess.CompletedProcess(cmd, 0, stdout="\n".join(names) + ("\n" if names else ""), stderr="")

        if cmd[:3] == ["docker", "network", "ls"]:
            flt = cmd[cmd.index("--filter") + 1] if "--filter" in cmd else None
            fmt = cmd[cmd.index("--format") + 1] if "--format" in cmd else "{{.ID}}"
            lines = []
            for n in self.networks.values():
                labels = n.get("Labels") or {}
                ok = True
                if flt and flt.startswith("label="):
                    k, val = flt[len("label=") :].split("=", 1)
                    ok = isinstance(labels, dict) and labels.get(k) == val
                if ok:
                    lines.append(f"{n['Id']}\t{n['Name']}" if "{{.Name}}" in fmt else str(n["Id"]))
            return subprocess.CompletedProcess(cmd, 0, stdout="\n".join(lines) + ("\n" if lines else ""), stderr="")

        if cmd[:3] == ["docker", "volume", "inspect"]:
            objs = [self.volumes[n] for n in cmd[3:] if n in self.volumes]
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(objs), stderr="")

        if cmd[:3] == ["docker", "container", "inspect"]:
            objs = [self.containers[cid] for cid in cmd[3:] if cid in self.containers]
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(objs), stderr="")

        if cmd[:3] == ["docker", "network", "inspect"]:
            objs = [self.networks[nid] for nid in cmd[3:] if nid in self.networks]
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(objs), stderr="")

        if cmd[:2] == ["docker", "rm"]:
            if self.fail_rm:
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="simulated docker rm failure")
            for cid in cmd[3:]:
                self.containers.pop(cid, None)
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        if cmd[:3] == ["docker", "volume", "rm"]:
            if self.fail_rm:
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="simulated volume rm failure")
            for vname in cmd[3:]:
                self.volumes.pop(vname, None)
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        if cmd[:3] == ["docker", "network", "rm"]:
            if self.fail_rm:
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="simulated network rm failure")
            for nid in cmd[3:]:
                self.networks.pop(nid, None)
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        raise AssertionError(f"Unexpected mocked docker command: {cmd}")


def _owned_labels(project: str, run_token: str) -> dict[str, str]:
    return {
        COMPOSE_PROJECT_LABEL_KEY: project,
        DISPOSABLE_PHASE_LABEL_KEY: DISPOSABLE_PHASE_LABEL_VALUE,
        DISPOSABLE_RUN_LABEL_KEY: run_token,
    }


def _make_owned_stack(project: str, run_token: str) -> tuple[list[dict[str, object]], list[dict[str, object]], list[dict[str, object]]]:
    labels = _owned_labels(project, run_token)
    vols = [
        {"Name": f"{project}_nyay_notifications_pg_data", "Labels": dict(labels)},
        {"Name": f"{project}_nyay_notifications_pg_tls", "Labels": dict(labels)},
    ]
    containers = [
        {
            "Id": "cid_pg_001",
            "Name": f"/{project}-postgres-1",
            "Config": {"Labels": dict(labels)},
            "Mounts": [
                {"Type": "volume", "Name": f"{project}_nyay_notifications_pg_data"},
                {"Type": "volume", "Name": f"{project}_nyay_notifications_pg_tls"},
            ],
        }
    ]
    networks = [
        {
            "Id": "nid_default_001",
            "Name": f"{project}_default",
            "Labels": dict(labels),
            "Containers": {"cid_pg_001": {"Name": f"{project}-postgres-1"}},
        }
    ]
    return containers, vols, networks


def test_fix08_t01_t13_t14_valid_owned_partial_and_empty_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    """TEST-01 (valid owned stack), TEST-13 (already cleaned no-op), TEST-14 (partial stack cleanup)."""
    project = generate_local_disposable_project()
    run_token = generate_run_token()
    env = {
        "NYAY_ALLOW_LOCAL_DESTRUCTIVE_COMPOSE_TEST": "true",
        "DOCKER_HOST": "unix:///var/run/docker.sock",
    }

    # TEST-01 + TEST-14: Partial owned stack (2 of 4 volumes + 1 container + 1 network)
    containers, vols, nets = _make_owned_stack(project, run_token)
    # Include an unrelated developer volume in the daemon to confirm it is NEVER touched
    vols_with_dev = vols + [
        {
            "Name": "nyay-saathi-notifications-local_nyay_n8n_data",
            "Labels": {COMPOSE_PROJECT_LABEL_KEY: "nyay-saathi-notifications-local"},
        }
    ]
    daemon = _MockDockerDaemon(containers=containers, volumes=vols_with_dev, networks=nets)
    monkeypatch.setattr(p64_mod.subprocess, "run", daemon.run)

    removed = safe_destructive_compose_cleanup(project, env, run_token=run_token)
    assert removed.container_ids == ("cid_pg_001",)
    assert set(removed.volume_names) == {
        f"{project}_nyay_notifications_pg_data",
        f"{project}_nyay_notifications_pg_tls",
    }
    assert removed.network_ids == ("nid_default_001",)
    assert "nyay-saathi-notifications-local_nyay_n8n_data" in daemon.volumes
    assert not any("--remove-orphans" in c for c in daemon.destructive_calls)

    # TEST-13: Repeated cleanup with no remaining resources is a clean no-op with ZERO destructive calls
    daemon.calls.clear()
    noop = safe_destructive_compose_cleanup(project, env, run_token=run_token)
    assert noop.is_empty
    assert daemon.destructive_calls == []


def test_fix08_t02_t03_t04_wrong_missing_or_mismatched_run_ownership_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TEST-02 (wrong run token), TEST-03 (missing ownership label), TEST-04 (ownership file mismatch)."""
    project = generate_local_disposable_project()
    run_token = generate_run_token()
    other_token = generate_run_token()
    env = {
        "NYAY_ALLOW_LOCAL_DESTRUCTIVE_COMPOSE_TEST": "true",
        "DOCKER_HOST": "unix:///var/run/docker.sock",
    }

    # TEST-02: Wrong per-run label on resources
    c, v, n = _make_owned_stack(project, other_token)
    d2 = _MockDockerDaemon(containers=c, volumes=v, networks=n)
    monkeypatch.setattr(p64_mod.subprocess, "run", d2.run)
    with pytest.raises(UnsafeComposeIsolationError, match="per-run ownership"):
        safe_destructive_compose_cleanup(project, env, run_token=run_token)
    assert d2.destructive_calls == []

    # TEST-03: Missing disposable run label
    c3, v3, n3 = _make_owned_stack(project, run_token)
    del v3[0]["Labels"][DISPOSABLE_RUN_LABEL_KEY]  # type: ignore[index]
    d3 = _MockDockerDaemon(containers=c3, volumes=v3, networks=n3)
    monkeypatch.setattr(p64_mod.subprocess, "run", d3.run)
    with pytest.raises(UnsafeComposeIsolationError, match="per-run ownership"):
        safe_destructive_compose_cleanup(project, env, run_token=run_token)
    assert d3.destructive_calls == []

    # TEST-04: Ownership file run_token mismatches requested token
    c4, v4, n4 = _make_owned_stack(project, run_token)
    d4 = _MockDockerDaemon(containers=c4, volumes=v4, networks=n4)
    monkeypatch.setattr(p64_mod.subprocess, "run", d4.run)
    own_file = tmp_path / "ownership.json"
    own_file.write_text(
        json.dumps({"project": project, "phase": "6.4", "run_token": other_token}),
        encoding="utf-8",
    )
    with pytest.raises(UnsafeComposeIsolationError, match="Ownership file run token"):
        safe_destructive_compose_cleanup(project, env, run_token=run_token, ownership_file=own_file)
    assert d4.destructive_calls == []


def test_fix08_t05_t06_t07_t08_foreign_external_and_unlabeled_resources_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TEST-05 (foreign volume w/ expected name), TEST-06 (foreign container/network), TEST-07 (external vol), TEST-08 (pre-existing unlabeled)."""
    project = generate_local_disposable_project()
    run_token = generate_run_token()
    env = {
        "NYAY_ALLOW_LOCAL_DESTRUCTIVE_COMPOSE_TEST": "true",
        "DOCKER_HOST": "unix:///var/run/docker.sock",
        "NYAY_DISPOSABLE_RUN_ID": run_token,
    }

    # TEST-05: Foreign volume carrying expected project volume name
    c5, v5, n5 = _make_owned_stack(project, run_token)
    v5[0]["Labels"] = {COMPOSE_PROJECT_LABEL_KEY: "nyay-saathi-notifications-local"}
    d5 = _MockDockerDaemon(containers=c5, volumes=v5, networks=n5)
    monkeypatch.setattr(p64_mod.subprocess, "run", d5.run)
    with pytest.raises(UnsafeComposeIsolationError):
        safe_destructive_compose_cleanup(project, env, run_token=run_token)
    assert d5.destructive_calls == []

    # TEST-06a: Unrelated container mounting a disposable volume
    c6, v6, n6 = _make_owned_stack(project, run_token)
    c6.append(
        {
            "Id": "cid_unrelated_999",
            "Name": "/dev-unrelated-app",
            "Config": {"Labels": {COMPOSE_PROJECT_LABEL_KEY: "other-project"}},
            "Mounts": [{"Type": "volume", "Name": f"{project}_nyay_notifications_pg_data"}],
        }
    )
    d6a = _MockDockerDaemon(containers=c6, volumes=v6, networks=n6)
    monkeypatch.setattr(p64_mod.subprocess, "run", d6a.run)
    with pytest.raises(UnsafeComposeIsolationError, match="unrelated container"):
        safe_destructive_compose_cleanup(project, env, run_token=run_token)
    assert d6a.destructive_calls == []

    # TEST-06b: Foreign network label / unrelated attached container
    c6b, v6b, n6b = _make_owned_stack(project, run_token)
    n6b[0]["Containers"]["cid_foreign_777"] = {"Name": "foreign-container"}  # type: ignore[index]
    d6b = _MockDockerDaemon(containers=c6b, volumes=v6b, networks=n6b)
    monkeypatch.setattr(p64_mod.subprocess, "run", d6b.run)
    with pytest.raises(UnsafeComposeIsolationError, match="unrelated attached container"):
        safe_destructive_compose_cleanup(project, env, run_token=run_token)
    assert d6b.destructive_calls == []

    # TEST-07a: Container referencing an external/shared volume not in verified disposable volumes
    c7, v7, n7 = _make_owned_stack(project, run_token)
    c7[0]["Mounts"].append({"Type": "volume", "Name": "shared_external_data"})  # type: ignore[union-attr]
    d7 = _MockDockerDaemon(containers=c7, volumes=v7, networks=n7)
    monkeypatch.setattr(p64_mod.subprocess, "run", d7.run)
    with pytest.raises(UnsafeComposeIsolationError, match="unverified or external volume"):
        safe_destructive_compose_cleanup(project, env, run_token=run_token)
    assert d7.destructive_calls == []

    # TEST-07b: Rendered Compose config declaring external: true volume is rejected before startup
    bad_rendered = {
        "name": project,
        "services": {s: {"labels": _owned_labels(project, run_token)} for s in p64_mod.EXPECTED_DISPOSABLE_SERVICES},
        "volumes": {
            "nyay_notifications_pg_data": {"name": f"{project}_nyay_notifications_pg_data", "external": True, "labels": _owned_labels(project, run_token)},
            "nyay_notifications_pg_tls": {"name": f"{project}_nyay_notifications_pg_tls", "labels": _owned_labels(project, run_token)},
            "nyay_simulator_sqlite": {"name": f"{project}_nyay_simulator_sqlite", "labels": _owned_labels(project, run_token)},
            "nyay_n8n_data": {"name": f"{project}_nyay_n8n_data", "labels": _owned_labels(project, run_token)},
        },
        "networks": {"default": {"name": f"{project}_default", "labels": _owned_labels(project, run_token)}},
    }
    monkeypatch.setattr(
        p64_mod.subprocess,
        "run",
        lambda cmd, **_kw: subprocess.CompletedProcess(cmd, 0, stdout=yaml.safe_dump(bad_rendered), stderr=""),
    )
    with pytest.raises(UnsafeComposeIsolationError, match="external or shared volume"):
        validate_rendered_disposable_compose_config(project, env, run_token=run_token)

    # TEST-08: Pre-existing UNLABELED volume with expected name rejects startup with ZERO destructive calls
    d8 = _MockDockerDaemon(
        volumes=[{"Name": f"{project}_nyay_notifications_pg_data", "Labels": None}],
    )
    monkeypatch.setattr(p64_mod.subprocess, "run", d8.run)
    with pytest.raises(UnsafeComposeIsolationError, match="pre-existing Docker resources"):
        verify_no_preexisting_project_resources(project, env)
    assert d8.destructive_calls == []


def test_fix08_t09_t10_t11_t12_remote_docker_host_context_dev_project_and_opt_in_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TEST-09 (remote DOCKER_HOST), TEST-10 (remote context), TEST-11 (dev project), TEST-12 (missing opt-in)."""
    # TEST-09: Remote DOCKER_HOST stripped from subprocess env & rejected by endpoint validator
    isolated = build_isolated_subprocess_env(
        {"DOCKER_HOST": "tcp://remote-prod.example:2375", "DOCKER_CONTEXT": "prod"},
        {},
    )
    assert "DOCKER_HOST" not in isolated and "DOCKER_CONTEXT" not in isolated
    for bad_ep in ("tcp://127.0.0.1:2375", "ssh://ops@prod-box", "https://docker.example:2376", "unix:///var/run/../docker.sock"):
        with pytest.raises(UnsafeComposeIsolationError):
            validate_local_docker_endpoint(bad_ep)
    assert validate_local_docker_endpoint("unix:///var/run/docker.sock") == "unix:///var/run/docker.sock"
    assert validate_local_docker_endpoint("npipe:////./pipe/dockerDesktopLinuxEngine") == "npipe:////./pipe/dockerDesktopLinuxEngine"

    # TEST-10: Active Docker context pointing to remote daemon is rejected with zero destructive calls
    remote_daemon = _MockDockerDaemon(context_host="ssh://ops@remote-docker.example")
    monkeypatch.setattr(p64_mod.subprocess, "run", remote_daemon.run)
    with pytest.raises(UnsafeComposeIsolationError, match="non-local or unapproved Docker daemon"):
        resolve_and_pin_local_docker_endpoint({"PATH": "/usr/bin"})
    assert remote_daemon.destructive_calls == []

    # TEST-11 & TEST-12: Developer project name and missing local opt-in both reject with zero calls
    local_proj = generate_local_disposable_project()
    run_token = generate_run_token()
    daemon = _MockDockerDaemon()
    monkeypatch.setattr(p64_mod.subprocess, "run", daemon.run)
    with pytest.raises(UnsafeComposeIsolationError):
        safe_destructive_compose_cleanup("nyay-saathi-notifications-local", {"NYAY_ALLOW_LOCAL_DESTRUCTIVE_COMPOSE_TEST": "true", "DOCKER_HOST": "unix:///var/run/docker.sock"}, run_token=run_token)
    with pytest.raises(UnsafeComposeIsolationError):
        safe_destructive_compose_cleanup(local_proj, {"DOCKER_HOST": "unix:///var/run/docker.sock"}, run_token=run_token)
    assert daemon.calls == []


def test_fix08_t15_primary_failure_remains_visible_when_cleanup_also_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TEST-15: If a test stage fails AND cleanup fails, primary exception surfaces and report records both."""
    project = generate_local_disposable_project()
    monkeypatch.setenv("NYAY_ALLOW_LOCAL_DESTRUCTIVE_COMPOSE_TEST", "true")
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setattr(p64_mod, "resolve_and_pin_local_docker_endpoint", lambda _e: "unix:///var/run/docker.sock")
    monkeypatch.setattr(p64_mod, "validate_rendered_disposable_compose_config", lambda *_a, **_kw: {})
    monkeypatch.setattr(p64_mod, "verify_no_preexisting_project_resources", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        p64_mod,
        "_run_compose",
        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("PRIMARY_TEST01_FAILURE")),
    )
    monkeypatch.setattr(
        p64_mod,
        "safe_destructive_compose_cleanup",
        lambda *_a, **_kw: (_ for _ in ()).throw(UnsafeComposeIsolationError("CLEANUP_OWNERSHIP_FAILURE")),
    )

    report_path = tmp_path / "report.json"
    with pytest.raises(RuntimeError, match="PRIMARY_TEST01_FAILURE"):
        p64_mod.run_suite(
            project=project,
            pg_port=54343,
            backend_port=18000,
            n8n_port=15678,
            output_path=report_path,
        )

    rep = json.loads(report_path.read_text(encoding="utf-8"))
    assert rep["overall"] == "FAIL"
    assert rep["tests"]["TEST-01_fresh_startup"] == "FAIL"
    assert rep["tests"]["TEST-02_second_initialization"] == "NOT RUN"
    assert rep["failure"]["error_type"] == "RuntimeError"
    assert "PRIMARY_TEST01_FAILURE" in rep["failure"]["detail"]
    assert rep["cleanup_error"]["error_type"] == "UnsafeComposeIsolationError"
    assert "CLEANUP_OWNERSHIP_FAILURE" in rep["cleanup_error"]["detail"]


def test_fix08_t16_fallback_github_actions_cleanup_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TEST-16: GitHub Actions fallback cleanup validates ownership metadata, run ID/attempt, and Docker labels."""
    project = "nyay_ci_p64_555001_1"
    run_token = generate_run_token()
    ci_env = {
        "GITHUB_ACTIONS": "true",
        "GITHUB_RUN_ID": "555001",
        "GITHUB_RUN_ATTEMPT": "1",
    }
    own_file = tmp_path / "ownership.json"

    # 1. Missing ownership file -> safe skip, zero Docker calls
    d_skip = _MockDockerDaemon()
    monkeypatch.setattr(p64_mod.subprocess, "run", d_skip.run)
    assert run_ci_fallback_cleanup(project=project, ownership_file=own_file, base_env=ci_env) == "SKIPPED_NO_OWNERSHIP_FILE"
    assert d_skip.calls == []

    # 2. Ownership file with mismatched GitHub run ID -> rejected, zero destructive calls
    own_file.write_text(
        json.dumps(
            {
                "project": project,
                "phase": "6.4",
                "run_token": run_token,
                "github_run_id": "999999",
                "github_run_attempt": "1",
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(UnsafeComposeIsolationError, match="GitHub Actions run identity"):
        run_ci_fallback_cleanup(project=project, ownership_file=own_file, base_env=ci_env)
    assert d_skip.destructive_calls == []

    # 3. Valid ownership file + verified owned Docker resources -> removes ONLY verified resources
    own_file.write_text(
        json.dumps(
            {
                "project": project,
                "phase": "6.4",
                "run_token": run_token,
                "github_run_id": "555001",
                "github_run_attempt": "1",
            }
        ),
        encoding="utf-8",
    )
    c, v, n = _make_owned_stack(project, run_token)
    d_ok = _MockDockerDaemon(containers=c, volumes=v, networks=n)
    monkeypatch.setattr(p64_mod.subprocess, "run", d_ok.run)
    assert run_ci_fallback_cleanup(project=project, ownership_file=own_file, base_env=ci_env) == "CLEANED_VERIFIED_RESOURCES"
    assert d_ok.containers == {} and d_ok.volumes == {} and d_ok.networks == {}

    # 4. Second fallback cleanup after removal -> idempotent NO_REMAINING_RESOURCES with zero destructive calls
    d_ok.calls.clear()
    assert run_ci_fallback_cleanup(project=project, ownership_file=own_file, base_env=ci_env) == "NO_REMAINING_RESOURCES"
    assert d_ok.destructive_calls == []
