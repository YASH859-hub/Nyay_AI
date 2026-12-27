"""Offline regression tests for Phase 6.4 Docker Compose and database bootstrap reliability."""

from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess

import pytest
import yaml

from backend.app.core import config as config_mod
from backend.app.core.config import Settings, get_settings
from backend.app.core.exceptions import InvalidDatabaseUrlError
from backend.app.database.connection import normalize_database_url

_REPO_ROOT = Path(__file__).resolve().parents[2]
_COMPOSE_PATH = _REPO_ROOT / "docker-compose.notifications.yml"
_INIT_PSQL_PATH = _REPO_ROOT / "scripts" / "sql" / "test" / "init_notifications_local.psql"
_WORKFLOW_PATH = _REPO_ROOT / ".github" / "workflows" / "phase-6-4-compose-bootstrap.yml"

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


def test_compose_services_volumes_and_dependencies_preserved() -> None:
    raw = _COMPOSE_PATH.read_text(encoding="utf-8")
    data = yaml.safe_load(raw)
    services = data["services"]
    volumes = data["volumes"]

    # 11. Exact notification stack service names (all 7 original + postgres-tls-init)
    assert set(services.keys()) == _EXPECTED_SERVICES

    # 8. Existing named volumes preserved + isolated TLS volume added
    for vol_name in (
        "nyay_notifications_pg_data",
        "nyay_notifications_pg_tls",
        "nyay_simulator_sqlite",
        "nyay_n8n_data",
    ):
        assert vol_name in volumes

    # 7. Startup dependency graph
    assert services["postgres"]["depends_on"]["postgres-tls-init"]["condition"] == "service_completed_successfully"
    assert services["db-init"]["depends_on"]["postgres"]["condition"] == "service_healthy"
    for app_svc in ("backend", "notification-dispatcher", "sla-monitor"):
        deps = services[app_svc]["depends_on"]
        assert deps["postgres"]["condition"] == "service_healthy"
        assert deps["db-init"]["condition"] == "service_completed_successfully"

    # n8n pinned image and encryption key preserved
    assert not services["n8n"]["image"].endswith(":latest")
    assert "N8N_ENCRYPTION_KEY" in services["n8n"]["environment"]
    assert "nyay_n8n_data:/home/node/.n8n" in services["n8n"]["volumes"]


def test_compose_fix01_no_shell_variable_interpolation_and_direct_psql_driver() -> None:
    raw = _COMPOSE_PATH.read_text(encoding="utf-8")
    data = yaml.safe_load(raw)
    db_init = data["services"]["db-init"]

    # 2 & 10. Direct psql entrypoint (no fragile sh loop or unescaped $POSTGRES_USER / $POSTGRES_DB / $f)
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

    # Explicit PG* environment variables with TLS required
    env = db_init["environment"]
    assert env["PGSSLMODE"] == "require"
    assert "PGUSER" in env and "PGDATABASE" in env and "PGPASSWORD" in env

    # 5. Read-only SQL mount
    assert db_init["volumes"] == ["./scripts/sql:/sql:ro"]


