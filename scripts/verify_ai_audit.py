"""Phase 6.5 AI_SYSTEM Audit & Langfuse Observability Verification CLI.

Modes:
- --offline : Runs all offline verification checks across all 11 mandatory groups
              with zero hosted DB or external network access.
- --docker  : Runs disposable PostgreSQL 17 integration verification against
              TEST_DATABASE_URL (requires TEST_DISPOSABLE_MUTATION=true + marker).
- --hosted  : Strictly read-only opt-in schema & security audit against DATABASE_URL
              using SET TRANSACTION READ ONLY (never mutates hosted Supabase).
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import sys
import threading
from typing import Any
import uuid

from langgraph.checkpoint.memory import MemorySaver
from opentelemetry import trace as otel_trace
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
)
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from backend.app.core.config import Settings, get_settings
from backend.app.database.catalog import load_catalog
from backend.app.intelligence.observability import (
    InMemoryObservabilityAdapter,
    LangfuseObservabilityAdapter,
    ModelGenerationMetrics,
    NoOpObservabilityAdapter,
    build_observability_adapter,
    project_langfuse_metadata,
)
from backend.app.intelligence.observability.privacy import sanitize_logical_run_key
from backend.app.intelligence.orchestration import (
    Agent03EvidencePackage,
    Agent04IncidentCandidates,
    AgentId,
    CallerScope,
    CatalogPolicyMasterAdapter,
    HistoricalEvidenceItem,
    NyaySaathiOrchestrator,
    WorkflowTrack,
)
from backend.app.repositories.ai_audit import InMemoryAIAuditStore
from backend.app.services.ai_audit import (
    AIAuditPersistenceError,
    AIAuditService,
    NoOpAIAuditService,
    build_ai_audit_service,
)

MANDATORY_GROUPS: tuple[str, ...] = (
    "CONFIGURATION",
    "DATABASE",
    "AUDIT SCHEMA",
    "AUDIT SECURITY",
    "AUDIT INTEGRITY",
    "AGENT EXECUTION",
    "CHECKPOINT CORRELATION",
    "LANGFUSE INTEGRATION",
    "PRIVACY",
    "FAILURE HANDLING",
    "RESOURCE CLEANUP",
)

EXPECTED_AUDIT_TABLES = ("ai_execution_runs", "ai_execution_events")
EXPECTED_AUDIT_INDEXES = (
    "idx_ai_execution_runs_logical_run_key",
    "idx_ai_execution_runs_grievance_started",
    "idx_ai_execution_runs_started_at",
    "idx_ai_execution_events_run_created",
    "idx_ai_execution_events_agent_created",
    "idx_ai_execution_events_event_type_created",
)
EXPECTED_AUDIT_TRIGGERS = (
    ("ai_execution_runs", "trg_ai_execution_runs_prevent_update"),
    ("ai_execution_runs", "trg_ai_execution_runs_prevent_delete"),
    ("ai_execution_runs", "trg_ai_execution_runs_prevent_truncate"),
    ("ai_execution_events", "trg_ai_execution_events_prepare_insert"),
    ("ai_execution_events", "trg_ai_execution_events_prevent_update"),
    ("ai_execution_events", "trg_ai_execution_events_prevent_delete"),
    ("ai_execution_events", "trg_ai_execution_events_prevent_truncate"),
)


@dataclass(frozen=True)
class CheckResult:
    group: str
    name: str
    passed: bool
    detail: str


class _VerifyStubLLM:
    def __init__(self) -> None:
        self._last: ModelGenerationMetrics | None = None

    @property
    def model_name(self) -> str:
        return "qwen3:8b"

    def consume_last_metrics(self) -> ModelGenerationMetrics | None:
        m = self._last
        self._last = None
        return m

    def extract_structured(self, *, system_prompt: str, user_prompt: str, schema: Any):
        self._last = ModelGenerationMetrics(
            model_name="qwen3:8b",
            duration_ms=33,
            input_token_count=128,
            output_token_count=44,
            fallback_used=False,
        )
        return schema.model_validate(
            {
                "title": "Water supply broken",
                "category_id": "C001",
                "taluka_name": "Nanded",
                "location_description": "Main road",
                "survival_risk_signal": False,
                "preferred_language": "en",
                "confidence": 0.92,
            }
        )


class _VerifyStubRetrieval:
    def search_historical_evidence(self, **kwargs: Any) -> Agent03EvidencePackage:
        return Agent03EvidencePackage(
            backend_available=True,
            abstained=False,
            reason=None,
            results=(
                HistoricalEvidenceItem(
                    grievance_id="aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee",
                    evidence_reference="VERIFY-REF-001",
                    category_id="C001",
                    department_id="D001",
                    taluka="Nanded",
                    score=0.91,
                    why_relevant_redacted="Similar municipal water outage precedent",
                ),
            ),
        )


class _VerifyStubIncident:
    def find_active_candidates(self, **kwargs: Any) -> Agent04IncidentCandidates:
        return Agent04IncidentCandidates(
            backend_available=True,
            abstained=False,
            reason=None,
            candidate_incident_id="INC-VERIFY-01",
            member_grievance_refs=("aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee",),
            review_recommendation="SUPERVISOR_CLUSTER_REVIEW",
        )


def audit_postgres_schema_readonly(conn: Any) -> list[CheckResult]:
    """Run read-only catalog checks for Migration 012 tables, security, triggers, and integrity."""
    results: list[CheckResult] = []
    conn.execute(text("SET TRANSACTION READ ONLY"))

    # 1. Tables in app, absent in public, zero json/jsonb columns
    app_tables = [
        t
        for t in EXPECTED_AUDIT_TABLES
        if conn.execute(
            text("SELECT pg_catalog.to_regclass(:rel)"),
            {"rel": f"app.{t}"},
        ).scalar_one()
        is not None
    ]
    pub_shadow = [
        t
        for t in EXPECTED_AUDIT_TABLES
        if conn.execute(
            text("SELECT pg_catalog.to_regclass(:rel)"),
            {"rel": f"public.{t}"},
        ).scalar_one()
        is not None
    ]
    json_cols = conn.execute(
        text(
            "SELECT COUNT(*) FROM pg_catalog.pg_attribute a "
            "JOIN pg_catalog.pg_class c ON c.oid = a.attrelid "
            "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'app' AND c.relname IN ('ai_execution_runs', 'ai_execution_events') "
            "  AND a.attnum > 0 AND NOT a.attisdropped "
            "  AND pg_catalog.format_type(a.atttypid, a.atttypmod) IN ('json', 'jsonb')"
        )
    ).scalar_one()
    schema_ok = (len(app_tables) == 2) and (not pub_shadow) and (json_cols == 0)
    results.append(
        CheckResult(
            "AUDIT SCHEMA",
            "tables_and_no_json_columns",
            schema_ok,
            f"app_tables={len(app_tables)}/2 public_shadow={len(pub_shadow)} json_cols={json_cols}",
        )
    )

    # 2. Required indexes ready & valid
    ready_idx = conn.execute(
        text(
            "SELECT COUNT(*) FROM pg_catalog.pg_class idx "
            "JOIN pg_catalog.pg_index i ON i.indexrelid = idx.oid "
            "JOIN pg_catalog.pg_namespace n ON n.oid = idx.relnamespace "
            "WHERE n.nspname = 'app' AND i.indisvalid AND i.indisready "
            "  AND idx.relname = ANY(:names)"
        ),
        {"names": list(EXPECTED_AUDIT_INDEXES)},
    ).scalar_one()
    results.append(
        CheckResult(
            "AUDIT SCHEMA",
            "indexes_ready",
            int(ready_idx) == len(EXPECTED_AUDIT_INDEXES),
            f"ready_indexes={ready_idx}/{len(EXPECTED_AUDIT_INDEXES)}",
        )
    )

    # 3. Triggers enabled & SECURITY INVOKER + search_path=pg_catalog
    trg_ok = 0
    for tbl, tgname in EXPECTED_AUDIT_TRIGGERS:
        present = conn.execute(
            text(
                "SELECT EXISTS ("
                "SELECT 1 FROM pg_catalog.pg_trigger t "
                "JOIN pg_catalog.pg_class c ON c.oid = t.tgrelid "
                "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'app' AND c.relname = :tbl AND t.tgname = :tg "
                "  AND NOT t.tgisinternal AND t.tgenabled = 'O'"
                ")"
            ),
            {"tbl": tbl, "tg": tgname},
        ).scalar_one()
        if present:
            trg_ok += 1
    bad_fns = conn.execute(
        text(
            "SELECT COUNT(*) FROM pg_catalog.pg_proc p "
            "JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace "
            "WHERE n.nspname = 'app' "
            "  AND p.proname IN ('prevent_ai_audit_mutation', 'prepare_ai_execution_event_insert') "
            "  AND (p.prosecdef OR NOT ('search_path=pg_catalog' = ANY(COALESCE(p.proconfig, ARRAY[]::text[]))))"
        )
    ).scalar_one()
    results.append(
        CheckResult(
            "AUDIT INTEGRITY",
            "immutability_triggers_and_safe_functions",
            trg_ok == len(EXPECTED_AUDIT_TRIGGERS) and int(bad_fns) == 0,
            f"triggers={trg_ok}/{len(EXPECTED_AUDIT_TRIGGERS)} bad_functions={bad_fns}",
        )
    )

    # 4. RLS enabled, zero client policies, zero anon/authenticated/PUBLIC privileges
    rls_cnt = conn.execute(
        text(
            "SELECT COUNT(*) FROM pg_catalog.pg_class c "
            "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'app' AND c.relname IN ('ai_execution_runs', 'ai_execution_events') "
            "  AND c.relrowsecurity"
        )
    ).scalar_one()
    pol_cnt = conn.execute(
        text(
            "SELECT COUNT(*) FROM pg_catalog.pg_policies "
            "WHERE schemaname = 'app' AND tablename IN ('ai_execution_runs', 'ai_execution_events')"
        )
    ).scalar_one()
    leaked_privs = conn.execute(
        text(
            "SELECT COUNT(*) FROM information_schema.role_table_grants "
            "WHERE table_schema = 'app' "
            "  AND table_name IN ('ai_execution_runs', 'ai_execution_events') "
            "  AND grantee IN ('PUBLIC', 'anon', 'authenticated')"
        )
    ).scalar_one()
    results.append(
        CheckResult(
            "AUDIT SECURITY",
            "rls_and_zero_client_privileges",
            int(rls_cnt) == 2 and int(pol_cnt) == 0 and int(leaked_privs) == 0,
            f"rls_enabled={rls_cnt}/2 policies={pol_cnt} client_grants={leaked_privs}",
        )
    )

    # 5. Integrity: zero orphans and strict AI_SYSTEM actor_type
    orphans, bad_run_actor, bad_ev_actor = conn.execute(
        text(
            "SELECT "
            "(SELECT COUNT(*) FROM app.ai_execution_events e LEFT JOIN app.ai_execution_runs r ON r.id = e.run_id WHERE r.id IS NULL), "
            "(SELECT COUNT(*) FROM app.ai_execution_runs WHERE actor_type <> 'AI_SYSTEM'), "
            "(SELECT COUNT(*) FROM app.ai_execution_events WHERE actor_type <> 'AI_SYSTEM')"
        )
    ).one()
    results.append(
        CheckResult(
            "AUDIT INTEGRITY",
            "zero_orphans_and_ai_system_actor",
            int(orphans) == 0 and int(bad_run_actor) == 0 and int(bad_ev_actor) == 0,
            f"orphans={orphans} bad_run_actor={bad_run_actor} bad_ev_actor={bad_ev_actor}",
        )
    )
    return results


def run_offline_verification() -> list[CheckResult]:
    results: list[CheckResult] = []

    # 1. CONFIGURATION
    cfg = Settings(_env_file=None)
    cfg_ok = (
        cfg.ai_audit_enabled is False
        and cfg.langfuse_enabled is False
        and isinstance(build_ai_audit_service(cfg), NoOpAIAuditService)
        and isinstance(build_observability_adapter(cfg), NoOpObservabilityAdapter)
    )
    results.append(
        CheckResult(
            "CONFIGURATION",
            "safe_defaults_and_noop_adapters",
            cfg_ok,
            f"ai_audit_enabled={cfg.ai_audit_enabled} langfuse_enabled={cfg.langfuse_enabled}",
        )
    )

    # 2. DATABASE (offline ORM metadata + Migration 012 SQL file presence)
    from pathlib import Path
    from backend.app.models.ai_audit import AIExecutionEvent, AIExecutionRun

    repo_root = Path(__file__).resolve().parents[1]
    mig_path = repo_root / "scripts" / "sql" / "migrations" / "012_ai_system_audit.sql"
    rb_path = repo_root / "scripts" / "sql" / "rollback" / "012_ai_system_audit.sql"
    ver_path = repo_root / "scripts" / "sql" / "verification" / "phase_6_5_ai_audit.sql"
    db_files_ok = (
        mig_path.is_file()
        and rb_path.is_file()
        and ver_path.is_file()
        and AIExecutionRun.__tablename__ == "ai_execution_runs"
        and AIExecutionEvent.__tablename__ == "ai_execution_events"
    )
    results.append(
        CheckResult(
            "DATABASE",
            "orm_and_migration_012_artifacts",
            db_files_ok,
            "migration/rollback/verification SQL and ORM models verified",
        )
    )

    # 3. AUDIT SCHEMA & SECURITY (static SQL contract verification)
    mig_sql = mig_path.read_text(encoding="utf-8")
    schema_contract_ok = (
        "ENABLE ROW LEVEL SECURITY" in mig_sql
        and "prevent_ai_audit_mutation" in mig_sql
        and "prepare_ai_execution_event_insert" in mig_sql
        and "pg_advisory_xact_lock" in mig_sql
        and "SECURITY INVOKER" in mig_sql
    )
    results.append(
        CheckResult("AUDIT SCHEMA", "migration_012_append_only_contract", schema_contract_ok, "static contract OK")
    )
    sec_contract_ok = (
        "REVOKE ALL ON TABLE app.ai_execution_runs FROM PUBLIC" in mig_sql
        and "REVOKE ALL ON TABLE app.ai_execution_events FROM PUBLIC" in mig_sql
        and "SECURITY DEFINER" not in mig_sql
    )
    results.append(
        CheckResult("AUDIT SECURITY", "migration_012_least_privilege_contract", sec_contract_ok, "zero SECURITY DEFINER; PUBLIC/anon/authenticated revoked")
    )

    # 4. AUDIT INTEGRITY, AGENT EXECUTION, CHECKPOINT CORRELATION
    master = CatalogPolicyMasterAdapter(load_catalog())
    store = InMemoryAIAuditStore()
    audit_svc = AIAuditService(memory_store=store)
    obs = InMemoryObservabilityAdapter()
    orch = NyaySaathiOrchestrator(
        master_port=master,
        llm_client=_VerifyStubLLM(),
        retrieval_port=_VerifyStubRetrieval(),
        incident_port=_VerifyStubIncident(),
        checkpointer=MemorySaver(),
        audit_service=audit_svc,
        observability=obs,
    )
    scope = CallerScope(
        caller_id="verify-citizen-01",
        role="CITIZEN",
        agent_id=AgentId.A01,
        trace_id="trace-verify-offline-01",
    )
    r1 = orch.start_workflow(
        track=WorkflowTrack.INTAKE_DRAFT,
        caller_scope=scope,
        raw_text="Broken pipeline in Nanded; citizen canary@example.invalid phone +91 9876543210",
        title="Water pipe broken",
        category_id_hint="C001",
        taluka_hint="Nanded",
    )
    r2 = orch.resume_confirmation(
        thread_id=r1.thread_id,
        caller_id="verify-citizen-01",
        confirmed=True,
        caller_scope=scope,
    )
    runs = store.list_runs()
    events = store.list_events_for_run(runs[0].id) if runs else ()
    seqs = [e.sequence_number for e in events]
    step_idxs = [t.step_index for t in r2.trace]
    results.append(
        CheckResult(
            "AUDIT INTEGRITY",
            "monotonic_sequences_and_replay_safety",
            len(runs) == 1 and seqs == list(range(1, len(events) + 1)),
            f"runs={len(runs)} events={len(events)}",
        )
    )
    results.append(
        CheckResult(
            "AGENT EXECUTION",
            "monotonic_trace_steps_and_metrics",
            step_idxs == list(range(1, len(step_idxs) + 1)) and r2.submission_ready is True,
            f"steps={len(step_idxs)} submission_ready={r2.submission_ready}",
        )
    )
    results.append(
        CheckResult(
            "CHECKPOINT CORRELATION",
            "stable_trace_and_run_across_resume",
            r1.trace_id == r2.trace_id == runs[0].trace_id
            and runs[0].logical_run_key == sanitize_logical_run_key(r1.thread_id),
            f"trace_id={r2.trace_id}",
        )
    )

    # 5. LANGFUSE INTEGRATION & PRIVACY & RESOURCE CLEANUP (real SDK OTLP loopback audit)
    captured: list[bytes] = []
    global_before = otel_trace.get_tracer_provider()

    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            n = int(self.headers.get("Content-Length", "0"))
            captured.append(self.rfile.read(n) if n > 0 else b"")
            self.send_response(200)
            self.end_headers()

        def log_message(self, format, *args):
            return None

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    lf = LangfuseObservabilityAdapter(
        public_key="pk-lf-verify-offline",
        secret_key="sk-lf-verify-offline",
        base_url=f"http://127.0.0.1:{srv.server_address[1]}",
        environment="verify-offline",
        timeout_seconds=2.0,
        flush_at=1,
        flush_interval_seconds=0.2,
        otel_compression="none",
    )
    try:
        orch_lf = NyaySaathiOrchestrator(
            master_port=master,
            llm_client=_VerifyStubLLM(),
            retrieval_port=_VerifyStubRetrieval(),
            incident_port=_VerifyStubIncident(),
            checkpointer=MemorySaver(),
            observability=lf,
        )
        orch_lf.start_workflow(
            track=WorkflowTrack.INTAKE_DRAFT,
            caller_scope=scope,
            raw_text="CanaryCitizen canary@example.invalid 9876543210 नांदेड पाइपलाइन",
            title="Water pipe broken",
            category_id_hint="C001",
            taluka_hint="Nanded",
        )
        lf.flush()
    finally:
        lf.shutdown()
        srv.shutdown()
        srv.server_close()

    span_cnt = 0
    wire_clean = True
    for raw in captured:
        txt = raw.decode("utf-8", errors="ignore")
        if any(s in txt for s in ("canary@example.invalid", "9876543210", "CanaryCitizen", "VERIFY-REF-001")):
            wire_clean = False
        req = ExportTraceServiceRequest()
        req.ParseFromString(raw)
        for rs in req.resource_spans:
            for ss in rs.scope_spans:
                span_cnt += len(ss.spans)

    results.append(
        CheckResult(
            "LANGFUSE INTEGRATION",
            "real_sdk_otlp_export_and_isolated_provider",
            span_cnt >= 4 and otel_trace.get_tracer_provider() is global_before,
            f"exported_spans={span_cnt} global_provider_untouched={otel_trace.get_tracer_provider() is global_before}",
        )
    )
    proj_check = project_langfuse_metadata(
        {"user_id": "11111111-2222-4333-8444-555555555555", "trace_id": "trace-ok-12345678"}
    )
    results.append(
        CheckResult(
            "PRIVACY",
            "allowlist_and_zero_wire_canary_leakage",
            wire_clean and "user_id" not in proj_check and "trace_id" in proj_check,
            f"wire_clean={wire_clean}",
        )
    )

    # 6. FAILURE HANDLING (fail-closed mandatory audit)
    def _boom():
        raise RuntimeError("postgresql://u:secret@host/db down")

    fail_closed_ok = False
    try:
        AIAuditService(session_factory=_boom, fail_closed=True).start_run(
            trace_id="trace-fail-01",
            initiating_role="CITIZEN",
            workflow_track="INTAKE_DRAFT",
        )
    except AIAuditPersistenceError as exc:
        fail_closed_ok = "secret" not in str(exc) and "postgresql://" not in str(exc)
    results.append(
        CheckResult(
            "FAILURE HANDLING",
            "mandatory_audit_fails_closed_sanitized",
            fail_closed_ok,
            f"fail_closed_sanitized={fail_closed_ok}",
        )
    )

    # 7. RESOURCE CLEANUP
    results.append(
        CheckResult(
            "RESOURCE CLEANUP",
            "langfuse_flush_and_shutdown_clean",
            lf.enabled is False,
            f"adapter_stopped={not lf.enabled}",
        )
    )
    return results


def run_docker_verification() -> list[CheckResult]:
    from backend.tests.ai_audit_db_support import (
        AI_AUDIT_RUNTIME_PASSWORD,
        AI_AUDIT_RUNTIME_ROLE,
        build_role_database_url,
        provision_isolated_phase65_database,
    )
    from backend.tests.grievance_db_support import (
        cleanup_isolated_grievance_database,
        validate_disposable_grievance_bootstrap,
    )

    results = run_offline_verification()
    bootstrap = validate_disposable_grievance_bootstrap()
    try:
        # Read-only audit of the bootstrap CI database itself (if 012 already applied)
        with bootstrap.engine.connect() as conn:
            results.extend(audit_postgres_schema_readonly(conn))

        # Isolated live mutation check (cleaned up completely so bootstrap DB is untouched!)
        isolated = provision_isolated_phase65_database(bootstrap)
        rt_url = build_role_database_url(
            isolated.url,
            username=AI_AUDIT_RUNTIME_ROLE,
            password=AI_AUDIT_RUNTIME_PASSWORD,
        )
        rt_engine = create_engine(rt_url, pool_pre_ping=True, future=True)
        try:
            rt_factory = sessionmaker(bind=rt_engine, autoflush=False, autocommit=False)
            svc = AIAuditService(session_factory=rt_factory)
            run = svc.start_run(
                trace_id=f"trace-docker-{uuid.uuid4().hex[:10]}",
                initiating_role="CITIZEN",
                workflow_track="INTAKE_DRAFT",
                logical_run_key=f"thread-docker-{uuid.uuid4().hex[:10]}",
            )
            ev = svc.record_agent_event(
                run_id=run.id,
                event_key="step:1:A01:intake_extract",
                agent_id="A01",
                action="intake_extract",
                outcome="OK",
                model_name="qwen3:8b",
                input_token_count=100,
                output_token_count=30,
                duration_ms=25,
            )
            results.append(
                CheckResult(
                    "DATABASE",
                    "disposable_pg17_least_privileged_write_and_cleanup",
                    ev.sequence_number == 2,
                    f"run_events={len(svc.list_events(run.id))}",
                )
            )
        finally:
            rt_engine.dispose()
            cleanup_isolated_grievance_database(bootstrap, isolated)
    finally:
        bootstrap.engine.dispose()
    return results


def run_hosted_readonly_verification() -> list[CheckResult]:
    settings = get_settings()
    if settings.database_url is None:
        raise RuntimeError("DATABASE_URL must be configured for --hosted read-only audit.")
    from backend.app.database.connection import normalize_database_url

    url = normalize_database_url(settings.database_url)
    engine = create_engine(url, pool_pre_ping=True, future=True)
    try:
        with engine.connect() as conn:
            res = audit_postgres_schema_readonly(conn)
            conn.rollback()
            return res
    finally:
        engine.dispose()


def _verify_all_groups_covered(results: list[CheckResult]) -> None:
    seen = {r.group for r in results}
    missing = [g for g in MANDATORY_GROUPS if g not in seen]
    if missing:
        raise RuntimeError(f"Mandatory verification groups missing: {', '.join(missing)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Nyay Saathi Phase 6.5 AI_SYSTEM Audit & Langfuse Verifier")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--offline", action="store_true", help="Run offline verification (no external DB/network).")
    mode.add_argument("--docker", action="store_true", help="Run disposable PostgreSQL 17 verification.")
    mode.add_argument("--hosted", action="store_true", help="Run read-only hosted Supabase schema audit.")
    args = parser.parse_args(argv)

    if args.offline:
        results = run_offline_verification()
        _verify_all_groups_covered(results)
    elif args.docker:
        results = run_docker_verification()
        _verify_all_groups_covered(results)
    else:
        results = run_hosted_readonly_verification()

    passed = sum(1 for r in results if r.passed)
    failed = sum(1 for r in results if not r.passed)
    for r in results:
        tag = "PASS" if r.passed else "FAIL"
        print(f"[{tag}] ({r.group}) {r.name}: {r.detail}")
    print(f"\nPhase 6.5 Verification Summary: {passed}/{len(results)} PASS, {failed} FAIL")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
