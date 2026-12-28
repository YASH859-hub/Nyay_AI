"""Phase 6.5 disposable PostgreSQL 17 integration tests for Migration 012 AI_SYSTEM audit."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os
import threading
import uuid

from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, IntegrityError, ProgrammingError
from sqlalchemy.orm import sessionmaker

from backend.app.core.exceptions import AuthorizationError
from backend.app.database.catalog import load_catalog
from backend.app.intelligence.observability import InMemoryObservabilityAdapter
from backend.app.intelligence.observability.privacy import sanitize_logical_run_key
from backend.app.intelligence.orchestration import (
    AgentId,
    CallerScope,
    CatalogPolicyMasterAdapter,
    NyaySaathiOrchestrator,
    WorkflowTrack,
)
from backend.app.intelligence.orchestration.checkpointer import (
    _configure_app_connection,
    verify_checkpoint_schema,
)
from backend.app.repositories.ai_audit import AIAuditRepository
from backend.app.services.ai_audit import AIAuditService
from backend.tests.ai_audit_db_support import (
    AI_AUDIT_RUNTIME_PASSWORD,
    AI_AUDIT_RUNTIME_ROLE,
    apply_migration_012,
    apply_rollback_012,
    build_role_database_url,
    collect_phase65_table_fingerprints,
    provision_isolated_phase65_database,
)
from backend.tests.grievance_db_support import (
    cleanup_isolated_grievance_database,
    validate_disposable_grievance_bootstrap,
)
from backend.tests.test_ai_audit_and_langfuse import (
    ALL_CANARIES,
    CANARY_AADHAAR,
    CANARY_COORDS,
    CANARY_EMAIL,
    CANARY_HINDI,
    CANARY_JWT,
    CANARY_MARATHI,
    CANARY_NAME,
    CANARY_PHONE,
    CANARY_SIGNED_URL,
    _StubIncidentPort,
    _StubLLMClient,
    _StubRetrievalPort,
)

pytestmark = pytest.mark.integration


def _require_disposable_bootstrap():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").strip().lower() not in {"1", "true", "yes"}:
        pytest.skip("Set RUN_DB_INTEGRATION_TESTS=true with disposable PostgreSQL 17.")
    return validate_disposable_grievance_bootstrap()


def _make_runtime_session_factory(database_url: str):
    engine = create_engine(database_url, pool_pre_ping=True, future=True)
    return engine, sessionmaker(bind=engine, autoflush=False, autocommit=False)


def _libpq_conninfo(sqlalchemy_url: str) -> str:
    return sqlalchemy_url.replace("postgresql+psycopg://", "postgresql://", 1)


def _extract_pg_sqlstate(exc: DBAPIError) -> str | None:
    orig = getattr(exc, "orig", None)
    return getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)


def test_pg_migration_012_idempotency_constraints_fks_immutability_and_client_isolation() -> None:
    bootstrap = _require_disposable_bootstrap()
    isolated = provision_isolated_phase65_database(bootstrap)
    try:
        # 1. Seed one run & event, then verify idempotent Migration 012 reapplication preserves data
        session_factory = sessionmaker(bind=isolated.engine, autoflush=False, autocommit=False)
        audit_svc = AIAuditService(session_factory=session_factory)
        run = audit_svc.start_run(
            trace_id="trace-pg012-idem-01",
            initiating_role="CITIZEN",
            workflow_track="INTAKE_DRAFT",
            logical_run_key="thread-pg012-idem-01",
        )
        assert run.actor_type == "AI_SYSTEM"

        with isolated.engine.connect() as conn:
            c1, d1 = collect_phase65_table_fingerprints(conn)
        apply_migration_012(isolated.engine)
        with isolated.engine.connect() as conn:
            c2, d2 = collect_phase65_table_fingerprints(conn)
        assert c1 == c2 and d1 == d2

        # 2. Capture pre-mutation fingerprint, then verify FK TRUNCATE protection and
        #    append-only immutability triggers on BOTH tables in independent rolled-back txs.
        with isolated.engine.connect() as conn:
            c_before, d_before = collect_phase65_table_fingerprints(conn)

        # 2a. Independent TRUNCATE of parent table is blocked first by PostgreSQL FK protection (0A000)
        with pytest.raises(DBAPIError) as fk_trunc_exc:
            with isolated.engine.begin() as conn:
                conn.exec_driver_sql("TRUNCATE TABLE app.ai_execution_runs")
        assert _extract_pg_sqlstate(fk_trunc_exc.value) == "0A000"
        fk_trunc_msg = str(fk_trunc_exc.value).lower()
        assert "foreign key" in fk_trunc_msg
        assert "ai_execution_events" in fk_trunc_msg or "ai_execution_runs" in fk_trunc_msg

        # 2b. Joint TRUNCATE (satisfying FK scope without CASCADE) reaches parent BEFORE TRUNCATE trigger (P0001)
        with pytest.raises(DBAPIError) as parent_trunc_exc:
            with isolated.engine.begin() as conn:
                conn.exec_driver_sql(
                    "TRUNCATE TABLE app.ai_execution_runs, app.ai_execution_events"
                )
        assert _extract_pg_sqlstate(parent_trunc_exc.value) == "P0001"
        parent_trunc_msg = str(parent_trunc_exc.value).lower()
        assert "append-only" in parent_trunc_msg
        assert "app.ai_execution_runs" in parent_trunc_msg
        assert "truncate" in parent_trunc_msg

        # 2c. Independent TRUNCATE of child table hits child BEFORE TRUNCATE trigger (P0001)
        with pytest.raises(DBAPIError) as child_trunc_exc:
            with isolated.engine.begin() as conn:
                conn.exec_driver_sql("TRUNCATE TABLE app.ai_execution_events")
        assert _extract_pg_sqlstate(child_trunc_exc.value) == "P0001"
        child_trunc_msg = str(child_trunc_exc.value).lower()
        assert "append-only" in child_trunc_msg
        assert "app.ai_execution_events" in child_trunc_msg
        assert "truncate" in child_trunc_msg

        # 2d. UPDATE and DELETE immutability triggers reject mutations on BOTH tables (P0001)
        for expected_table, expected_op, stmt in (
            (
                "app.ai_execution_runs",
                "update",
                f"UPDATE app.ai_execution_runs SET workflow_track = 'OFFICER_COPILOT' WHERE id = '{run.id}'",
            ),
            (
                "app.ai_execution_runs",
                "delete",
                f"DELETE FROM app.ai_execution_runs WHERE id = '{run.id}'",
            ),
            (
                "app.ai_execution_events",
                "update",
                f"UPDATE app.ai_execution_events SET outcome = 'FAILED' WHERE run_id = '{run.id}'",
            ),
            (
                "app.ai_execution_events",
                "delete",
                f"DELETE FROM app.ai_execution_events WHERE run_id = '{run.id}'",
            ),
        ):
            with pytest.raises(DBAPIError) as mut_exc:
                with isolated.engine.begin() as conn:
                    conn.exec_driver_sql(stmt)
            assert _extract_pg_sqlstate(mut_exc.value) == "P0001"
            mut_msg = str(mut_exc.value).lower()
            assert "append-only" in mut_msg
            assert expected_table in mut_msg
            assert expected_op in mut_msg

        # Verify complete data preservation after all rejected mutation attempts
        with isolated.engine.connect() as conn:
            c_after_mut, d_after_mut = collect_phase65_table_fingerprints(conn)
        assert c_after_mut == c_before and d_after_mut == d_before

        # 3. FK and CHECK constraints reject bad rows
        with pytest.raises(IntegrityError):
            with isolated.engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO app.ai_execution_runs "
                        "(id, trace_id, actor_type, initiating_role, workflow_track, grievance_id, orchestration_version, policy_version) "
                        "VALUES (:id, 'trace-bad-fk-001', 'AI_SYSTEM', 'CITIZEN', 'INTAKE_DRAFT', :gid, 'v1', 'p1')"
                    ),
                    {"id": uuid.uuid4(), "gid": uuid.uuid4()},
                )
        with pytest.raises(IntegrityError):
            with isolated.engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO app.ai_execution_runs "
                        "(id, trace_id, actor_type, initiating_role, workflow_track, orchestration_version, policy_version) "
                        "VALUES (:id, 'trace-bad-actor-01', 'OFFICER', 'OFFICER', 'OFFICER_COPILOT', 'v1', 'p1')"
                    ),
                    {"id": uuid.uuid4()},
                )
        with pytest.raises(IntegrityError):
            with isolated.engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO app.ai_execution_events "
                        "(id, run_id, event_key, sequence_number, actor_type, agent_id, event_type, action, outcome, confidence) "
                        "VALUES (:id, :rid, 'evt:bad-conf', NULL, 'AI_SYSTEM', 'A01', 'AGENT_COMPLETED', 'intake_extract', 'OK', 1.5)"
                    ),
                    {"id": uuid.uuid4(), "rid": run.id},
                )
        with pytest.raises(DBAPIError) as bad_arr_exc:
            with isolated.engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO app.ai_execution_events "
                        "(id, run_id, event_key, sequence_number, actor_type, agent_id, event_type, action, outcome, evidence_summary_codes) "
                        "VALUES (:id, :rid, 'evt:bad-arr', NULL, 'AI_SYSTEM', 'A03', 'AGENT_COMPLETED', 'search', 'OK', ARRAY['contains spaces and PII!'])"
                    ),
                    {"id": uuid.uuid4(), "rid": run.id},
                )
        assert _extract_pg_sqlstate(bad_arr_exc.value) == "P0001"
        assert "evidence_summary_codes" in str(bad_arr_exc.value).lower()

        # Verify complete data preservation after all rejected constraint/trigger inserts too
        with isolated.engine.connect() as conn:
            c_final, d_final = collect_phase65_table_fingerprints(conn)
        assert c_final == c_before and d_final == d_before

        # 4. anon and authenticated have ZERO table or column privileges
        with isolated.engine.connect() as conn:
            for role in ("anon", "authenticated"):
                for tbl in ("app.ai_execution_runs", "app.ai_execution_events"):
                    for priv in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE"):
                        allowed = conn.execute(
                            text("SELECT pg_catalog.has_table_privilege(:r, :t, :p)"),
                            {"r": role, "t": tbl, "p": priv},
                        ).scalar_one()
                        assert allowed is False
    finally:
        cleanup_isolated_grievance_database(bootstrap, isolated)
        bootstrap.engine.dispose()


def test_pg_concurrent_event_sequencing_replay_protection_and_least_privileged_role() -> None:
    """Eight concurrent threads insert into the same run using least-privileged SELECT+INSERT role;
    verify strictly gapless sequence numbers, replay idempotency, and UPDATE/DELETE denial."""
    bootstrap = _require_disposable_bootstrap()
    isolated = provision_isolated_phase65_database(bootstrap)
    runtime_url = build_role_database_url(
        isolated.url,
        username=AI_AUDIT_RUNTIME_ROLE,
        password=AI_AUDIT_RUNTIME_PASSWORD,
    )
    rt_engine, rt_factory = _make_runtime_session_factory(runtime_url)
    try:
        audit_svc = AIAuditService(session_factory=rt_factory)
        run = audit_svc.start_run(
            trace_id="trace-pg-conc-001",
            initiating_role="OFFICER",
            workflow_track="OFFICER_COPILOT",
            logical_run_key="thread-pg-conc-001",
        )

        # Verify least-privileged role cannot UPDATE or DELETE even at privilege layer
        with pytest.raises(ProgrammingError):
            with rt_engine.begin() as conn:
                conn.execute(
                    text("DELETE FROM app.ai_execution_events WHERE run_id = :rid"),
                    {"rid": run.id},
                )

        # Concurrent insertion of 8 distinct events across 8 threads synchronized with a Barrier
        worker_count = 8
        barrier = threading.Barrier(worker_count)

        def _insert_worker(idx: int) -> int:
            barrier.wait(timeout=10.0)
            ev = audit_svc.record_agent_event(
                run_id=run.id,
                event_key=f"concurrent:step:{idx}",
                agent_id="A02",
                action="master_policy_gate",
                outcome="OK",
                event_type="POLICY_EVALUATED",
                policy_rule_codes=("R1_DEFAULT",),
                duration_ms=idx,
            )
            return ev.sequence_number

        with ThreadPoolExecutor(max_workers=worker_count) as pool:
            futs = [pool.submit(_insert_worker, i) for i in range(1, worker_count + 1)]
            assigned_seqs = [f.result() for f in futs]

        # Sequence 1 is RUN_STARTED; concurrent events must be strictly gapless 2..9!
        assert sorted(assigned_seqs) == list(range(2, worker_count + 2))

        # Replay of existing event_key must be idempotent without creating gaps or extra rows
        replayed = audit_svc.record_agent_event(
            run_id=run.id,
            event_key="concurrent:step:1",
            agent_id="A02",
            action="master_policy_gate",
            outcome="OK",
            event_type="POLICY_EVALUATED",
        )
        all_events = audit_svc.list_events(run.id)
        assert len(all_events) == 1 + worker_count
        assert [e.sequence_number for e in all_events] == list(range(1, worker_count + 2))
        assert replayed.event_key == "concurrent:step:1"
    finally:
        rt_engine.dispose()
        cleanup_isolated_grievance_database(bootstrap, isolated)
        bootstrap.engine.dispose()


def test_pg_postgres_saver_restart_resume_correlation_and_canary_exclusion() -> None:
    """End-to-end PG17 PostgresSaver interrupt -> simulated restart -> unauthorized denial isolation ->
    legitimate resume -> single logical audit run & zero PII canaries stored in PostgreSQL."""
    bootstrap = _require_disposable_bootstrap()
    isolated = provision_isolated_phase65_database(bootstrap)
    runtime_url = build_role_database_url(
        isolated.url,
        username=AI_AUDIT_RUNTIME_ROLE,
        password=AI_AUDIT_RUNTIME_PASSWORD,
    )
    rt_engine, rt_factory = _make_runtime_session_factory(runtime_url)
    master = CatalogPolicyMasterAdapter(load_catalog())
    obs = InMemoryObservabilityAdapter()
    pool1: ConnectionPool | None = None
    pool2: ConnectionPool | None = None
    try:
        # Process 1: Start intake with PII canaries, pause at confirmation interrupt
        pool1 = ConnectionPool(
            conninfo=_libpq_conninfo(runtime_url),
            min_size=1,
            max_size=2,
            configure=_configure_app_connection,
            kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
        )
        saver1 = PostgresSaver(pool1)
        verify_checkpoint_schema(saver1)
        audit_svc = AIAuditService(session_factory=rt_factory)
        orch1 = NyaySaathiOrchestrator(
            master_port=master,
            llm_client=_StubLLMClient(),
            retrieval_port=_StubRetrievalPort(),
            incident_port=_StubIncidentPort(),
            checkpointer=saver1,
            audit_service=audit_svc,
            observability=obs,
        )
        owner_scope = CallerScope(
            caller_id="citizen-pg-owner-01",
            role="CITIZEN",
            agent_id=AgentId.A01,
            trace_id="trace-pg-restart-01",
        )
        r1 = orch1.start_workflow(
            track=WorkflowTrack.INTAKE_DRAFT,
            caller_scope=owner_scope,
            raw_text=(
                f"{CANARY_NAME} {CANARY_EMAIL} {CANARY_PHONE} {CANARY_AADHAAR} "
                f"{CANARY_JWT} {CANARY_SIGNED_URL} {CANARY_COORDS} {CANARY_MARATHI} {CANARY_HINDI}"
            ),
            title="Water pipeline broken in Nanded",
            category_id_hint="C001",
            taluka_hint="Nanded",
            requires_confirmation=True,
        )
        assert r1.status == "AWAITING_CONFIRMATION"
        pool1.close()
        pool1 = None

        # Process 2 (simulated restart with brand-new pool, saver, orchestrator)
        pool2 = ConnectionPool(
            conninfo=_libpq_conninfo(runtime_url),
            min_size=1,
            max_size=2,
            configure=_configure_app_connection,
            kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
        )
        saver2 = PostgresSaver(pool2)
        orch2 = NyaySaathiOrchestrator(
            master_port=master,
            llm_client=None,
            retrieval_port=_StubRetrievalPort(),
            incident_port=_StubIncidentPort(),
            checkpointer=saver2,
            audit_service=audit_svc,
            observability=obs,
        )

        # Unauthorized caller attempt must fail and create an isolated denial run
        attacker_scope = CallerScope(
            caller_id="citizen-pg-attacker-99",
            role="CITIZEN",
            agent_id=AgentId.A01,
            trace_id="trace-pg-attack-99",
        )
        with pytest.raises(AuthorizationError):
            orch2.resume_confirmation(
                thread_id=r1.thread_id,
                caller_id="citizen-pg-attacker-99",
                confirmed=True,
                caller_scope=attacker_scope,
            )

        # Authorized owner resumes and confirms
        r2 = orch2.resume_confirmation(
            thread_id=r1.thread_id,
            caller_id="citizen-pg-owner-01",
            confirmed=True,
            caller_scope=owner_scope,
        )
        assert r2.status == "COMPLETED"
        assert r2.submission_ready is True
        assert r2.trace_id == r1.trace_id

        # Inspect PostgreSQL audit rows directly!
        with isolated.engine.connect() as conn:
            runs = conn.execute(
                text("SELECT id, trace_id, logical_run_key, workflow_track FROM app.ai_execution_runs ORDER BY started_at")
            ).all()
            assert len(runs) == 2  # owner run + isolated attacker denial run
            expected_logical_key = sanitize_logical_run_key(r1.thread_id)
            owner_row = next(row for row in runs if row.logical_run_key == expected_logical_key)
            assert owner_row.trace_id == "trace-pg-restart-01"

            owner_events = conn.execute(
                text(
                    "SELECT sequence_number, event_type, agent_id, action, outcome, reason_code, "
                    "policy_rule_codes, evidence_summary_codes, model_name, input_token_count, output_token_count "
                    "FROM app.ai_execution_events WHERE run_id = :rid ORDER BY sequence_number"
                ),
                {"rid": owner_row.id},
            ).all()
            seqs = [e.sequence_number for e in owner_events]
            assert seqs == list(range(1, len(owner_events) + 1))
            ev_types = [e.event_type for e in owner_events]
            assert "RUN_STARTED" in ev_types
            assert "RUN_PAUSED" in ev_types
            assert "RUN_RESUMED" in ev_types
            assert "CITIZEN_CONFIRMED" in ev_types
            assert "RUN_COMPLETED" in ev_types

            # Zero PII canaries anywhere in PostgreSQL audit tables!
            full_dump = str(runs) + str(owner_events)
            for canary in ALL_CANARIES:
                assert canary not in full_dump
    finally:
        if pool1 is not None:
            pool1.close()
        if pool2 is not None:
            pool2.close()
        rt_engine.dispose()
        cleanup_isolated_grievance_database(bootstrap, isolated)
        bootstrap.engine.dispose()


def test_pg_guarded_rollback_012_refuses_without_guard_and_refuses_populated_tables() -> None:
    bootstrap = _require_disposable_bootstrap()
    isolated = provision_isolated_phase65_database(bootstrap)
    try:
        # 1. Refuses without app.allow_ai_audit_rollback='true'
        with pytest.raises(Exception) as exc1:
            apply_rollback_012(isolated.engine, allow_rollback=False)
        assert "rollback blocked" in str(exc1.value).lower()

        # 2. Succeeds on empty tables WITH explicit guard, then cleanly re-applies Migration 012
        apply_rollback_012(isolated.engine, allow_rollback=True)
        with isolated.engine.connect() as conn:
            assert conn.execute(text("SELECT pg_catalog.to_regclass('app.ai_execution_runs')")).scalar_one() is None
            assert conn.execute(text("SELECT pg_catalog.to_regclass('app.ai_execution_events')")).scalar_one() is None
        apply_migration_012(isolated.engine)

        # 3. Refuses when populated EVEN WITH app.allow_ai_audit_rollback='true'
        session_factory = sessionmaker(bind=isolated.engine, autoflush=False, autocommit=False)
        AIAuditService(session_factory=session_factory).start_run(
            trace_id="trace-pg-rb-guard-01",
            initiating_role="CITIZEN",
            workflow_track="INTAKE_DRAFT",
        )
        with pytest.raises(Exception) as exc2:
            apply_rollback_012(isolated.engine, allow_rollback=True)
        assert "existing records" in str(exc2.value).lower()
    finally:
        cleanup_isolated_grievance_database(bootstrap, isolated)
        bootstrap.engine.dispose()
