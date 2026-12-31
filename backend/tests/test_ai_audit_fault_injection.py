"""Phase 6.5 disposable PostgreSQL 17 fault-injection tests for Migration 012 drift & audit fail-closed."""

from __future__ import annotations

import os

import pytest
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from backend.app.services.ai_audit import AIAuditPersistenceError, AIAuditService
from backend.tests.ai_audit_db_support import (
    apply_migration_012,
    provision_isolated_phase65_database,
)
from backend.tests.grievance_db_support import (
    cleanup_isolated_grievance_database,
    validate_disposable_grievance_bootstrap,
)

pytestmark = pytest.mark.integration


def _require_disposable_bootstrap():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").strip().lower() not in {"1", "true", "yes"}:
        pytest.skip("Set RUN_DB_INTEGRATION_TESTS=true with disposable PostgreSQL 17.")
    return validate_disposable_grievance_bootstrap()


def test_fault_migration_012_rejects_unrestricted_jsonb_column_and_missing_schema_objects() -> None:
    """Inject schema drift (unrestricted jsonb column, dropped index/constraint, public shadow table)
    and verify Migration 012 fails closed with explicit drift detection."""
    bootstrap = _require_disposable_bootstrap()
    isolated = provision_isolated_phase65_database(bootstrap)
    try:
        # Fault A: Adding unrestricted jsonb column must be rejected by Migration 012 drift validator
        with isolated.engine.begin() as conn:
            conn.exec_driver_sql("ALTER TABLE app.ai_execution_events ADD COLUMN raw_payload jsonb")
        with pytest.raises(Exception) as exc_json:
            apply_migration_012(isolated.engine)
        assert "json" in str(exc_json.value).lower() or "drift" in str(exc_json.value).lower()
        with isolated.engine.begin() as conn:
            conn.exec_driver_sql("ALTER TABLE app.ai_execution_events DROP COLUMN raw_payload")

        # Fault B: Shadow table in public schema must be rejected immediately by preflight
        with isolated.engine.begin() as conn:
            conn.exec_driver_sql("CREATE TABLE public.ai_execution_runs (id uuid)")
        with pytest.raises(Exception) as exc_pub:
            apply_migration_012(isolated.engine)
        assert "public" in str(exc_pub.value).lower()
        with isolated.engine.begin() as conn:
            conn.exec_driver_sql("DROP TABLE public.ai_execution_runs")

        # Fault C: Dropping required CHECK constraint must be caught by Migration 012 drift audit
        with isolated.engine.begin() as conn:
            conn.exec_driver_sql(
                "ALTER TABLE app.ai_execution_events DROP CONSTRAINT ai_execution_events_confidence_check"
            )
        with pytest.raises(Exception) as exc_con:
            apply_migration_012(isolated.engine)
        assert "constraint" in str(exc_con.value).lower() or "drift" in str(exc_con.value).lower()
    finally:
        cleanup_isolated_grievance_database(bootstrap, isolated)
        bootstrap.engine.dispose()


def test_fault_mandatory_audit_service_fails_closed_when_migration_012_absent() -> None:
    """When AI_AUDIT_ENABLED=true against a DB without Migration 012, AIAuditService must fail closed
    with sanitized AIAuditPersistenceError (no raw SQL or DB credentials leaked)."""
    bootstrap = _require_disposable_bootstrap()
    isolated = provision_isolated_phase65_database(
        bootstrap,
        apply_migration_012_flag=False,
        create_runtime_role=False,
    )
    try:
        factory = sessionmaker(bind=isolated.engine, autoflush=False, autocommit=False)
        svc = AIAuditService(session_factory=factory, fail_closed=True)
        with pytest.raises(AIAuditPersistenceError) as exc_info:
            svc.start_run(
                trace_id="trace-fault-no012-01",
                initiating_role="CITIZEN",
                workflow_track="INTAKE_DRAFT",
            )
        err_msg = str(exc_info.value)
        assert "ai_execution_runs" not in err_msg
        assert "postgresql://" not in err_msg
    finally:
        cleanup_isolated_grievance_database(bootstrap, isolated)
        bootstrap.engine.dispose()
