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
    EXTRA_FINGERPRINT_TABLES,
    PRESERVATION_GRIEVANCE_EVENT_INSERT_SQL,
    UnsafeComposeIsolationError,
    build_isolated_subprocess_env,
    capture_full_fingerprints_from_connection,
    generate_local_disposable_project,
    safe_destructive_compose_cleanup,
    sanitize_diagnostic,
    validate_disposable_compose_project,
    verify_no_preexisting_project_resources,
    verify_owned_project_volumes,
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

    # 2. Subprocess env strips dangerous Docker/Compose redirect variables
    clean_env = build_isolated_subprocess_env(
        {
            "PATH": "/usr/bin",
            "COMPOSE_PROJECT_NAME": "nyay-saathi-notifications-local",
            "COMPOSE_FILE": "/evil/compose.yml",
            "DOCKER_CONTEXT": "prod-context",
            "COMPOSE_PROFILES": "all",
        },
        {"POSTGRES_HOST_PORT": "54343"},
    )
    for stripped in ("COMPOSE_PROJECT_NAME", "COMPOSE_FILE", "DOCKER_CONTEXT", "COMPOSE_PROFILES"):
        assert stripped not in clean_env

    # 3. Mocked subprocess proves rejected projects & unowned volumes NEVER invoke `down -v`
    calls: list[list[str]] = []

    def _recording_run(cmd, **_kwargs):
        calls.append(list(cmd))
        if cmd[:3] == ["docker", "ps", "-a"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="existing-container-id\n", stderr="")
        if cmd[:3] == ["docker", "volume", "ls"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="foreign_vol\n", stderr="")
        if cmd[:3] == ["docker", "volume", "inspect"]:
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout=json.dumps(
                    [{"Name": "foreign_vol", "Labels": {"com.docker.compose.project": "nyay-saathi-notifications-local"}}]
                ),
                stderr="",
            )
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(p64_mod.subprocess, "run", _recording_run)
    local_env = {"NYAY_ALLOW_LOCAL_DESTRUCTIVE_COMPOSE_TEST": "true"}

    # Rejected project -> ZERO subprocess calls at all
    with pytest.raises(UnsafeComposeIsolationError):
        safe_destructive_compose_cleanup("nyay-saathi-notifications-local", local_env, ownership_verified=True, run_token="tok")
    assert calls == []

    # Unverified ownership -> ZERO subprocess calls at all
    with pytest.raises(UnsafeComposeIsolationError):
        safe_destructive_compose_cleanup(local_proj, local_env, ownership_verified=False, run_token="tok")
    assert calls == []

    # Pre-existing resources detected -> refuses BEFORE any compose up or down -v
    with pytest.raises(UnsafeComposeIsolationError):
        verify_no_preexisting_project_resources(local_proj, local_env)
    assert not any("down" in c for c in calls)

    # Foreign volume label -> refuses BEFORE any `down -v`
    calls.clear()
    with pytest.raises(UnsafeComposeIsolationError):
        safe_destructive_compose_cleanup(local_proj, local_env, ownership_verified=True, run_token="tok")
    assert not any("down" in c for c in calls)

    # 4. Sanitizer redacts passwords, URLs with userinfo, and secrets
    sanitized = sanitize_diagnostic(
        "postgresql+psycopg://user:supersecret@postgres:5432/db password=rawpass secret=my_tok",
        secrets_to_redact=("supersecret", "my_tok"),
    )
    assert "supersecret" not in sanitized
    assert "rawpass" not in sanitized
    assert "my_tok" not in sanitized


def test_compose_renders_cleanly_when_docker_cli_available() -> None:
    docker_bin = shutil.which("docker")
    if docker_bin is None:
        pytest.skip("docker CLI not available in PATH")

    env = build_isolated_subprocess_env(
        dict(os.environ),
        {
            "N8N_EVENT_SECRET": "offline-test-event-secret-01",
            "N8N_CALLBACK_SECRET": "offline-test-callback-secret-02",
            "N8N_WEBHOOK_HEADER_VALUE": "offline-test-webhook-key-03",
            "N8N_ENCRYPTION_KEY": "offline-test-n8n-enc-key-04",
        },
    )
    proc = subprocess.run(
        [docker_bin, "compose", "-f", str(_COMPOSE_PATH), "config"],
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
    assert "ssl=on" in rendered["services"]["postgres"]["command"]
    assert rendered["services"]["backend"]["environment"]["NYAY_IGNORE_ENV_FILE"] == "true"
    assert rendered["services"]["notification-dispatcher"]["environment"]["NYAY_NOTIFICATION_COMPOSE_LOCAL"] == "true"
    sim_targets = {v["target"]: v.get("read_only") for v in rendered["services"]["notification-simulator"]["volumes"]}
    assert sim_targets["/workspace/automation/n8n/templates"] is True


def test_phase64_ci_workflow_contract() -> None:
    wf_raw = _WORKFLOW_PATH.read_text(encoding="utf-8")
    wf = yaml.safe_load(wf_raw)
    assert wf["name"] == "Phase 6.4 Local Compose Bootstrap & TLS Integration"
    assert wf["permissions"] == {"contents": "read"}
    assert "continue-on-error" not in wf_raw
    assert "verify_phase_6_4_compose_bootstrap" in wf_raw
    assert "safe_destructive_compose_cleanup" in wf_raw
    assert "preservation.json" in wf_raw
    assert "tls.json" in wf_raw
    assert "secrets." not in wf_raw
