"""Isolated Docker Compose + PostgreSQL 17 TLS & Bootstrap Reliability Verifier (Phase 6.4).

Exercises TEST-01 through TEST-10 against a strictly allowlisted, per-run labeled
disposable Compose project with unique volumes, verified local Docker endpoint,
and non-conflicting loopback ports. Never uses hosted Supabase credentials and
never modifies developer volumes in `nyay-saathi-notifications-local` or any
pre-existing project.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
import textwrap
import time
import uuid

import httpx
from sqlalchemy import create_engine, text
import yaml

from backend.app.automation.events import signature
from backend.app.core.exceptions import InvalidDatabaseUrlError
from backend.app.database.connection import normalize_database_url
from backend.app.intelligence.prediction.deadline import Alert
from backend.tests.grievance_feedback_db_support import compute_canonical_rows_digest
from backend.tests.notification_db_support import collect_phase6_2_table_fingerprints
from scripts.ci.verify_phase_6_2_postgres import evaluate_notification_sql_file

_REPO_ROOT = Path(__file__).resolve().parents[2]
_COMPOSE_FILE = _REPO_ROOT / "docker-compose.notifications.yml"
_OWNERSHIP_OVERRIDE_FILE = _REPO_ROOT / "scripts" / "ci" / "docker-compose.notifications.ownership.yml"
_AUDIT_010_SQL = _REPO_ROOT / "scripts" / "sql" / "verification" / "phase_6_2_notifications.sql"

DISPOSABLE_PHASE_LABEL_KEY = "com.nyay-saathi.disposable.phase"
DISPOSABLE_PHASE_LABEL_VALUE = "6.4"
DISPOSABLE_RUN_LABEL_KEY = "com.nyay-saathi.disposable.run"
COMPOSE_PROJECT_LABEL_KEY = "com.docker.compose.project"

EXPECTED_DISPOSABLE_SERVICES = frozenset(
    {
        "postgres-tls-init",
        "postgres",
        "db-init",
        "backend",
        "notification-dispatcher",
        "sla-monitor",
        "notification-simulator",
        "n8n",
    }
)
EXPECTED_DISPOSABLE_VOLUME_KEYS = frozenset(
    {
        "nyay_notifications_pg_data",
        "nyay_notifications_pg_tls",
        "nyay_simulator_sqlite",
        "nyay_n8n_data",
    }
)

_CI_PROJECT_RE = re.compile(r"^nyay_ci_p64_[0-9]+_[0-9]+$")
_LOCAL_PROJECT_RE = re.compile(r"^nyay_local_p64_[0-9a-f]{12,32}$")
_RUN_TOKEN_RE = re.compile(r"^[0-9a-f]{32}$")
_LOCAL_UNIX_SOCKET_RE = re.compile(r"^unix:///[^\s?#]+$")
_LOCAL_WIN_NPIPE_RE = re.compile(
    r"^npipe:////\./pipe/(docker_engine|dockerDesktopLinuxEngine)$",
    re.IGNORECASE,
)

_RESERVED_PROJECT_NAMES = frozenset(
    {
        "nyay-saathi-notifications-local",
        "nyay-saathi",
        "nyay_saathi",
        "default",
    }
)
STRIPPED_DOCKER_OVERRIDE_ENVS = (
    "DOCKER_HOST",
    "DOCKER_CONTEXT",
    "DOCKER_TLS_VERIFY",
    "DOCKER_CERT_PATH",
    "DOCKER_CONFIG",
    "COMPOSE_PROJECT_NAME",
    "COMPOSE_FILE",
    "COMPOSE_PROFILES",
    "COMPOSE_ENV_FILES",
    "COMPOSE_PATH_SEPARATOR",
)
_ALL_TEST_KEYS = (
    "TEST-01_fresh_startup",
    "TEST-02_second_initialization",
    "TEST-03_populated_preservation",
    "TEST-04_postgres_restart",
    "TEST-05_compose_recreation",
    "TEST-06_tls_verification",
    "TEST-07_missing_marker_rejected",
    "TEST-08_incomplete_migration_rejected",
    "TEST-09_concurrent_initialization",
    "TEST-10_notification_regression",
)

EXTRA_FINGERPRINT_TABLES: dict[str, tuple[str, str]] = {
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

# ---------------------------------------------------------------------------
# Named, offline-compilable probe scripts executed inside isolated containers
# ---------------------------------------------------------------------------

BACKEND_TLS_PROBE_SCRIPT = textwrap.dedent(
    """
    import json
    from pathlib import Path
    from sqlalchemy import text
    from backend.app.core.config import get_settings
    from backend.app.database.connection import get_engine

    assert not Path("/workspace/backend/.env").exists(), "backend/.env must not exist in container"

    settings = get_settings()
    assert settings.supabase_url is None, "hosted SUPABASE_URL must remain unset"
    assert settings.supabase_secret_key is None, "hosted SUPABASE_SECRET_KEY must remain unset"

    engine = get_engine(settings)
    with engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT ssl, version, cipher "
                "FROM pg_catalog.pg_stat_ssl "
                "WHERE pid = pg_catalog.pg_backend_pid()"
            )
        ).one()

    print(
        json.dumps(
            {
                "ssl": bool(row[0]),
                "version": str(row[1]),
                "cipher": str(row[2]),
            }
        )
    )
    """
).strip()

DISPATCHER_READY_PROBE_SCRIPT = textwrap.dedent(
    """
    import httpx
    import sqlalchemy

    response = httpx.get("http://notification-simulator:8000/openapi.json", timeout=3.0)
    assert response.status_code in (200, 404), f"unexpected simulator status: {response.status_code}"
    """
).strip()

SLA_READY_PROBE_SCRIPT = textwrap.dedent(
    """
    import psycopg
    import sqlalchemy
    """
).strip()

SIMULATOR_MULTILINGUAL_PROBE_SCRIPT = textwrap.dedent(
    """
    import json
    import os
    import time
    import httpx
    from backend.app.automation.events import signature, verify

    event_secret = os.environ["N8N_EVENT_SECRET"]
    callback_secret = os.environ["N8N_CALLBACK_SECRET"]
    now_ts = int(time.time())

    # 1. Valid signed requests in Marathi, Hindi, and English
    for locale, suffix in (("mr", "mr1"), ("hi", "hi1"), ("en", "en1")):
        body = json.dumps(
            {
                "action_key": f"p64:sim:{suffix}",
                "alias": "citizen-demo",
                "channel": "email",
                "delivery_id": f"dlv-p64-sim-{suffix}",
                "event_id": f"evt-p64-sim-{suffix}",
                "locale": locale,
                "template": "grievance_registered",
                "trace_id": f"trc-sim-{suffix}",
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        sig = signature(body, now_ts, event_secret)
        resp = httpx.post(
            "http://notification-simulator:8000/internal/n8n/citizen",
            content=body,
            headers={
                "Content-Type": "application/json",
                "X-Event-Timestamp": str(now_ts),
                "X-Event-Signature": sig,
            },
            timeout=10.0,
        )
        assert resp.status_code == 200, f"simulator {locale} failed: {resp.status_code} {resp.text}"
        cb = resp.json()
        verify(cb["payload"].encode("utf-8"), int(cb["timestamp"]), cb["signature"], callback_secret, int(time.time()))
        parsed = json.loads(cb["payload"])
        assert parsed["status"] == "delivered"
        assert parsed["replay"] is False

    # 2. Duplicate delivery preserves idempotency (replay=True)
    dup_body = json.dumps(
        {
            "action_key": "p64:sim:mr1",
            "alias": "citizen-demo",
            "channel": "email",
            "delivery_id": "dlv-p64-sim-mr1",
            "event_id": "evt-p64-sim-mr1",
            "locale": "mr",
            "template": "grievance_registered",
            "trace_id": "trc-sim-mr1",
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    dup_sig = signature(dup_body, now_ts, event_secret)
    dup_resp = httpx.post(
        "http://notification-simulator:8000/internal/n8n/citizen",
        content=dup_body,
        headers={
            "Content-Type": "application/json",
            "X-Event-Timestamp": str(now_ts),
            "X-Event-Signature": dup_sig,
        },
        timeout=10.0,
    )
    assert dup_resp.status_code == 200, f"simulator replay failed: {dup_resp.status_code}"
    assert json.loads(dup_resp.json()["payload"])["replay"] is True

    # 3. Invalid signature rejected with HTTP 401
    bad_sig_resp = httpx.post(
        "http://notification-simulator:8000/internal/n8n/citizen",
        content=dup_body,
        headers={
            "Content-Type": "application/json",
            "X-Event-Timestamp": str(now_ts),
            "X-Event-Signature": "0" * 64,
        },
        timeout=10.0,
    )
    assert bad_sig_resp.status_code == 401, f"expected 401 on bad signature, got {bad_sig_resp.status_code}"

    # 4. Route/alias mismatch rejected with HTTP 422
    mismatch_resp = httpx.post(
        "http://notification-simulator:8000/internal/n8n/supervisor",
        content=dup_body,
        headers={
            "Content-Type": "application/json",
            "X-Event-Timestamp": str(now_ts),
            "X-Event-Signature": dup_sig,
        },
        timeout=10.0,
    )
    assert mismatch_resp.status_code == 422, f"expected 422 on alias mismatch, got {mismatch_resp.status_code}"

    print("SIMULATOR_MULTILINGUAL_OK")
    """
).strip()

SIMULATOR_INBOX_VERIFY_SCRIPT = textwrap.dedent(
    """
    import json
    import os
    import sqlite3
    from pathlib import Path

    tpl_dir = Path("/workspace/automation/n8n/templates")
    for fname in ("en.json", "hi.json", "mr.json"):
        assert (tpl_dir / fname).is_file(), f"missing template {fname}"

    db_path = Path(os.environ["N8N_SIMULATOR_DB"])
    assert db_path.is_file(), "simulator sqlite database missing"

    with sqlite3.connect(db_path) as conn:
        rows = dict(
            conn.execute(
                "SELECT delivery_id, message FROM mock_inbox WHERE delivery_id IN (?, ?, ?)",
                ("dlv-p64-sim-mr1", "dlv-p64-sim-hi1", "dlv-p64-sim-en1"),
            ).fetchall()
        )

    assert rows["dlv-p64-sim-mr1"] == json.loads((tpl_dir / "mr.json").read_text(encoding="utf-8"))["grievance_registered"]
    assert rows["dlv-p64-sim-hi1"] == json.loads((tpl_dir / "hi.json").read_text(encoding="utf-8"))["grievance_registered"]
    assert rows["dlv-p64-sim-en1"] == json.loads((tpl_dir / "en.json").read_text(encoding="utf-8"))["grievance_registered"]
    print("SIMULATOR_INBOX_VERIFIED")
    """
).strip()

ALL_EMBEDDED_PYTHON_PROBES: dict[str, str] = {
    "BACKEND_TLS_PROBE_SCRIPT": BACKEND_TLS_PROBE_SCRIPT,
    "DISPATCHER_READY_PROBE_SCRIPT": DISPATCHER_READY_PROBE_SCRIPT,
    "SLA_READY_PROBE_SCRIPT": SLA_READY_PROBE_SCRIPT,
    "SIMULATOR_MULTILINGUAL_PROBE_SCRIPT": SIMULATOR_MULTILINGUAL_PROBE_SCRIPT,
    "SIMULATOR_INBOX_VERIFY_SCRIPT": SIMULATOR_INBOX_VERIFY_SCRIPT,
}

PRESERVATION_GRIEVANCE_EVENT_INSERT_SQL = (
    "INSERT INTO app.grievance_events ("
    "id, grievance_id, event_type, previous_status, new_status, "
    "actor_type, actor_user_id, occurred_at, event_sequence, citizen_visible, metadata"
    ") VALUES ("
    ":eid, :gid, 'SUBMITTED', NULL, 'SUBMITTED', "
    "'CITIZEN', :cid, :now, 1, true, '{}'::jsonb)"
)


class UnsafeComposeIsolationError(RuntimeError):
    """Raised whenever a Compose project, endpoint, or resource fails strict ownership checks."""


@dataclass(frozen=True, slots=True)
class VerifiedDisposableResources:
    """Explicit identities of live Docker resources positively verified for one disposable run."""

    project: str
    run_token: str
    container_ids: tuple[str, ...]
    volume_names: tuple[str, ...]
    network_ids: tuple[str, ...]

    @property
    def is_empty(self) -> bool:
        return not (self.container_ids or self.volume_names or self.network_ids)


def generate_local_disposable_project() -> str:
    """Generate a fresh, allowlisted disposable local Phase 6.4 project identifier."""
    return f"nyay_local_p64_{secrets.token_hex(8)}"


def generate_run_token() -> str:
    """Generate a correlation-only 32-hex-char per-run ownership identifier."""
    return secrets.token_hex(16)


def validate_run_token(run_token: str) -> str:
    """Validate the per-run ownership marker format (correlation-only 32 lowercase hex chars)."""
    if not isinstance(run_token, str) or not _RUN_TOKEN_RE.fullmatch(run_token):
        raise UnsafeComposeIsolationError(
            "Per-run ownership identifier must be a 32-character lowercase hexadecimal correlation token."
        )
    return run_token


def sanitize_diagnostic(text_value: str, *, secrets_to_redact: tuple[str, ...] = ()) -> str:
    """Redact potential credentials, passwords, URLs with userinfo, and secrets."""
    cleaned = text_value
    for secret in secrets_to_redact:
        if secret:
            cleaned = cleaned.replace(secret, "<redacted>")
    cleaned = re.sub(r"://[^/\s@]+@", "://<redacted>@", cleaned)
    cleaned = re.sub(r"(?i)(password|secret|token|key)\s*=\s*\S+", r"\1=<redacted>", cleaned)
    return cleaned[-1500:]


def validate_local_docker_endpoint(endpoint: str) -> str:
    """Allow ONLY verified local Unix sockets or approved Windows Docker Desktop named pipes."""
    if not isinstance(endpoint, str):
        raise UnsafeComposeIsolationError("Docker endpoint must be a string.")
    cleaned = endpoint.strip()
    if not cleaned or ".." in cleaned or any(ch.isspace() for ch in cleaned):
        raise UnsafeComposeIsolationError("Refusing invalid or empty Docker daemon endpoint.")
    if _LOCAL_UNIX_SOCKET_RE.fullmatch(cleaned) or _LOCAL_WIN_NPIPE_RE.fullmatch(cleaned):
        return cleaned
    raise UnsafeComposeIsolationError(
        "Refusing non-local or unapproved Docker daemon endpoint (remote TCP/SSH targets prohibited)."
    )


def build_isolated_subprocess_env(
    base_env: dict[str, str],
    overrides: dict[str, str],
    *,
    pinned_docker_host: str | None = None,
) -> dict[str, str]:
    """Return a clean subprocess environment stripped of Docker/Compose redirect variables."""
    env = dict(base_env)
    for var in STRIPPED_DOCKER_OVERRIDE_ENVS:
        env.pop(var, None)
    env.update(overrides)
    if pinned_docker_host is not None:
        env["DOCKER_HOST"] = validate_local_docker_endpoint(pinned_docker_host)
    return env


def resolve_and_pin_local_docker_endpoint(base_env: dict[str, str]) -> str:
    """Inspect the active local Docker CLI context without mutating global config and validate it."""
    # Use a stripped environment so inherited DOCKER_HOST/DOCKER_CONTEXT cannot redirect inspection.
    probe_env = build_isolated_subprocess_env(base_env, {})
    proc = subprocess.run(
        ["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"],
        cwd=str(_REPO_ROOT),
        env=probe_env,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    if proc.returncode != 0:
        raise UnsafeComposeIsolationError(
            "Unable to verify active local Docker daemon context endpoint: "
            f"{sanitize_diagnostic(proc.stderr or proc.stdout)}"
        )
    lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    if len(lines) != 1:
        raise UnsafeComposeIsolationError("Unexpected output while inspecting active Docker context endpoint.")
    return validate_local_docker_endpoint(lines[0])


def validate_disposable_compose_project(
    project: str,
    *,
    env: dict[str, str] | None = None,
) -> str:
    """Strictly allowlist disposable Phase 6.4 Compose project identities and local opt-in."""
    check_env = os.environ if env is None else env
    if not isinstance(project, str) or not project or project != project.strip():
        raise UnsafeComposeIsolationError("Compose project name must be a non-empty trimmed string.")
    if project.lower() in _RESERVED_PROJECT_NAMES:
        raise UnsafeComposeIsolationError("Refusing reserved developer Compose project name.")
    if any(ch in project for ch in ("/", "\\", "..", " ", "\t", "\n", "\r")):
        raise UnsafeComposeIsolationError("Refusing unsafe characters in Compose project name.")

    in_github_actions = (
        check_env.get("GITHUB_ACTIONS", "").strip().lower() == "true"
        and bool(check_env.get("GITHUB_RUN_ID", "").strip())
    )
    if in_github_actions:
        if not _CI_PROJECT_RE.fullmatch(project):
            raise UnsafeComposeIsolationError(
                "In GitHub Actions, project must match nyay_ci_p64_<run_id>_<run_attempt>."
            )
        expected_run_id = check_env.get("GITHUB_RUN_ID", "").strip()
        expected_attempt = check_env.get("GITHUB_RUN_ATTEMPT", "1").strip() or "1"
        expected_name = f"nyay_ci_p64_{expected_run_id}_{expected_attempt}"
        if project != expected_name:
            raise UnsafeComposeIsolationError(
                "GitHub Actions Compose project must match the current workflow run identity."
            )
        return project

    if not _LOCAL_PROJECT_RE.fullmatch(project):
        raise UnsafeComposeIsolationError(
            "Local disposable project must match nyay_local_p64_<12..32 lowercase hex chars>."
        )
    if check_env.get("NYAY_ALLOW_LOCAL_DESTRUCTIVE_COMPOSE_TEST", "").strip().lower() != "true":
        raise UnsafeComposeIsolationError(
            "Set NYAY_ALLOW_LOCAL_DESTRUCTIVE_COMPOSE_TEST=true to run isolated disposable Compose tests locally."
        )
    return project


def _expected_volume_names(project: str) -> frozenset[str]:
    return frozenset(f"{project}_{vol_key}" for vol_key in EXPECTED_DISPOSABLE_VOLUME_KEYS)


def _expected_network_name(project: str) -> str:
    return f"{project}_default"


def _assert_pinned_local_endpoint_in_env(env: dict[str, str]) -> str:
    pinned = env.get("DOCKER_HOST", "")
    if not pinned:
        raise UnsafeComposeIsolationError("DOCKER_HOST must be pinned to a validated local endpoint.")
    if env.get("DOCKER_CONTEXT"):
        raise UnsafeComposeIsolationError("DOCKER_CONTEXT must not be set alongside a pinned local endpoint.")
    return validate_local_docker_endpoint(pinned)


def _run_docker(
    env: dict[str, str],
    args: list[str],
    *,
    check: bool = True,
    timeout: int = 60,
    secrets_to_redact: tuple[str, ...] = (),
) -> subprocess.CompletedProcess[str]:
    _assert_pinned_local_endpoint_in_env(env)
    proc = subprocess.run(
        ["docker", *args],
        cwd=str(_REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if check and proc.returncode != 0:
        raise RuntimeError(
            f"Docker command failed ({' '.join(args[:4])}): rc={proc.returncode} "
            f"detail={sanitize_diagnostic(proc.stderr or proc.stdout, secrets_to_redact=secrets_to_redact)}"
        )
    return proc


def _run_compose(
    project: str,
    env: dict[str, str],
    args: list[str],
    *,
    env_file: Path | None = None,
    check: bool = True,
    timeout: int = 300,
    secrets_to_redact: tuple[str, ...] = (),
) -> subprocess.CompletedProcess[str]:
    validate_disposable_compose_project(project, env=env)
    _assert_pinned_local_endpoint_in_env(env)
    validate_run_token(env.get("NYAY_DISPOSABLE_RUN_ID", ""))
    cmd = [
        "docker",
        "compose",
        "-p",
        project,
        "-f",
        str(_COMPOSE_FILE),
        "-f",
        str(_OWNERSHIP_OVERRIDE_FILE),
    ]
    if env_file is not None:
        cmd.extend(["--env-file", str(env_file)])
    cmd.extend(args)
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
            f"Compose command failed ({' '.join(args[:3])}): rc={proc.returncode} "
            f"detail={sanitize_diagnostic(proc.stderr or proc.stdout, secrets_to_redact=secrets_to_redact)}"
        )
    return proc


def validate_rendered_disposable_compose_config(
    project: str,
    env: dict[str, str],
    *,
    run_token: str,
    env_file: Path | None = None,
    secrets_to_redact: tuple[str, ...] = (),
) -> dict[str, object]:
    """Render Compose config with ownership override and reject external/shared/unlabeled resources."""
    validate_disposable_compose_project(project, env=env)
    validate_run_token(run_token)
    proc = _run_compose(
        project,
        env,
        ["config"],
        env_file=env_file,
        check=True,
        timeout=60,
        secrets_to_redact=secrets_to_redact,
    )
    rendered = yaml.safe_load(proc.stdout)
    if not isinstance(rendered, dict):
        raise UnsafeComposeIsolationError("Rendered Compose configuration is invalid.")
    if rendered.get("name") != project:
        raise UnsafeComposeIsolationError(f"Rendered Compose project name mismatch: {rendered.get('name')!r}")

    services = rendered.get("services") or {}
    if set(services.keys()) != EXPECTED_DISPOSABLE_SERVICES:
        raise UnsafeComposeIsolationError("Rendered Compose services do not match approved disposable set.")
    for svc_name, svc_cfg in services.items():
        labels = (svc_cfg or {}).get("labels") or {}
        if (
            labels.get(DISPOSABLE_PHASE_LABEL_KEY) != DISPOSABLE_PHASE_LABEL_VALUE
            or labels.get(DISPOSABLE_RUN_LABEL_KEY) != run_token
        ):
            raise UnsafeComposeIsolationError(f"Service {svc_name!r} missing required per-run ownership labels.")

    volumes = rendered.get("volumes") or {}
    if set(volumes.keys()) != EXPECTED_DISPOSABLE_VOLUME_KEYS:
        raise UnsafeComposeIsolationError("Rendered Compose volumes do not match approved disposable set.")
    expected_vols = _expected_volume_names(project)
    for vol_key, vol_cfg in volumes.items():
        cfg = vol_cfg or {}
        if cfg.get("external"):
            raise UnsafeComposeIsolationError(f"Refusing external or shared volume {vol_key!r}.")
        if cfg.get("name") not in expected_vols:
            raise UnsafeComposeIsolationError(f"Unexpected rendered volume name for {vol_key!r}: {cfg.get('name')!r}")
        labels = cfg.get("labels") or {}
        if (
            labels.get(DISPOSABLE_PHASE_LABEL_KEY) != DISPOSABLE_PHASE_LABEL_VALUE
            or labels.get(DISPOSABLE_RUN_LABEL_KEY) != run_token
        ):
            raise UnsafeComposeIsolationError(f"Volume {vol_key!r} missing required per-run ownership labels.")

    networks = rendered.get("networks") or {}
    if "default" not in networks:
        raise UnsafeComposeIsolationError("Rendered Compose configuration missing default network.")
    net_cfg = networks["default"] or {}
    if net_cfg.get("external"):
        raise UnsafeComposeIsolationError("Refusing external or shared Compose network.")
    if net_cfg.get("name") != _expected_network_name(project):
        raise UnsafeComposeIsolationError(f"Unexpected rendered network name: {net_cfg.get('name')!r}")
    net_labels = net_cfg.get("labels") or {}
    if (
        net_labels.get(DISPOSABLE_PHASE_LABEL_KEY) != DISPOSABLE_PHASE_LABEL_VALUE
        or net_labels.get(DISPOSABLE_RUN_LABEL_KEY) != run_token
    ):
        raise UnsafeComposeIsolationError("Compose default network missing required per-run ownership labels.")
    return rendered


def _discover_candidate_resources(project: str, env: dict[str, str]) -> tuple[list[str], list[str], list[str]]:
    """Discover containers, volumes, and networks matching EITHER project labels OR expected names."""
    label_filter = f"label={COMPOSE_PROJECT_LABEL_KEY}={project}"
    expected_vols = _expected_volume_names(project)
    expected_net = _expected_network_name(project)
    prefix_dash = f"{project}-"
    prefix_under = f"{project}_"

    # Containers by label AND by name prefix (catches unlabeled pre-existing containers)
    c_labeled = _run_docker(env, ["ps", "-a", "--no-trunc", "--filter", label_filter, "--format", "{{.ID}}"]).stdout
    c_all = _run_docker(env, ["ps", "-a", "--no-trunc", "--format", "{{.ID}}\t{{.Names}}"]).stdout
    container_ids: set[str] = {line.strip() for line in c_labeled.splitlines() if line.strip()}
    for line in c_all.splitlines():
        if "\t" not in line:
            continue
        cid, cname = line.split("\t", 1)
        clean_name = cname.strip().lstrip("/")
        if clean_name.startswith(prefix_dash) or clean_name.startswith(prefix_under):
            if cid.strip():
                container_ids.add(cid.strip())

    # Volumes by label AND by exact/prefix name (catches unlabeled pre-existing volumes)
    v_labeled = _run_docker(env, ["volume", "ls", "--filter", label_filter, "--format", "{{.Name}}"]).stdout
    v_all = _run_docker(env, ["volume", "ls", "--format", "{{.Name}}"]).stdout
    volume_names: set[str] = {line.strip() for line in v_labeled.splitlines() if line.strip()}
    for line in v_all.splitlines():
        vname = line.strip()
        if vname in expected_vols or vname.startswith(prefix_under):
            volume_names.add(vname)

    # Networks by label AND by exact/prefix name (catches unlabeled pre-existing networks)
    n_labeled = _run_docker(env, ["network", "ls", "--no-trunc", "--filter", label_filter, "--format", "{{.ID}}"]).stdout
    n_all = _run_docker(env, ["network", "ls", "--no-trunc", "--format", "{{.ID}}\t{{.Name}}"]).stdout
    network_ids: set[str] = {line.strip() for line in n_labeled.splitlines() if line.strip()}
    for line in n_all.splitlines():
        if "\t" not in line:
            continue
        nid, nname = line.split("\t", 1)
        clean_net = nname.strip()
        if clean_net == expected_net or clean_net.startswith(prefix_under):
            if nid.strip():
                network_ids.add(nid.strip())

    return sorted(container_ids), sorted(volume_names), sorted(network_ids)


def verify_no_preexisting_project_resources(project: str, env: dict[str, str]) -> None:
    """Refuse startup if ANY container, volume, or network (labeled OR unlabeled) already exists."""
    validate_disposable_compose_project(project, env=env)
    containers, volumes, networks = _discover_candidate_resources(project, env)
    if containers or volumes or networks:
        raise UnsafeComposeIsolationError(
            f"Refusing to start or overwrite pre-existing Docker resources for project {project!r} "
            f"(containers={len(containers)}, volumes={len(volumes)}, networks={len(networks)})."
        )


def _assert_exact_ownership_labels(
    kind: str,
    ident: str,
    labels: dict[str, object],
    *,
    project: str,
    run_token: str,
) -> None:
    if labels.get(COMPOSE_PROJECT_LABEL_KEY) != project:
        raise UnsafeComposeIsolationError(
            f"Refusing cleanup: {kind} {ident!r} has mismatched Compose project label."
        )
    if labels.get(DISPOSABLE_PHASE_LABEL_KEY) != DISPOSABLE_PHASE_LABEL_VALUE:
        raise UnsafeComposeIsolationError(
            f"Refusing cleanup: {kind} {ident!r} missing required disposable phase label."
        )
    if labels.get(DISPOSABLE_RUN_LABEL_KEY) != run_token:
        raise UnsafeComposeIsolationError(
            f"Refusing cleanup: {kind} {ident!r} has missing or mismatched per-run ownership label."
        )


def inspect_and_verify_disposable_resources(
    project: str,
    env: dict[str, str],
    *,
    run_token: str,
) -> VerifiedDisposableResources:
    """Positively verify exact per-run ownership of EVERY container, volume, and network before deletion."""
    validate_disposable_compose_project(project, env=env)
    validate_run_token(run_token)
    _assert_pinned_local_endpoint_in_env(env)

    candidate_containers, candidate_volumes, candidate_networks = _discover_candidate_resources(project, env)
    if not (candidate_containers or candidate_volumes or candidate_networks):
        return VerifiedDisposableResources(
            project=project,
            run_token=run_token,
            container_ids=(),
            volume_names=(),
            network_ids=(),
        )

    expected_vols = _expected_volume_names(project)
    expected_net = _expected_network_name(project)
    prefix_dash = f"{project}-"
    prefix_under = f"{project}_"

    # 1. Inspect & verify every candidate volume
    verified_volumes: list[str] = []
    if candidate_volumes:
        vol_raw = _run_docker(env, ["volume", "inspect", *candidate_volumes]).stdout
        vol_objs = json.loads(vol_raw)
        if not isinstance(vol_objs, list) or len(vol_objs) != len(candidate_volumes):
            raise UnsafeComposeIsolationError("Docker volume inspection count mismatch; refusing cleanup.")
        for vol in vol_objs:
            vname = str(vol.get("Name", ""))
            if vname not in expected_vols:
                raise UnsafeComposeIsolationError(
                    f"Refusing cleanup: unexpected or external volume name {vname!r}."
                )
            labels = vol.get("Labels") or {}
            if not isinstance(labels, dict):
                raise UnsafeComposeIsolationError(f"Refusing cleanup: volume {vname!r} has invalid labels.")
            _assert_exact_ownership_labels("volume", vname, labels, project=project, run_token=run_token)
            verified_volumes.append(vname)
    verified_vol_set = set(verified_volumes)

    # 2. Inspect & verify every candidate container (and reject external/foreign volume mounts)
    verified_containers: list[str] = []
    if candidate_containers:
        c_raw = _run_docker(env, ["container", "inspect", *candidate_containers]).stdout
        c_objs = json.loads(c_raw)
        if not isinstance(c_objs, list) or len(c_objs) != len(candidate_containers):
            raise UnsafeComposeIsolationError("Docker container inspection count mismatch; refusing cleanup.")
        for cobj in c_objs:
            cid = str(cobj.get("Id", ""))
            cname = str(cobj.get("Name", "")).lstrip("/")
            if not (cname.startswith(prefix_dash) or cname.startswith(prefix_under)):
                raise UnsafeComposeIsolationError(
                    f"Refusing cleanup: container {cname!r} does not match project prefix."
                )
            labels = ((cobj.get("Config") or {}).get("Labels")) or {}
            if not isinstance(labels, dict):
                raise UnsafeComposeIsolationError(f"Refusing cleanup: container {cname!r} has invalid labels.")
            _assert_exact_ownership_labels("container", cname, labels, project=project, run_token=run_token)
            for mount in cobj.get("Mounts") or []:
                if str(mount.get("Type", "")).lower() == "volume":
                    mname = str(mount.get("Name", ""))
                    if mname not in verified_vol_set:
                        raise UnsafeComposeIsolationError(
                            f"Refusing cleanup: container {cname!r} references unverified or external volume {mname!r}."
                        )
            verified_containers.append(cid)
    verified_container_set = set(verified_containers)

    # 3. Ensure NO unrelated container uses any verified disposable volume
    for vname in verified_volumes:
        users_raw = _run_docker(
            env,
            ["ps", "-a", "--no-trunc", "--filter", f"volume={vname}", "--format", "{{.ID}}"],
        ).stdout
        for user_cid in (u.strip() for u in users_raw.splitlines() if u.strip()):
            if user_cid not in verified_container_set:
                raise UnsafeComposeIsolationError(
                    f"Refusing cleanup: volume {vname!r} is referenced by an unrelated container."
                )

    # 4. Inspect & verify every candidate network (and reject unrelated attached containers)
    verified_networks: list[str] = []
    if candidate_networks:
        n_raw = _run_docker(env, ["network", "inspect", *candidate_networks]).stdout
        n_objs = json.loads(n_raw)
        if not isinstance(n_objs, list) or len(n_objs) != len(candidate_networks):
            raise UnsafeComposeIsolationError("Docker network inspection count mismatch; refusing cleanup.")
        for nobj in n_objs:
            nid = str(nobj.get("Id", ""))
            nname = str(nobj.get("Name", ""))
            if nname != expected_net:
                raise UnsafeComposeIsolationError(f"Refusing cleanup: unexpected network {nname!r}.")
            labels = nobj.get("Labels") or {}
            if not isinstance(labels, dict):
                raise UnsafeComposeIsolationError(f"Refusing cleanup: network {nname!r} has invalid labels.")
            _assert_exact_ownership_labels("network", nname, labels, project=project, run_token=run_token)
            attached = nobj.get("Containers") or {}
            if isinstance(attached, dict):
                for attached_cid in attached.keys():
                    if str(attached_cid) not in verified_container_set:
                        raise UnsafeComposeIsolationError(
                            f"Refusing cleanup: network {nname!r} has an unrelated attached container."
                        )
            verified_networks.append(nid)

    return VerifiedDisposableResources(
        project=project,
        run_token=run_token,
        container_ids=tuple(verified_containers),
        volume_names=tuple(verified_volumes),
        network_ids=tuple(verified_networks),
    )


def verify_ownership_metadata_file(
    ownership_file: Path,
    *,
    expected_project: str,
    env: dict[str, str],
) -> str:
    """Validate ownership metadata file against current project/CI execution identity and return run_token."""
    if not ownership_file.is_file():
        raise UnsafeComposeIsolationError("Ownership metadata file is missing.")
    try:
        meta = json.loads(ownership_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise UnsafeComposeIsolationError(f"Invalid ownership metadata file: {type(exc).__name__}") from None
    if not isinstance(meta, dict):
        raise UnsafeComposeIsolationError("Ownership metadata file must contain a JSON object.")
    if meta.get("project") != expected_project:
        raise UnsafeComposeIsolationError("Ownership metadata project does not match expected project.")
    if meta.get("phase") != DISPOSABLE_PHASE_LABEL_VALUE:
        raise UnsafeComposeIsolationError("Ownership metadata phase mismatch.")
    run_token = validate_run_token(str(meta.get("run_token", "")))

    if env.get("GITHUB_ACTIONS", "").strip().lower() == "true":
        expected_run_id = env.get("GITHUB_RUN_ID", "").strip()
        expected_attempt = env.get("GITHUB_RUN_ATTEMPT", "1").strip() or "1"
        if meta.get("github_run_id") != expected_run_id or meta.get("github_run_attempt") != expected_attempt:
            raise UnsafeComposeIsolationError("Ownership metadata does not match current GitHub Actions run identity.")
    return run_token


def safe_destructive_compose_cleanup(
    project: str,
    env: dict[str, str],
    *,
    run_token: str,
    ownership_file: Path | None = None,
    secrets_to_redact: tuple[str, ...] = (),
) -> VerifiedDisposableResources:
    """Positively verify per-run ownership of every resource, then remove ONLY verified identities."""
    validate_disposable_compose_project(project, env=env)
    validated_token = validate_run_token(run_token)
    if ownership_file is not None:
        file_token = verify_ownership_metadata_file(ownership_file, expected_project=project, env=env)
        if file_token != validated_token:
            raise UnsafeComposeIsolationError("Ownership file run token does not match requested cleanup token.")

    verified = inspect_and_verify_disposable_resources(project, env, run_token=validated_token)
    if verified.is_empty:
        return verified

    # Explicitly delete ONLY verified resource identities (no broad --remove-orphans)
    if verified.container_ids:
        _run_docker(
            env,
            ["rm", "-f", *verified.container_ids],
            check=True,
            timeout=120,
            secrets_to_redact=secrets_to_redact,
        )
    if verified.volume_names:
        _run_docker(
            env,
            ["volume", "rm", *verified.volume_names],
            check=True,
            timeout=120,
            secrets_to_redact=secrets_to_redact,
        )
    if verified.network_ids:
        _run_docker(
            env,
            ["network", "rm", *verified.network_ids],
            check=True,
            timeout=120,
            secrets_to_redact=secrets_to_redact,
        )

    # Confirm zero resources belonging to this run remain
    remaining = inspect_and_verify_disposable_resources(project, env, run_token=validated_token)
    if not remaining.is_empty:
        raise RuntimeError(
            "Disposable resources remained after verified cleanup "
            f"(containers={len(remaining.container_ids)}, volumes={len(remaining.volume_names)}, "
            f"networks={len(remaining.network_ids)})."
        )
    return verified


def run_ci_fallback_cleanup(
    *,
    project: str,
    ownership_file: Path,
    base_env: dict[str, str] | None = None,
) -> str:
    """Hardened fallback cleanup entrypoint used by GitHub Actions `if: always()` step."""
    raw_env = dict(os.environ) if base_env is None else dict(base_env)
    validate_disposable_compose_project(project, env=raw_env)
    if not ownership_file.is_file():
        return "SKIPPED_NO_OWNERSHIP_FILE"
    run_token = verify_ownership_metadata_file(ownership_file, expected_project=project, env=raw_env)
    pinned_host = resolve_and_pin_local_docker_endpoint(raw_env)
    isolated_env = build_isolated_subprocess_env(
        raw_env,
        {"NYAY_DISPOSABLE_RUN_ID": run_token},
        pinned_docker_host=pinned_host,
    )
    removed = safe_destructive_compose_cleanup(
        project,
        isolated_env,
        run_token=run_token,
        ownership_file=ownership_file,
    )
    return "NO_REMAINING_RESOURCES" if removed.is_empty else "CLEANED_VERIFIED_RESOURCES"


def _wait_postgres_healthy(
    project: str,
    env: dict[str, str],
    *,
    env_file: Path | None = None,
    timeout: int = 90,
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        proc = _run_compose(
            project,
            env,
            ["ps", "--format", "json", "postgres"],
            env_file=env_file,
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
    python_script: str,
    *,
    env_file: Path | None = None,
    timeout: int = 180,
    secrets_to_redact: tuple[str, ...] = (),
) -> None:
    deadline = time.monotonic() + timeout
    last_err = ""
    while time.monotonic() < deadline:
        proc = _run_compose(
            project,
            env,
            ["exec", "-T", service, "python", "-c", python_script],
            env_file=env_file,
            check=False,
            timeout=20,
            secrets_to_redact=secrets_to_redact,
        )
        if proc.returncode == 0:
            return
        last_err = sanitize_diagnostic(proc.stderr or proc.stdout, secrets_to_redact=secrets_to_redact)[-200:]
        time.sleep(3)
    raise RuntimeError(f"Timed out waiting for service {service} readiness: {last_err}")


def capture_full_fingerprints_from_connection(conn) -> dict[str, object]:
    """Capture deterministic counts and SHA-256 digests across Phase 6.2 + reference/history tables."""
    counts, digests = collect_phase6_2_table_fingerprints(conn, include_notifications=True)
    for name, (query, cols) in EXTRA_FINGERPRINT_TABLES.items():
        column_names = [column.strip() for column in cols.split(",")]
        rows = conn.execute(text(query)).all()
        count, digest = compute_canonical_rows_digest(name, column_names, rows)
        counts[name] = count
        digests[name] = digest
    return {"counts": counts, "digests": digests}


def _capture_full_fingerprints(db_url: str) -> dict[str, object]:
    engine = create_engine(normalize_database_url(db_url), pool_pre_ping=True)
    try:
        with engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            fp = capture_full_fingerprints_from_connection(conn)
            conn.rollback()
        return fp
    finally:
        engine.dispose()


def _seed_controlled_preservation_fixtures(db_url: str) -> dict[str, str]:
    """Insert migration-compliant synthetic fixtures using PostgreSQL-sourced timestamps."""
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
            db_now: datetime = conn.execute(text("SELECT pg_catalog.now()")).scalar_one()
            due_at = db_now + timedelta(days=5)

            conn.execute(
                text(
                    "INSERT INTO auth.users (id, email, raw_user_meta_data, created_at) "
                    "VALUES (:cid, 'p64-citizen@example.invalid', '{}'::jsonb, :now), "
                    "       (:oid, 'p64-officer@example.invalid', '{}'::jsonb, :now)"
                ),
                {"cid": citizen_id, "oid": officer_id, "now": db_now},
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
                    "INSERT INTO app.department_memberships ("
                    "id, user_id, department_id, department_role, is_active, created_at, updated_at"
                    ") VALUES (:mid, :oid, 'D001', 'OFFICER', true, :now, :now)"
                ),
                {"mid": membership_id, "oid": officer_id, "now": db_now},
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
                    "due": due_at,
                    "now": db_now,
                },
            )
            conn.execute(
                text(PRESERVATION_GRIEVANCE_EVENT_INSERT_SQL),
                {"eid": event_row_id, "gid": grievance_id, "cid": citizen_id, "now": db_now},
            )
            conn.execute(
                text(
                    "INSERT INTO app.notification_outbox ("
                    "id, event_id, action_key, grievance_id, source_event_id, event_type, "
                    "recipient_alias, preferred_language, template, trace_id, is_sensitive_masked, "
                    "created_at, updated_at"
                    ") VALUES ("
                    ":oid, :evid, :ak, :gid, :seid, 'GRIEVANCE_REGISTERED', "
                    "'citizen-demo', 'mr', 'grievance_registered', 'trc-p64-pres-001', false, "
                    ":now, :now)"
                ),
                {
                    "oid": outbox_id,
                    "evid": event_id,
                    "ak": action_key,
                    "gid": grievance_id,
                    "seid": event_row_id,
                    "now": db_now,
                },
            )
            conn.execute(
                text(
                    "INSERT INTO app.notification_deliveries ("
                    "id, delivery_id, outbox_id, channel, canonical_payload, payload_hash, "
                    "status, attempt_count, max_attempts, last_attempt_at, delivered_at, "
                    "created_at, updated_at"
                    ") VALUES ("
                    ":pk, :did, :oid, 'email', :payload, :phash, 'DELIVERED', 1, 5, :now, :now, :now, :now)"
                ),
                {
                    "pk": delivery_id_pk,
                    "did": delivery_id,
                    "oid": outbox_id,
                    "payload": canonical_payload,
                    "phash": payload_hash,
                    "now": db_now,
                },
            )
            conn.execute(
                text(
                    "INSERT INTO app.notification_delivery_attempts ("
                    "id, delivery_id, attempt_number, started_at, completed_at, result_status, "
                    "http_status, callback_received_at, created_at"
                    ") VALUES (:aid, :did, 1, :now, :now, 'DELIVERED', 200, :now, :now)"
                ),
                {"aid": uuid.uuid4(), "did": delivery_id, "now": db_now},
            )
            conn.execute(
                text(
                    "INSERT INTO app.notification_callback_receipts ("
                    "id, delivery_id, receipt_fingerprint, reported_status, callback_timestamp, "
                    "replay_flag, processing_outcome, received_at"
                    ") VALUES (:rid, :did, :fp, 'delivered', :ts, false, 'APPLIED', :now)"
                ),
                {
                    "rid": uuid.uuid4(),
                    "did": delivery_id,
                    "fp": receipt_fp,
                    "ts": int(db_now.timestamp()),
                    "now": db_now,
                },
            )
            conn.execute(
                text(
                    "INSERT INTO app.sla_alert_claims ("
                    "id, grievance_id, deadline_at, threshold, outbox_id, claimed_at"
                    ") VALUES (:cid, :gid, :due, :threshold, :oid, :now)"
                ),
                {
                    "cid": uuid.uuid4(),
                    "gid": grievance_id,
                    "due": due_at,
                    "threshold": Alert.WARNING.value,
                    "oid": outbox_id,
                    "now": db_now,
                },
            )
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
    env_file: Path | None = None,
    check: bool = False,
    secrets_to_redact: tuple[str, ...] = (),
) -> subprocess.CompletedProcess[str]:
    return _run_compose(
        project,
        env,
        ["run", "--rm", "-e", f"PGDATABASE={target_db}", "db-init"],
        env_file=env_file,
        check=check,
        timeout=180,
        secrets_to_redact=secrets_to_redact,
    )


def run_suite(
    *,
    project: str,
    pg_port: int,
    backend_port: int,
    n8n_port: int,
    output_path: Path | None,
    ownership_file: Path | None = None,
) -> dict[str, object]:
    pg_user = "nyay_grievance_test"
    pg_db = "nyay_grievance_test"
    pg_pass = "nyay_ci_p64_disposable_pass"
    event_secret = "ci-p64-disposable-event-secret-01"
    callback_secret = "ci-p64-disposable-callback-secret-02"
    webhook_key = "ci-p64-disposable-webhook-key-03"
    n8n_enc_key = "ci-p64-disposable-n8n-enc-key-04"
    secrets_tuple = (pg_pass, event_secret, callback_secret, webhook_key, n8n_enc_key)

    base_env = dict(os.environ)
    validate_disposable_compose_project(project, env=base_env)
    pinned_docker_host = resolve_and_pin_local_docker_endpoint(base_env)
    run_token = generate_run_token()

    env = build_isolated_subprocess_env(
        base_env,
        {
            "NYAY_DISPOSABLE_RUN_ID": run_token,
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
        },
        pinned_docker_host=pinned_docker_host,
    )

    # Empty temp env-file blocks automatic Compose loading of any stray root .env file
    with tempfile.TemporaryDirectory(prefix="nyay-p64-env-") as temp_dir:
        empty_env_file = Path(temp_dir) / "empty.env"
        empty_env_file.write_text("", encoding="utf-8")

        # Validate rendered Compose config (reject external/shared/unlabeled resources) & zero pre-existing collisions
        validate_rendered_disposable_compose_config(
            project,
            env,
            run_token=run_token,
            env_file=empty_env_file,
            secrets_to_redact=secrets_tuple,
        )
        verify_no_preexisting_project_resources(project, env)

        host_db_url = f"postgresql+psycopg://{pg_user}:{pg_pass}@127.0.0.1:{pg_port}/{pg_db}?sslmode=require"
        report: dict[str, object] = {
            "project": project,
            "run_token": run_token,
            "generated_at": datetime.now(UTC).isoformat(),
            "overall": "FAIL",
            "tests": {k: "NOT RUN" for k in _ALL_TEST_KEYS},
            "ownership_verified": False,
            "cleanup_verified": False,
            "failure": None,
            "cleanup_error": None,
        }
        tests: dict[str, str] = report["tests"]  # type: ignore[assignment]
        preservation_artifact: dict[str, object] = {"project": project, "comparisons": {}}
        tls_artifact: dict[str, object] = {"project": project}

        def _run_stage(stage_key: str, fn: Callable[[], None]) -> None:
            try:
                fn()
                tests[stage_key] = "PASS"
            except BaseException as exc:
                tests[stage_key] = "FAIL"
                report["failure"] = {
                    "stage": stage_key,
                    "error_type": type(exc).__name__,
                    "detail": sanitize_diagnostic(str(exc), secrets_to_redact=secrets_tuple),
                }
                raise

        primary_exc: BaseException | None = None
        fp_before: dict[str, object] = {}

        if ownership_file is not None:
            ownership_file.parent.mkdir(parents=True, exist_ok=True)
            ownership_payload: dict[str, str] = {
                "project": project,
                "phase": DISPOSABLE_PHASE_LABEL_VALUE,
                "run_token": run_token,
            }
            if base_env.get("GITHUB_ACTIONS", "").strip().lower() == "true":
                ownership_payload["github_run_id"] = base_env.get("GITHUB_RUN_ID", "").strip()
                ownership_payload["github_run_attempt"] = base_env.get("GITHUB_RUN_ATTEMPT", "1").strip() or "1"
            ownership_file.write_text(json.dumps(ownership_payload, indent=2, sort_keys=True), encoding="utf-8")

        try:
            # TEST-01: Fresh startup (TLS init + postgres + db-init) + live ownership label audit
            def _test_01() -> None:
                _run_compose(
                    project,
                    env,
                    ["build", "backend"],
                    env_file=empty_env_file,
                    secrets_to_redact=secrets_tuple,
                )
                _run_compose(
                    project,
                    env,
                    ["up", "-d", "postgres"],
                    env_file=empty_env_file,
                    secrets_to_redact=secrets_tuple,
                )
                _wait_postgres_healthy(project, env, env_file=empty_env_file)
                init1 = _run_compose(
                    project,
                    env,
                    ["run", "--rm", "db-init"],
                    env_file=empty_env_file,
                    check=True,
                    secrets_to_redact=secrets_tuple,
                )
                assert "fresh disposable database detected" in init1.stdout
                assert "complete database contract verified (PASS)" in init1.stdout
                verified_live = inspect_and_verify_disposable_resources(project, env, run_token=run_token)
                assert verified_live.container_ids and verified_live.volume_names and verified_live.network_ids
                report["ownership_verified"] = True
                eng = create_engine(normalize_database_url(host_db_url))
                try:
                    sql_audit = evaluate_notification_sql_file(eng, _AUDIT_010_SQL)
                    assert sql_audit["overall_ready"] is True, f"Phase 6.2 SQL audit failed: {sql_audit}"
                finally:
                    eng.dispose()

            _run_stage("TEST-01_fresh_startup", _test_01)

            # TEST-02: Immediate second initialization (read-only verification)
            def _test_02() -> None:
                init2 = _run_compose(
                    project,
                    env,
                    ["run", "--rm", "db-init"],
                    env_file=empty_env_file,
                    check=True,
                    secrets_to_redact=secrets_tuple,
                )
                assert "existing database detected; skipping bootstrap and migrations 004-010" in init2.stdout
                assert "complete database contract verified (PASS)" in init2.stdout

            _run_stage("TEST-02_second_initialization", _test_02)

            # TEST-03: Populated database preservation with canonical BEFORE/AFTER fingerprints
            def _test_03() -> None:
                nonlocal fp_before
                _seed_controlled_preservation_fixtures(host_db_url)
                fp_before = _capture_full_fingerprints(host_db_url)
                init3 = _run_compose(
                    project,
                    env,
                    ["run", "--rm", "db-init"],
                    env_file=empty_env_file,
                    check=True,
                    secrets_to_redact=secrets_tuple,
                )
                assert "existing database detected" in init3.stdout
                fp_after_init = _capture_full_fingerprints(host_db_url)
                assert fp_before == fp_after_init, "Fingerprints drifted after re-running db-init!"
                preservation_artifact["before"] = fp_before
                preservation_artifact["comparisons"]["after_reinit"] = {"matched": True, "counts": fp_after_init["counts"]}  # type: ignore[index]

            _run_stage("TEST-03_populated_preservation", _test_03)

            # TEST-04: PostgreSQL restart with existing disposable volume
            def _test_04() -> None:
                _run_compose(
                    project,
                    env,
                    ["restart", "postgres"],
                    env_file=empty_env_file,
                    secrets_to_redact=secrets_tuple,
                )
                _wait_postgres_healthy(project, env, env_file=empty_env_file)
                init4 = _run_compose(
                    project,
                    env,
                    ["run", "--rm", "db-init"],
                    env_file=empty_env_file,
                    check=True,
                    secrets_to_redact=secrets_tuple,
                )
                assert "existing database detected" in init4.stdout
                fp_after_restart = _capture_full_fingerprints(host_db_url)
                assert fp_before == fp_after_restart, "Fingerprints drifted after PostgreSQL restart!"
                preservation_artifact["comparisons"]["after_postgres_restart"] = {  # type: ignore[index]
                    "matched": True,
                    "counts": fp_after_restart["counts"],
                }

            _run_stage("TEST-04_postgres_restart", _test_04)

            # TEST-05: Complete Compose recreation (down WITHOUT -v, up -d) + verified n8n persistence
            def _test_05() -> None:
                _run_compose(
                    project,
                    env,
                    ["up", "-d"],
                    env_file=empty_env_file,
                    secrets_to_redact=secrets_tuple,
                )
                h1 = _wait_http_200(f"http://127.0.0.1:{backend_port}/api/v1/health/database")
                assert h1.json()["status"] == "healthy"
                _wait_http_200(f"http://127.0.0.1:{n8n_port}/healthz")

                n8n_marker = f"nyay-p64-n8n-persist-{run_token}"
                _run_compose(
                    project,
                    env,
                    [
                        "exec",
                        "-T",
                        "n8n",
                        "sh",
                        "-eu",
                        "-c",
                        f"test -s /home/node/.n8n/database.sqlite && printf '%s' '{n8n_marker}' > /home/node/.n8n/.nyay_p64_marker",
                    ],
                    env_file=empty_env_file,
                    check=True,
                    secrets_to_redact=secrets_tuple,
                )

                # Stop containers without deleting volumes (NEVER -v, no --remove-orphans) and recreate with same run_token
                _run_compose(
                    project,
                    env,
                    ["down"],
                    env_file=empty_env_file,
                    secrets_to_redact=secrets_tuple,
                )
                _run_compose(
                    project,
                    env,
                    ["up", "-d"],
                    env_file=empty_env_file,
                    secrets_to_redact=secrets_tuple,
                )
                _wait_postgres_healthy(project, env, env_file=empty_env_file)
                h2 = _wait_http_200(f"http://127.0.0.1:{backend_port}/api/v1/health/database")
                assert h2.json()["status"] == "healthy"
                _wait_http_200(f"http://127.0.0.1:{n8n_port}/healthz")

                persisted_marker = _run_compose(
                    project,
                    env,
                    [
                        "exec",
                        "-T",
                        "n8n",
                        "sh",
                        "-eu",
                        "-c",
                        "test -s /home/node/.n8n/database.sqlite && cat /home/node/.n8n/.nyay_p64_marker",
                    ],
                    env_file=empty_env_file,
                    check=True,
                    secrets_to_redact=secrets_tuple,
                ).stdout.strip()
                assert persisted_marker == n8n_marker, "n8n volume marker did not persist across Compose recreation!"

                # Verify every recreated container, volume, and network still carries exact per-run ownership
                verified_recreated = inspect_and_verify_disposable_resources(project, env, run_token=run_token)
                assert len(verified_recreated.volume_names) == len(EXPECTED_DISPOSABLE_VOLUME_KEYS)

                fp_after_recreate = _capture_full_fingerprints(host_db_url)
                assert fp_before == fp_after_recreate, "Fingerprints drifted after full Compose recreation!"
                preservation_artifact["comparisons"]["after_compose_recreation"] = {  # type: ignore[index]
                    "matched": True,
                    "counts": fp_after_recreate["counts"],
                    "n8n_volume_persisted": True,
                }

            _run_stage("TEST-05_compose_recreation", _test_05)

            # TEST-06: TLS verification (host + backend container + normalize_database_url strictness)
            def _test_06() -> None:
                eng_tls = create_engine(normalize_database_url(host_db_url))
                try:
                    with eng_tls.connect() as conn:
                        ssl_row = conn.execute(
                            text(
                                "SELECT ssl, version, cipher FROM pg_catalog.pg_stat_ssl "
                                "WHERE pid = pg_catalog.pg_backend_pid()"
                            )
                        ).one()
                        assert ssl_row[0] is True and ssl_row[1] and ssl_row[2]
                        host_tls_info = {
                            "ssl": bool(ssl_row[0]),
                            "version": str(ssl_row[1]),
                            "cipher": str(ssl_row[2]),
                        }
                finally:
                    eng_tls.dispose()

                in_container = _run_compose(
                    project,
                    env,
                    ["exec", "-T", "backend", "python", "-c", BACKEND_TLS_PROBE_SCRIPT],
                    env_file=empty_env_file,
                    check=True,
                    secrets_to_redact=secrets_tuple,
                )
                backend_tls_info = json.loads(in_container.stdout.strip().splitlines()[-1])
                assert backend_tls_info["ssl"] is True and backend_tls_info["version"] and backend_tls_info["cipher"]

                try:
                    normalize_database_url("postgresql+psycopg://u:p@postgres:5432/nyay_grievance_test?sslmode=disable")
                    raise AssertionError("normalize_database_url unexpectedly allowed sslmode=disable on postgres!")
                except InvalidDatabaseUrlError:
                    pass

                tls_artifact["host_connection"] = host_tls_info
                tls_artifact["backend_container_connection"] = backend_tls_info
                tls_artifact["remote_sslmode_disable_rejected"] = True
                report["tls"] = tls_artifact

            _run_stage("TEST-06_tls_verification", _test_06)

            # TEST-07: Missing / invalid environment marker rejected safely
            def _test_07() -> None:
                bad_marker_db = "nyay_grievance_test_badmarker"
                _create_isolated_sub_db(host_db_url, bad_marker_db)
                try:
                    _run_db_init_against_db(
                        project,
                        env,
                        bad_marker_db,
                        env_file=empty_env_file,
                        check=True,
                        secrets_to_redact=secrets_tuple,
                    )
                    bad_marker_url = (
                        f"postgresql+psycopg://{pg_user}:{pg_pass}@127.0.0.1:{pg_port}/{bad_marker_db}?sslmode=require"
                    )
                    em = create_engine(normalize_database_url(bad_marker_url))
                    try:
                        with em.begin() as conn:
                            conn.execute(text("DELETE FROM app.test_environment_marker"))
                    finally:
                        em.dispose()
                    res_bad_marker = _run_db_init_against_db(
                        project,
                        env,
                        bad_marker_db,
                        env_file=empty_env_file,
                        check=False,
                        secrets_to_redact=secrets_tuple,
                    )
                    assert res_bad_marker.returncode != 0
                    assert "marker" in (res_bad_marker.stderr + res_bad_marker.stdout).lower()
                finally:
                    _drop_isolated_sub_db(host_db_url, bad_marker_db)

            _run_stage("TEST-07_missing_marker_rejected", _test_07)

            # TEST-08: Incomplete migration (missing notification table) rejected safely
            def _test_08() -> None:
                partial_db = "nyay_grievance_test_partial"
                _create_isolated_sub_db(host_db_url, partial_db)
                try:
                    _run_db_init_against_db(
                        project,
                        env,
                        partial_db,
                        env_file=empty_env_file,
                        check=True,
                        secrets_to_redact=secrets_tuple,
                    )
                    partial_url = (
                        f"postgresql+psycopg://{pg_user}:{pg_pass}@127.0.0.1:{pg_port}/{partial_db}?sslmode=require"
                    )
                    ep = create_engine(normalize_database_url(partial_url))
                    try:
                        with ep.begin() as conn:
                            conn.execute(text("DROP TABLE app.sla_alert_claims"))
                    finally:
                        ep.dispose()
                    res_partial = _run_db_init_against_db(
                        project,
                        env,
                        partial_db,
                        env_file=empty_env_file,
                        check=False,
                        secrets_to_redact=secrets_tuple,
                    )
                    assert res_partial.returncode != 0
                    assert "sla_alert_claims" in (res_partial.stderr + res_partial.stdout)
                finally:
                    _drop_isolated_sub_db(host_db_url, partial_db)

            _run_stage("TEST-08_incomplete_migration_rejected", _test_08)

            # TEST-09: Concurrent initialization serialized safely by session advisory lock
            def _test_09() -> None:
                conc_db = "nyay_grievance_test_concurrent"
                _create_isolated_sub_db(host_db_url, conc_db)
                try:
                    with ThreadPoolExecutor(max_workers=2) as pool:
                        f1 = pool.submit(
                            _run_db_init_against_db,
                            project,
                            env,
                            conc_db,
                            env_file=empty_env_file,
                            check=False,
                            secrets_to_redact=secrets_tuple,
                        )
                        f2 = pool.submit(
                            _run_db_init_against_db,
                            project,
                            env,
                            conc_db,
                            env_file=empty_env_file,
                            check=False,
                            secrets_to_redact=secrets_tuple,
                        )
                        r1 = f1.result(timeout=180)
                        r2 = f2.result(timeout=180)
                    assert r1.returncode == 0 and r2.returncode == 0, (
                        f"Concurrent init failed: rc=({r1.returncode},{r2.returncode})"
                    )
                    modes = [
                        "fresh" if "fresh disposable database detected" in r.stdout else "existing"
                        for r in (r1, r2)
                    ]
                    assert sorted(modes) == ["existing", "fresh"], f"Expected one fresh + one existing, got {modes}"
                finally:
                    _drop_isolated_sub_db(host_db_url, conc_db)

            _run_stage("TEST-09_concurrent_initialization", _test_09)

            # TEST-10: Complete notification regression (synthetic enqueue, simulator templates, callbacks, workers)
            def _test_10() -> None:
                _wait_exec_ready(
                    project,
                    env,
                    "notification-dispatcher",
                    DISPATCHER_READY_PROBE_SCRIPT,
                    env_file=empty_env_file,
                    secrets_to_redact=secrets_tuple,
                )
                _wait_exec_ready(
                    project,
                    env,
                    "sla-monitor",
                    SLA_READY_PROBE_SCRIPT,
                    env_file=empty_env_file,
                    secrets_to_redact=secrets_tuple,
                )

                enq = _run_compose(
                    project,
                    env,
                    [
                        "exec",
                        "-T",
                        "notification-dispatcher",
                        "python",
                        "-m",
                        "scripts.run_notification_dispatcher",
                        "--enqueue-synthetic",
                        "--alias",
                        "citizen-demo",
                        "--locale",
                        "mr",
                        "--template",
                        "grievance_registered",
                    ],
                    env_file=empty_env_file,
                    check=True,
                    secrets_to_redact=secrets_tuple,
                )
                m_evt = re.search(r"event_id=(\S+)", enq.stdout)
                assert m_evt is not None and m_evt.group(1) != "none", f"Missing synthetic event_id in: {enq.stdout}"
                syn_event_id = m_evt.group(1)

                eng_syn = create_engine(normalize_database_url(host_db_url))
                try:
                    with eng_syn.connect() as conn:
                        outbox_cnt = int(
                            conn.execute(
                                text("SELECT COUNT(*) FROM app.notification_outbox WHERE event_id = :eid"),
                                {"eid": syn_event_id},
                            ).scalar_one()
                        )
                        deliv_channels = sorted(
                            conn.execute(
                                text(
                                    "SELECT d.channel FROM app.notification_deliveries d "
                                    "JOIN app.notification_outbox o ON o.id = d.outbox_id "
                                    "WHERE o.event_id = :eid"
                                ),
                                {"eid": syn_event_id},
                            ).scalars().all()
                        )
                        assert outbox_cnt == 1, f"Expected 1 synthetic outbox row, got {outbox_cnt}"
                        assert deliv_channels == ["email", "sms", "whatsapp"], f"Unexpected channels: {deliv_channels}"
                finally:
                    eng_syn.dispose()

                sim_probe = _run_compose(
                    project,
                    env,
                    ["exec", "-T", "notification-dispatcher", "python", "-c", SIMULATOR_MULTILINGUAL_PROBE_SCRIPT],
                    env_file=empty_env_file,
                    check=True,
                    secrets_to_redact=secrets_tuple,
                )
                assert "SIMULATOR_MULTILINGUAL_OK" in sim_probe.stdout

                inbox_probe = _run_compose(
                    project,
                    env,
                    ["exec", "-T", "notification-simulator", "python", "-c", SIMULATOR_INBOX_VERIFY_SCRIPT],
                    env_file=empty_env_file,
                    check=True,
                    secrets_to_redact=secrets_tuple,
                )
                assert "SIMULATOR_INBOX_VERIFIED" in inbox_probe.stdout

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
                        db_now_cb: datetime = conn.execute(text("SELECT pg_catalog.now()")).scalar_one()
                        ob_id = uuid.uuid4()
                        conn.execute(
                            text(
                                "INSERT INTO app.notification_outbox ("
                                "id, event_id, action_key, event_type, recipient_alias, preferred_language, "
                                "template, trace_id, is_sensitive_masked, created_at, updated_at"
                                ") VALUES ("
                                ":oid, :eid, :ak, 'GRIEVANCE_REGISTERED', 'citizen-demo', 'mr', "
                                "'grievance_registered', 'trc-p64-cb-001', false, :now, :now)"
                            ),
                            {"oid": ob_id, "eid": evt_test_id, "ak": ak_test, "now": db_now_cb},
                        )
                        conn.execute(
                            text(
                                "INSERT INTO app.notification_deliveries ("
                                "id, delivery_id, outbox_id, channel, canonical_payload, payload_hash, "
                                "status, attempt_count, max_attempts, last_attempt_at, created_at, updated_at"
                                ") VALUES ("
                                ":pk, :did, :oid, 'sms', :pl, :ph, 'AWAITING_CALLBACK', 1, 5, :now, :now, :now)"
                            ),
                            {
                                "pk": uuid.uuid4(),
                                "did": dlv_test_id,
                                "oid": ob_id,
                                "pl": payload_cb,
                                "ph": phash_cb,
                                "now": db_now_cb,
                            },
                        )
                        conn.execute(
                            text(
                                "INSERT INTO app.notification_delivery_attempts ("
                                "id, delivery_id, attempt_number, started_at, result_status, http_status, created_at"
                                ") VALUES (:aid, :did, 1, :now, 'AWAITING_CALLBACK', 200, :now)"
                            ),
                            {"aid": uuid.uuid4(), "did": dlv_test_id, "now": db_now_cb},
                        )
                finally:
                    eng_cb.dispose()

                now_ts = int(time.time())
                inner_cb = json.dumps(
                    {"delivery_id": dlv_test_id, "status": "delivered", "replay": False},
                    separators=(",", ":"),
                )
                bad_resp = httpx.post(
                    f"http://127.0.0.1:{backend_port}/api/v1/callbacks/n8n",
                    json={"payload": inner_cb, "timestamp": now_ts, "signature": "0" * 64},
                    timeout=10.0,
                )
                assert bad_resp.status_code == 401, f"Expected 401 on invalid callback signature, got {bad_resp.status_code}"

                good_sig = signature(inner_cb.encode("utf-8"), now_ts, callback_secret)
                ok_resp = httpx.post(
                    f"http://127.0.0.1:{backend_port}/api/v1/callbacks/n8n",
                    json={"payload": inner_cb, "timestamp": now_ts, "signature": good_sig},
                    timeout=10.0,
                )
                assert ok_resp.status_code == 200, f"Expected 200 on valid callback, got {ok_resp.status_code}"

                dup_resp = httpx.post(
                    f"http://127.0.0.1:{backend_port}/api/v1/callbacks/n8n",
                    json={"payload": inner_cb, "timestamp": now_ts, "signature": good_sig},
                    timeout=10.0,
                )
                assert dup_resp.status_code == 200

                _run_compose(
                    project,
                    env,
                    ["exec", "-T", "notification-dispatcher", "python", "-m", "scripts.run_notification_dispatcher", "--once"],
                    env_file=empty_env_file,
                    check=True,
                    secrets_to_redact=secrets_tuple,
                )
                _run_compose(
                    project,
                    env,
                    ["exec", "-T", "sla-monitor", "python", "-m", "scripts.run_sla_monitor", "--once"],
                    env_file=empty_env_file,
                    check=True,
                    secrets_to_redact=secrets_tuple,
                )

                eng_v = create_engine(normalize_database_url(host_db_url))
                try:
                    with eng_v.connect() as conn:
                        st = conn.execute(
                            text("SELECT status, attempt_count FROM app.notification_deliveries WHERE delivery_id = :did"),
                            {"did": dlv_test_id},
                        ).one()
                        assert st[0] == "DELIVERED" and int(st[1]) == 1
                        rc_cnt = int(
                            conn.execute(
                                text("SELECT COUNT(*) FROM app.notification_callback_receipts WHERE delivery_id = :did"),
                                {"did": dlv_test_id},
                            ).scalar_one()
                        )
                        assert rc_cnt == 1
                        sla_cnt = int(conn.execute(text("SELECT COUNT(*) FROM app.sla_alert_claims")).scalar_one())
                        assert sla_cnt == 1, f"Expected 1 preserved SLA claim without duplicates, got {sla_cnt}"
                finally:
                    eng_v.dispose()

            _run_stage("TEST-10_notification_regression", _test_10)
            report["overall"] = "PASS"
        except BaseException as exc:
            primary_exc = exc
            report["overall"] = "FAIL"
        finally:
            try:
                safe_destructive_compose_cleanup(
                    project,
                    env,
                    run_token=run_token,
                    ownership_file=ownership_file,
                    secrets_to_redact=secrets_tuple,
                )
                report["cleanup_verified"] = True
            except BaseException as cleanup_exc:
                report["cleanup_error"] = {
                    "error_type": type(cleanup_exc).__name__,
                    "detail": sanitize_diagnostic(str(cleanup_exc), secrets_to_redact=secrets_tuple),
                }
                if primary_exc is None:
                    report["overall"] = "FAIL"
                    primary_exc = cleanup_exc

            if output_path is not None:
                output_path.parent.mkdir(parents=True, exist_ok=True)
                output_path.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
                (output_path.parent / "preservation.json").write_text(
                    json.dumps(preservation_artifact, indent=2, sort_keys=True),
                    encoding="utf-8",
                )
                (output_path.parent / "tls.json").write_text(
                    json.dumps(tls_artifact, indent=2, sort_keys=True),
                    encoding="utf-8",
                )

        if primary_exc is not None:
            raise primary_exc
        return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Phase 6.4 Compose Bootstrap & TLS Live Verifier")
    parser.add_argument("--project", default=None, help="Disposable project identity (allowlisted).")
    parser.add_argument("--pg-port", type=int, default=54343)
    parser.add_argument("--backend-port", type=int, default=18000)
    parser.add_argument("--n8n-port", type=int, default=15678)
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument("--ownership-file", type=Path, default=None)
    parser.add_argument(
        "--fallback-cleanup",
        action="store_true",
        help="Run hardened per-run ownership-verified fallback cleanup only.",
    )
    args = parser.parse_args(argv)

    if args.fallback_cleanup:
        if not args.project or args.ownership_file is None:
            print("--fallback-cleanup requires --project and --ownership-file.", file=sys.stderr)
            return 2
        try:
            outcome = run_ci_fallback_cleanup(project=args.project, ownership_file=args.ownership_file)
            print(json.dumps({"cleanup_outcome": outcome, "project": args.project}, indent=2))
            return 0
        except Exception as exc:
            print(
                json.dumps(
                    {
                        "cleanup_outcome": "FAILED",
                        "error_type": type(exc).__name__,
                        "detail": sanitize_diagnostic(str(exc)),
                    },
                    indent=2,
                ),
                file=sys.stderr,
            )
            return 1

    project = args.project or generate_local_disposable_project()
    try:
        report = run_suite(
            project=project,
            pg_port=args.pg_port,
            backend_port=args.backend_port,
            n8n_port=args.n8n_port,
            output_path=args.output,
            ownership_file=args.ownership_file,
        )
    except Exception as exc:
        print(
            json.dumps(
                {
                    "overall": "FAIL",
                    "error_type": type(exc).__name__,
                    "detail": sanitize_diagnostic(str(exc)),
                },
                indent=2,
            ),
            file=sys.stderr,
        )
        return 1

    print(
        json.dumps(
            {
                "overall": report["overall"],
                "ownership_verified": report.get("ownership_verified"),
                "cleanup_verified": report.get("cleanup_verified"),
                "tests": report["tests"],
                "tls": report.get("tls"),
                "cleanup_error": report.get("cleanup_error"),
            },
            indent=2,
        )
    )
    return 0 if report.get("overall") == "PASS" and not report.get("cleanup_error") else 1


if __name__ == "__main__":
    raise SystemExit(main())
