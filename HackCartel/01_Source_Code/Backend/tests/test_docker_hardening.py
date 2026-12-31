"""Offline security and production-readiness contract tests for backend Docker deployment files."""

from __future__ import annotations

from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_backend_dockerfile_production_hardening_contract() -> None:
    dockerfile = (REPO_ROOT / "backend" / "Dockerfile").read_text(encoding="utf-8")

    # Multi-stage build with non-root runtime user and read-only application tree
    assert "AS builder" in dockerfile
    assert "AS runtime" in dockerfile
    assert "USER 10001:10001" in dockerfile
    assert "chmod -R a-w,a+rX /srv /opt/venv" in dockerfile

    # Container runtime safety: never load local .env, unbuffered logs, no .pyc writes
    assert "NYAY_IGNORE_ENV_FILE=true" in dockerfile
    assert "PYTHONDONTWRITEBYTECODE=1" in dockerfile
    assert "PYTHONUNBUFFERED=1" in dockerfile
    assert "STOPSIGNAL SIGTERM" in dockerfile

    # Build-time verification of dependencies, syntax, and FastAPI app import
    assert "python -m pip check" in dockerfile
    assert "python -m compileall -q /srv/backend /srv/scripts" in dockerfile
    assert "from backend.app.main import app" in dockerfile

    # Required runtime files copied (including backend/__init__.py & worker entrypoints)
    assert "COPY backend/__init__.py /srv/backend/__init__.py" in dockerfile
    assert "COPY backend/app /srv/backend/app" in dockerfile
    assert "COPY data/raw /srv/data/raw" in dockerfile
    assert "COPY scripts/run_notification_dispatcher.py /srv/scripts/run_notification_dispatcher.py" in dockerfile
    assert "COPY scripts/run_sla_monitor.py /srv/scripts/run_sla_monitor.py" in dockerfile

    # Azure Container Apps reverse-proxy & graceful shutdown uvicorn flags + built-in healthcheck
    assert "HEALTHCHECK" in dockerfile
    assert "--proxy-headers" in dockerfile
    assert "--no-server-header" in dockerfile
    assert "--timeout-graceful-shutdown" in dockerfile
    assert "exec python -m uvicorn backend.app.main:app" in dockerfile


def test_root_dockerignore_enforces_strict_allowlist_and_secret_exclusions() -> None:
    lines = [
        line.strip()
        for line in (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert lines[0] == "**"
    for required_allow in (
        "!backend/",
        "!backend/__init__.py",
        "!backend/app/",
        "!backend/app/**",
        "!backend/requirements.txt",
        "!data/",
        "!data/raw/",
        "!data/raw/*.csv",
        "!scripts/",
        "!scripts/run_notification_dispatcher.py",
        "!scripts/run_sla_monitor.py",
    ):
        assert required_allow in lines
    for required_deny in (
        "**/.env*",
        "**/__pycache__/",
        "**/*.py[cod]",
        "**/.pytest_cache/",
        "**/*.sqlite*",
    ):
        assert required_deny in lines
    # Must never allowlist tests, frontend, or git metadata
    assert "!backend/tests/**" not in lines
    assert "!frontend/**" not in lines


def test_root_docker_compose_hardening_contract() -> None:
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    backend = compose["services"]["backend"]

    assert backend["build"]["dockerfile"] == "backend/Dockerfile"
    assert backend["read_only"] is True
    assert backend["init"] is True
    assert "ALL" in backend["cap_drop"]
    assert "no-new-privileges:true" in backend["security_opt"]
    assert backend["environment"]["NYAY_IGNORE_ENV_FILE"] == "true"
    assert any(str(p).startswith("127.0.0.1:") for p in backend["ports"])
    assert "healthcheck" in backend
    assert "/health" in " ".join(str(x) for x in backend["healthcheck"]["test"])


def test_azure_deploy_workflow_and_runbook_security_contract() -> None:
    wf_path = REPO_ROOT / ".github" / "workflows" / "deploy-azure-backend.yml"
    doc_path = REPO_ROOT / "docs" / "azure-backend-deployment.md"
    assert wf_path.is_file()
    assert doc_path.is_file()

    wf = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
    # Top-level permissions remain read-only; id-token: write is scoped strictly to deploy-azure job
    assert wf["permissions"] == {"contents": "read"}
    jobs = wf["jobs"]
    assert "build-and-smoke-test" in jobs
    assert "deploy-azure" in jobs
    assert jobs["deploy-azure"]["needs"] == "build-and-smoke-test"
    assert jobs["deploy-azure"]["permissions"] == {
        "contents": "read",
        "id-token": "write",
    }

    wf_text = wf_path.read_text(encoding="utf-8")
    # Container smoke test enforces read-only rootfs, dropped caps, non-root UID 10001, and /health check
    assert "--read-only" in wf_text
    assert "--cap-drop ALL" in wf_text
    assert 'test "$UID_VAL" = "10001"' in wf_text
    assert "/api/v1/health/database" in wf_text
    # OIDC login & immutable SHA image tagging (never static password login)
    assert "azure/login@v2" in wf_text
    assert "nyay-saathi-backend:${GIT_SHA}" in wf_text
    assert "az containerapp update" in wf_text
    # Auto-deploy on push to develop is safely gated behind explicit opt-in variable
    assert "vars.AZURE_DEPLOY_ENABLED == 'true'" in wf_text
    # Smoke test supplies a production HTTPS CORS origin so APP_ENV=production validates cleanly
    assert "CORS_ALLOWED_ORIGINS=" in wf_text

    # Confirm Settings() actually accepts the exact production smoke-test env combination
    from backend.app.core.config import Settings

    prod_smoke = Settings(
        _env_file=None,
        app_env="production",
        llm_provider="disabled",
        cors_allowed_origins=["https://smoke-test.example.invalid"],
    )
    assert prod_smoke.app_env == "production"
    assert prod_smoke.llm_provider == "disabled"