def test_compose_fix02_postgres_tls_and_no_global_tls_relaxation() -> None:
    data = yaml.safe_load(_COMPOSE_PATH.read_text(encoding="utf-8"))
    tls_init = data["services"]["postgres-tls-init"]
    pg = data["services"]["postgres"]

    # 3. Isolated certificate generation service
    assert tls_init["restart"] == "no"
    assert not tls_init["image"].endswith(":latest")
    assert "nyay_notifications_pg_tls:/certs" in tls_init["volumes"]
    tls_script = "\n".join(tls_init["entrypoint"])
    assert "DNS:postgres" in tls_script
    assert "chmod 600 /certs/server.key" in tls_script
    assert "chown 999:999" in tls_script
    assert "$" not in tls_script

    # PostgreSQL keeps official entrypoint, enables SSL, mounts certs read-only, loopback-only host port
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

    # TCP-only healthcheck avoids reporting readiness during temporary Unix-socket initdb startup
    hc_cmd = " ".join(pg["healthcheck"]["test"])
    assert "pg_isready" in hc_cmd
    assert "-h 127.0.0.1" in hc_cmd
    assert "-p 5432" in hc_cmd

    # App services explicitly request sslmode=require
    for app_svc in ("backend", "notification-dispatcher", "sla-monitor"):
        db_url = str(data["services"][app_svc]["environment"]["DATABASE_URL"])
        assert "sslmode=require" in db_url
        assert "sslmode=disable" not in db_url

    # 4. Backend normalize_database_url MUST preserve strict TLS on non-loopback hosts including 'postgres'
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

    # 9. No service mounts repository root or backend/.env or uses env_file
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

    # Verify get_settings() honors NYAY_IGNORE_ENV_FILE=true and ignores populated .env files
    fake_env = tmp_path / ".env"
    fake_env.write_text(
        "SUPABASE_URL=https://leaked-hosted.supabase.co\n"
        "SUPABASE_SECRET_KEY=sb_secret_should_never_load\n",
        encoding="utf-8",
    )
    # Settings default with fake_env loads it; get_settings() with NYAY_IGNORE_ENV_FILE=true ignores it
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

    # 6. Exact \ir execution order and every referenced file exists
    ir_targets = re.findall(r"^\\ir\s+(\S+)\s*$", sql, flags=re.MULTILINE)
    assert ir_targets == _EXPECTED_MIGRATION_ORDER
    for rel in ir_targets:
        resolved = (_INIT_PSQL_PATH.parent / rel).resolve()
        assert resolved.is_file(), f"Missing SQL include target: {resolved}"

    # 10. Fail-fast, session advisory lock, read-only validation, zero destructive DDL/DML
    assert r"\set ON_ERROR_STOP on" in sql
    assert "pg_advisory_lock(640064001)" in sql
    assert "pg_advisory_unlock(640064001)" in sql
    assert "BEGIN TRANSACTION READ ONLY;" in sql
    assert "nyay_grievance_test_v1" in sql
    assert "pg_stat_ssl" in sql

    # Must never drop, truncate, or delete existing data/tables
    upper_sql = sql.upper()
    for forbidden in ("DROP TABLE", "DROP SCHEMA", "TRUNCATE ", "DELETE FROM "):
        assert forbidden not in upper_sql

    # All 27 required tables validated
    for fqname in (
        "auth.users",
        "app.test_environment_marker",
        "app.talukas",
        "app.department_directory",
        "app.grievance_category_master",
        "app.mock_grievance_history",
        "app.profiles",
        "app.department_memberships",
        "app.grievance_history_embeddings",
        "app.grievances",
        "app.grievance_events",
        "app.grievance_assignments",
        "app.grievance_resolutions",
        "app.grievance_workflow_audit",
        "app.grievance_workflow_requests",
        "app.grievance_feedback",
        "app.grievance_reopenings",
        "app.grievance_feedback_requests",
        "app.checkpoint_migrations",
        "app.checkpoints",
        "app.checkpoint_blobs",
        "app.checkpoint_writes",
        "app.notification_outbox",
        "app.notification_deliveries",
        "app.notification_delivery_attempts",
        "app.notification_callback_receipts",
        "app.sla_alert_claims",
    ):
        assert f"'{fqname}'" in sql

    # Reference data counts 20 / 30 / 800 / 16 validated
    assert "dept_cnt <> 20 OR cat_cnt <> 30 OR hist_cnt <> 800 OR taluka_cnt <> 16" in sql


def test_compose_renders_cleanly_when_docker_cli_available() -> None:
    docker_bin = shutil.which("docker")
    if docker_bin is None:
        pytest.skip("docker CLI not available in PATH")

    env = dict(os.environ)
    env.update(
        {
            "N8N_EVENT_SECRET": "offline-test-event-secret-01",
            "N8N_CALLBACK_SECRET": "offline-test-callback-secret-02",
            "N8N_WEBHOOK_HEADER_VALUE": "offline-test-webhook-key-03",
            "N8N_ENCRYPTION_KEY": "offline-test-n8n-enc-key-04",
        }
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


def test_phase64_ci_workflow_contract() -> None:
    wf_raw = _WORKFLOW_PATH.read_text(encoding="utf-8")
    wf = yaml.safe_load(wf_raw)
    assert wf["name"] == "Phase 6.4 Local Compose Bootstrap & TLS Integration"
    assert wf["permissions"] == {"contents": "read"}
    assert "continue-on-error" not in wf_raw
    assert "verify_phase_6_4_compose_bootstrap" in wf_raw
    assert "secrets." not in wf_raw
