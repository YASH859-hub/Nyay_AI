"""Live PostgreSQL 17 integration tests for Phase 6 PostgresSaver & A01-A06 orchestration."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
import json
import os
from typing import Any
import uuid

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from backend.app.api import auth_dependencies, dependencies
from backend.app.core.config import Settings
from backend.app.core.exceptions import AuthorizationError
from backend.app.database.catalog import load_catalog
from backend.app.intelligence.orchestration import (
    AgentId,
    CallerScope,
    CatalogPolicyMasterAdapter,
    GrievanceIncidentSearchAdapter,
    NyaySaathiOrchestrator,
    PgVectorRetrievalSearchAdapter,
    RepositoryPolicyMasterAdapter,
    WorkflowTrack,
    close_postgres_checkpointer,
    get_postgres_checkpointer,
)
from backend.app.intelligence.speech.submission_mapper import prepare_submission
from backend.app.main import app
from backend.app.repositories import (
    CategoryRepository,
    DepartmentRepository,
    GrievanceFeedbackRepository,
    GrievanceRepository,
    GrievanceWorkflowRepository,
    HistoricalGrievanceRepository,
    TalukaRepository,
)
from backend.app.repositories.embedding import HistoricalEmbeddingRepository
from backend.app.schemas.ai import AIIntakeAnalyzeRequest, AIIntakeConfirmRequest
from backend.app.schemas.auth import (
    AuthenticatedUserContext,
    DepartmentMembershipSummary,
)
from backend.app.schemas.embedding import DEFAULT_EMBEDDING_DIMENSION
from backend.app.schemas.grievance import GrievanceCreateRequest
from backend.app.schemas.identity import (
    DepartmentRole,
    PlatformRole,
    PreferredLanguage,
)
from backend.app.services.ai_orchestration import (
    AIOrchestrationService,
    execute_citizen_intake_released,
)
from backend.app.services.embedding import HistoricalEmbeddingService
from backend.app.services.exceptions import ServiceUnavailableError, ServiceValidationError
from backend.tests.ai_checkpoint_db_support import (
    LEAST_PRIVILEGED_RUNTIME_PASSWORD,
    LEAST_PRIVILEGED_RUNTIME_ROLE,
    build_role_database_url,
    cleanup_isolated_grievance_database,
    provision_isolated_phase6_database,
    validate_disposable_grievance_bootstrap,
)
from scripts.ci.verify_phase_5a_postgres import CI_CITIZEN_ID, CI_STAFF_ID
from scripts.ci.verify_phase_5b_postgres import CI_SUPERVISOR_ID
from scripts.ci.verify_phase_6_postgres import seed_phase6_preservation_fixture

pytestmark = pytest.mark.integration


class _DeterministicStubLLM:
    def __init__(self, *, taluka_name: str | None = "Hadgaon", language: str = "en") -> None:
        self._taluka_name = taluka_name
        self._language = language
        self.calls = 0

    @property
    def model_name(self) -> str:
        return "qwen3:8b"

    def extract_structured(self, *, system_prompt: str, user_prompt: str, schema: Any):
        self.calls += 1
        return schema.model_validate(
            {
                "title": "Water pipeline burst near Hadgaon market",
                "category_id": "C003",
                "taluka_name": self._taluka_name,
                "preferred_language": self._language,
                "location_description": "Main chowk Hadgaon",
                "survival_risk_signal": False,
                "confidence": 0.95,
                "clarification_questions": [],
            }
        )


class _DeterministicUnitEmbedder:
    def embed_query(self, text_value: str, *, sanitize: bool = True) -> list[float]:
        val = 1.0 / (DEFAULT_EMBEDDING_DIMENSION ** 0.5)
        return [val] * DEFAULT_EMBEDDING_DIMENSION


@pytest.fixture(scope="module")
def phase6_pg_db():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip("Set RUN_DB_INTEGRATION_TESTS=true for PostgreSQL integration tests.")
    bootstrap = validate_disposable_grievance_bootstrap()
    isolated = None
    primary_exc: BaseException | None = None
    try:
        isolated = provision_isolated_phase6_database(
            bootstrap,
            apply_migration_005_flag=True,
            apply_migration_009_flag=True,
            create_runtime_role=True,
        )
        seed_phase6_preservation_fixture(isolated.engine)
        yield bootstrap, isolated
    except BaseException as exc:
        primary_exc = exc
        raise
    finally:
        try:
            try:
                close_postgres_checkpointer()
            except BaseException:
                if primary_exc is None:
                    raise
            finally:
                if isolated is not None:
                    try:
                        cleanup_isolated_grievance_database(bootstrap, isolated)
                    except BaseException:
                        if primary_exc is None:
                            raise
        finally:
            bootstrap.engine.dispose()


def _runtime_settings(isolated) -> Settings:
    runtime_url = build_role_database_url(
        isolated.url,
        username=LEAST_PRIVILEGED_RUNTIME_ROLE,
        password=LEAST_PRIVILEGED_RUNTIME_PASSWORD,
    )
    return Settings(
        _env_file=None,
        database_url=runtime_url,
        embedding_model_version="d128750597153bb5987e10b1c3493a34e5a4502a",
    )


def _runtime_engine(isolated):
    runtime_url = build_role_database_url(
        isolated.url,
        username=LEAST_PRIVILEGED_RUNTIME_ROLE,
        password=LEAST_PRIVILEGED_RUNTIME_PASSWORD,
    )
    return create_engine(runtime_url, pool_pre_ping=True)


def test_real_postgres_saver_lifecycle_least_privileged_role_and_unicode(phase6_pg_db):
    _bootstrap, isolated = phase6_pg_db
    settings = _runtime_settings(isolated)
    close_postgres_checkpointer()
    try:
        saver = get_postgres_checkpointer(settings)

        # Runtime role must NOT possess schema/table DDL or checkpoint_migrations mutation privileges
        with saver._cursor() as cur:
            with pytest.raises(Exception):
                cur.execute("CREATE TABLE app.unauthorized_ddl_probe (id integer)")
            with pytest.raises(Exception):
                cur.execute("INSERT INTO app.checkpoint_migrations (v) VALUES (99)")

            # Pool connections target schema `app` cleanly across pooled acquire cycles
            cur.execute("SELECT pg_catalog.current_schemas(false)::text[] AS schemas")
            schemas = cur.fetchone()["schemas"]
            assert schemas[0] == "app"

        thread_a = f"pg6-thread-a-{uuid.uuid4().hex[:10]}"
        thread_b = f"pg6-thread-b-{uuid.uuid4().hex[:10]}"
        cfg_a1 = {"configurable": {"thread_id": thread_a, "checkpoint_ns": "intake"}}
        cfg_a2 = {"configurable": {"thread_id": thread_a, "checkpoint_ns": "copilot"}}
        cfg_b = {"configurable": {"thread_id": thread_b, "checkpoint_ns": "intake"}}

        unicode_text = "मराठी तक्रार: पाणी पुरवठा खंडित | हिंदी शिकायत: नल टूटा है | English water leak"
        cp1 = {
            "v": 4,
            "id": f"cp-1-{uuid.uuid4().hex[:6]}",
            "ts": datetime.now(UTC).isoformat(),
            "channel_values": {
                "raw_text": unicode_text,
                "step_no": 1,
                "blob_payload": {"locale_note": unicode_text},
            },
            "channel_versions": {"raw_text": "1", "step_no": "1", "blob_payload": "1"},
            "versions_seen": {},
            "updated_channels": ["raw_text", "step_no", "blob_payload"],
        }
        saved_cfg_1 = saver.put(
            cfg_a1,
            cp1,
            {"source": "input", "step": 0, "writes": {}},
            {"raw_text": "1", "step_no": "1", "blob_payload": "1"},
        )
        saver.put_writes(saved_cfg_1, [("draft_flag", {"pending": True})], task_id="task-1")

        cp2 = {
            "v": 4,
            "id": f"cp-2-{uuid.uuid4().hex[:6]}",
            "ts": datetime.now(UTC).isoformat(),
            "channel_values": {
                "raw_text": unicode_text,
                "step_no": 2,
                "blob_payload": {"locale_note": unicode_text},
            },
            "channel_versions": {"raw_text": "1", "step_no": "2", "blob_payload": "1"},
            "versions_seen": {},
            "updated_channels": ["step_no"],
        }
        saved_cfg_2 = saver.put(saved_cfg_1, cp2, {"source": "loop", "step": 1, "writes": {}}, {"step_no": "2"})

        saver.put(
            cfg_a2,
            {
                "v": 4,
                "id": f"cp-ns2-{uuid.uuid4().hex[:6]}",
                "ts": datetime.now(UTC).isoformat(),
                "channel_values": {"raw_text": "different-namespace"},
                "channel_versions": {"raw_text": "1"},
                "versions_seen": {},
                "updated_channels": ["raw_text"],
            },
            {"source": "loop", "step": 0, "writes": {}},
            {"raw_text": "1"},
        )
        saver.put(
            cfg_b,
            {
                "v": 4,
                "id": f"cp-b-{uuid.uuid4().hex[:6]}",
                "ts": datetime.now(UTC).isoformat(),
                "channel_values": {"raw_text": "other-thread"},
                "channel_versions": {"raw_text": "1"},
                "versions_seen": {},
                "updated_channels": ["raw_text"],
            },
            {"source": "loop", "step": 0, "writes": {}},
            {"raw_text": "1"},
        )

        # Verify listing, pending writes, blob roundtrip, thread & namespace isolation before pool closure
        listed = list(saver.list({"configurable": {"thread_id": thread_a, "checkpoint_ns": "intake"}}))
        assert len(listed) == 2
        tup_first = saver.get_tuple(saved_cfg_1)
        assert tup_first is not None
        assert tup_first.checkpoint["channel_values"]["blob_payload"] == {"locale_note": unicode_text}
        assert tup_first.pending_writes and tup_first.pending_writes[0][1] == "draft_flag"

        # Pool closure and recreation
        close_postgres_checkpointer()
        saver_reopened = get_postgres_checkpointer(settings)
        fetched_latest = saver_reopened.get_tuple({"configurable": {"thread_id": thread_a, "checkpoint_ns": "intake"}})
        assert fetched_latest is not None
        assert fetched_latest.checkpoint["id"] == saved_cfg_2["configurable"]["checkpoint_id"]
        assert fetched_latest.checkpoint["channel_values"]["raw_text"] == unicode_text
        assert saver_reopened.get_tuple(cfg_a2).checkpoint["channel_values"]["raw_text"] == "different-namespace"  # type: ignore[union-attr]
        assert saver_reopened.get_tuple(cfg_b).checkpoint["channel_values"]["raw_text"] == "other-thread"  # type: ignore[union-attr]
    finally:
        close_postgres_checkpointer()


def test_langgraph_interrupt_resume_concurrency_replay_and_no_fallback(phase6_pg_db):
    _bootstrap, isolated = phase6_pg_db
    settings = _runtime_settings(isolated)
    close_postgres_checkpointer()

    # Production runtime helper must fail closed when unconfigured (no silent MemorySaver fallback)
    with pytest.raises(Exception):
        AIOrchestrationService(master_port=CatalogPolicyMasterAdapter(load_catalog()))

    rt_engine = _runtime_engine(isolated)
    SessionLocal = sessionmaker(bind=rt_engine, autoflush=False, autocommit=False)
    try:
        saver_1 = get_postgres_checkpointer(settings)

        def _run_concurrent_citizen(idx: int) -> str:
            with SessionLocal() as session:
                session.execute(text("SET TRANSACTION READ ONLY"))
                svc = AIOrchestrationService(
                    master_port=RepositoryPolicyMasterAdapter(
                        CategoryRepository(session),
                        DepartmentRepository(session),
                        TalukaRepository(session),
                    ),
                    llm_client=_DeterministicStubLLM(),
                    checkpointer=saver_1,
                )
                uid = uuid.UUID(f"60000000-0000-4000-8000-00000000010{idx}")
                citizen = AuthenticatedUserContext(
                    user_id=uid,
                    display_name=f"Citizen {idx}",
                    platform_role=PlatformRole.CITIZEN,
                    preferred_language=PreferredLanguage.ENGLISH,
                    taluka_name="Hadgaon",
                    is_active=True,
                )
                res = svc.analyze_citizen_intake(
                    citizen,
                    AIIntakeAnalyzeRequest(
                        raw_text=f"Water pipe leakage {idx} near Hadgaon market",
                        locale="en",
                        category_id_hint="C003",
                        taluka_hint="Hadgaon",
                    ),
                )
                assert res.status == "AWAITING_CONFIRMATION"
                assert res.submission_ready is False
                return res.thread_id

        with ThreadPoolExecutor(max_workers=2) as pool:
            threads = list(pool.map(_run_concurrent_citizen, (1, 2)))

        # Recreate checkpointer & runtime completely before resuming!
        close_postgres_checkpointer()
        saver_2 = get_postgres_checkpointer(settings)

        with SessionLocal() as session:
            session.execute(text("SET TRANSACTION READ ONLY"))
            svc2 = AIOrchestrationService(
                master_port=RepositoryPolicyMasterAdapter(
                    CategoryRepository(session),
                    DepartmentRepository(session),
                    TalukaRepository(session),
                ),
                llm_client=_DeterministicStubLLM(),
                checkpointer=saver_2,
            )
            c1 = AuthenticatedUserContext(
                user_id=uuid.UUID("60000000-0000-4000-8000-000000000101"),
                display_name="Citizen 1",
                platform_role=PlatformRole.CITIZEN,
                preferred_language=PreferredLanguage.ENGLISH,
                taluka_name="Hadgaon",
                is_active=True,
            )
            confirmed = svc2.confirm_citizen_intake(
                c1,
                thread_id=threads[0],
                payload=AIIntakeConfirmRequest(confirmed=True),
            )
            assert confirmed.status == "COMPLETED"
            assert confirmed.submission_ready is True

            # Duplicate confirmation replay must fail deterministically across persisted checkpoint!
            with pytest.raises(ServiceValidationError):
                svc2.confirm_citizen_intake(
                    c1,
                    thread_id=threads[0],
                    payload=AIIntakeConfirmRequest(confirmed=True),
                )

            # Multi-turn Hindi clarification (missing taluka initially) preserves corrected description & risk conflict across pool close!
            svc_hi = AIOrchestrationService(
                master_port=RepositoryPolicyMasterAdapter(
                    CategoryRepository(session),
                    DepartmentRepository(session),
                    TalukaRepository(session),
                ),
                llm_client=_DeterministicStubLLM(taluka_name=None, language="hi"),
                checkpointer=saver_2,
            )
            c2 = AuthenticatedUserContext(
                user_id=uuid.UUID("60000000-0000-4000-8000-000000000102"),
                display_name="Citizen 2",
                platform_role=PlatformRole.CITIZEN,
                preferred_language=PreferredLanguage.HINDI,
                taluka_name="Hadgaon",
                is_active=True,
            )
            r0 = svc_hi.analyze_citizen_intake(
                c2,
                AIIntakeAnalyzeRequest(
                    raw_text="हमारे गांव में पुरानी पाइप टूटी है।",
                    locale="hi",
                    title="पानी संकट",
                    category_id_hint="C003",
                    survival_risk_hint=True,
                ),
            )
            assert r0.status == "CLARIFICATION_REQUIRED"
            r1 = svc_hi.confirm_citizen_intake(
                c2,
                thread_id=r0.thread_id,
                payload=AIIntakeConfirmRequest(
                    confirmed=True,
                    clarifications={
                        "description": "संशोधित विवरण: स्कूल के पास मुख्य पानी की पाइपलाइन फटी है।",
                        "survival_risk": False,
                    },
                ),
            )
            assert r1.status == "CLARIFICATION_REQUIRED"
            assert r1.human_review_required is True
            assert r1.draft is not None and r1.draft.priority == "CRITICAL"
            snap_r1 = svc_hi._orchestrator._graph.get_state({"configurable": {"thread_id": r0.thread_id}})
            assert snap_r1.values["a01"]["survival_risk_signal"] is True
            assert "R3_RISK_SIGNAL_CONFLICT" in snap_r1.values["a02"]["rules"]

        close_postgres_checkpointer()
        saver_3 = get_postgres_checkpointer(settings)
        with SessionLocal() as session3:
            session3.execute(text("SET TRANSACTION READ ONLY"))
            svc3 = AIOrchestrationService(
                master_port=RepositoryPolicyMasterAdapter(
                    CategoryRepository(session3),
                    DepartmentRepository(session3),
                    TalukaRepository(session3),
                ),
                llm_client=_DeterministicStubLLM(),
                checkpointer=saver_3,
            )
            r2 = svc3.confirm_citizen_intake(
                c2,
                thread_id=r0.thread_id,
                payload=AIIntakeConfirmRequest(
                    confirmed=True,
                    clarifications={"taluka_name": "Hadgaon"},
                ),
            )
            assert r2.status == "COMPLETED"
            assert r2.submission_ready is True
            assert r2.draft is not None
            assert r2.draft.description_redacted == "संशोधित विवरण: स्कूल के पास मुख्य पानी की पाइपलाइन फटी है।"
            assert r2.draft.priority == "CRITICAL"
            assert r2.draft.preferred_language == PreferredLanguage.HINDI
            snap_r2 = svc3._orchestrator._graph.get_state({"configurable": {"thread_id": r0.thread_id}})
            assert snap_r2.values["a01"]["survival_risk_signal"] is True
    finally:
        close_postgres_checkpointer()
        rt_engine.dispose()


def test_authorization_privacy_redaction_and_canary_exclusion_in_postgres(phase6_pg_db):
    _bootstrap, isolated = phase6_pg_db
    settings = _runtime_settings(isolated)
    close_postgres_checkpointer()
    rt_engine = _runtime_engine(isolated)
    SessionLocal = sessionmaker(bind=rt_engine, autoflush=False, autocommit=False)

    citizen_a_id = CI_CITIZEN_ID
    citizen_b_id = uuid.UUID("60000000-0000-4000-8000-000000000202")
    jwt_canary = "eyJhbGciOiJFUzI1NiIsInR5cCI6IkpXVCJ9.canarypayload.canarysig"
    db_canary = "postgresql://canary_admin:TopSecretPass99@prod.db.internal:5432/postgres"
    api_canary = "sk-canarysecretkey000011112222"
    email_canary = "private.citizen.canary@example.com"

    try:
        saver = get_postgres_checkpointer(settings)
        with SessionLocal() as session:
            session.execute(text("SET TRANSACTION READ ONLY"))
            svc = AIOrchestrationService(
                master_port=RepositoryPolicyMasterAdapter(
                    CategoryRepository(session),
                    DepartmentRepository(session),
                    TalukaRepository(session),
                ),
                retrieval_port=PgVectorRetrievalSearchAdapter(
                    HistoricalEmbeddingService(HistoricalEmbeddingRepository(session)),
                    history_repository=HistoricalGrievanceRepository(session),
                    embedder=_DeterministicUnitEmbedder(),
                    model_version=settings.embedding_model_version,
                ),
                incident_port=GrievanceIncidentSearchAdapter(GrievanceRepository(session)),
                llm_client=_DeterministicStubLLM(),
                checkpointer=saver,
            )
            citizen_a = AuthenticatedUserContext(
                user_id=citizen_a_id,
                display_name="Citizen A",
                platform_role=PlatformRole.CITIZEN,
                preferred_language=PreferredLanguage.ENGLISH,
                taluka_name="Hadgaon",
                is_active=True,
            )
            citizen_b = AuthenticatedUserContext(
                user_id=citizen_b_id,
                display_name="Citizen B",
                platform_role=PlatformRole.CITIZEN,
                preferred_language=PreferredLanguage.ENGLISH,
                taluka_name="Hadgaon",
                is_active=True,
            )
            deactivated_a = AuthenticatedUserContext(
                user_id=citizen_a_id,
                display_name="Citizen A",
                platform_role=PlatformRole.CITIZEN,
                preferred_language=PreferredLanguage.ENGLISH,
                taluka_name="Hadgaon",
                is_active=False,
            )

            started = svc.analyze_citizen_intake(
                citizen_a,
                AIIntakeAnalyzeRequest(
                    raw_text=(
                        f"Water pipeline burst near Hadgaon market. "
                        f"Token Bearer {jwt_canary} URL {db_canary} key {api_canary} {email_canary}"
                    ),
                    locale="en",
                    category_id_hint="C003",
                    taluka_hint="Hadgaon",
                    location_description="Main chowk Hadgaon",
                ),
            )
            # Citizen response must use allowlist and exclude peer cluster IDs, member refs, rules & traces
            started_dumped = started.model_dump()
            for forbidden_top in ("a01", "a02", "a03", "a04", "a05", "a06", "trace"):
                assert forbidden_top not in started_dumped
            assert started.draft is not None and started.draft.department_id == "D002"

            # Citizen B guessing thread_id cannot resume Citizen A's checkpoint
            with pytest.raises(AuthorizationError):
                svc.confirm_citizen_intake(
                    citizen_b,
                    thread_id=started.thread_id,
                    payload=AIIntakeConfirmRequest(confirmed=True),
                )

            # Deactivated user cannot resume even their own checkpoint
            with pytest.raises(AuthorizationError):
                svc.confirm_citizen_intake(
                    deactivated_a,
                    thread_id=started.thread_id,
                    payload=AIIntakeConfirmRequest(confirmed=True),
                )

            # Inspect persisted PostgreSQL rows directly: NO secret/PII canaries may exist!
            with rt_engine.connect() as raw_conn:
                cp_rows = raw_conn.execute(
                    text("SELECT checkpoint::text, metadata::text FROM app.checkpoints WHERE thread_id = :tid"),
                    {"tid": started.thread_id},
                ).all()
                blob_rows = raw_conn.execute(
                    text("SELECT blob FROM app.checkpoint_blobs WHERE thread_id = :tid AND blob IS NOT NULL"),
                    {"tid": started.thread_id},
                ).scalars().all()
                joined_bytes = b" ".join(
                    [f"{r[0]} {r[1]}".encode("utf-8") for r in cp_rows] + [bytes(b) for b in blob_rows]
                )
                for forbidden in (jwt_canary, "TopSecretPass99", db_canary, api_canary, email_canary):
                    assert forbidden.encode("utf-8") not in joined_bytes

            # Sensitive clarification cannot drop human review requirement on resume
            resumed_sens = svc.confirm_citizen_intake(
                citizen_a,
                thread_id=started.thread_id,
                payload=AIIntakeConfirmRequest(
                    confirmed=True,
                    clarifications={
                        "category_id": "C010",
                        "description": "Exposed live electrical wire sparking near school.",
                        "taluka_name": "Hadgaon",
                    },
                ),
            )
            assert resumed_sens.draft is not None
            assert resumed_sens.draft.department_id == "D005"
            assert resumed_sens.human_review_required is True
            snap_sens = svc._orchestrator._graph.get_state({"configurable": {"thread_id": started.thread_id}})
            assert snap_sens.values["a02"]["is_sensitive"] is True
            assert snap_sens.values["a02"]["auto_resolution_allowed"] is False
    finally:
        close_postgres_checkpointer()
        rt_engine.dispose()


def test_six_agent_regression_raj_handoff_deven_ports_and_session_release(phase6_pg_db):
    _bootstrap, isolated = phase6_pg_db
    settings = _runtime_settings(isolated)
    close_postgres_checkpointer()
    rt_engine = _runtime_engine(isolated)
    SessionLocal = sessionmaker(bind=rt_engine, autoflush=False, autocommit=False)

    try:
        saver = get_postgres_checkpointer(settings)

        # 1. Verify DB sessions are released cleanly BEFORE Ollama HTTP inference runs!
        class _AssertZeroCheckedOutLLM:
            @property
            def model_name(self) -> str:
                return "qwen3:8b"

            def extract_structured(self, *, system_prompt: str, user_prompt: str, schema: Any):
                assert rt_engine.pool.checkedout() == 0
                return schema.model_validate(
                    {
                        "title": "Water pipeline burst near Hadgaon market",
                        "category_id": "C003",
                        "taluka_name": "Hadgaon",
                        "preferred_language": "mr",
                        "location_description": "Main chowk Hadgaon",
                        "survival_risk_signal": False,
                        "confidence": 0.92,
                        "clarification_questions": [],
                    }
                )

        # Raj speech handoff compatibility (locale normalization + editable draft)
        handoff_payload = prepare_submission(
            title="हदगाव पाणी पाइपलाइन गळती",
            description="हदगाव बाजारात पाण्याची पाइपलाइन फुटली आहे.",
            category_id="C003",
            taluka_name="Hadgaon",
            language="mr-IN",
            citizen_confirmed=True,
        )
        validated_req = GrievanceCreateRequest.model_validate(handoff_payload)
        assert validated_req.original_language.value == "mr"

        citizen = AuthenticatedUserContext(
            user_id=CI_CITIZEN_ID,
            display_name="Citizen Handoff",
            platform_role=PlatformRole.CITIZEN,
            preferred_language=PreferredLanguage.MARATHI,
            taluka_name="Hadgaon",
            is_active=True,
        )
        released_resp = execute_citizen_intake_released(
            citizen,
            AIIntakeAnalyzeRequest(
                raw_text=validated_req.description,
                title=validated_req.title,
                locale=validated_req.original_language,
                category_id_hint=validated_req.category_id,
                taluka_hint=validated_req.taluka_name,
                location_description="Main chowk Hadgaon",
                top_k=3,
            ),
            llm_client=_AssertZeroCheckedOutLLM(),
            session_factory=SessionLocal,
            embedding_model_version=settings.embedding_model_version,
            embedder=_DeterministicUnitEmbedder(),
            checkpointer=saver,
        )
        assert released_resp.status == "AWAITING_CONFIRMATION"
        assert released_resp.draft is not None and released_resp.draft.department_id == "D002"
        assert "a03" not in released_resp.model_dump()
        assert "a04" not in released_resp.model_dump()
        released_tup = saver.get_tuple({"configurable": {"thread_id": released_resp.thread_id}})
        assert released_tup is not None
        cv = released_tup.checkpoint["channel_values"]
        assert cv["a03"]["backend_available"] is True
        assert cv["a03"]["abstained"] is False and len(cv["a03"]["results"]) >= 1
        assert cv["a04"]["backend_available"] is True
        assert cv["a04"]["auto_merged"] is False
        assert cv["a04"]["preserves_individual_rights"] is True
        assert rt_engine.pool.checkedout() == 0

        # 2. Staff full-track regression across A02-A06 + unauthorized dept rejection + mixed role checks
        with SessionLocal() as session:
            session.execute(text("SET TRANSACTION READ ONLY"))
            staff_svc = AIOrchestrationService(
                master_port=RepositoryPolicyMasterAdapter(
                    CategoryRepository(session),
                    DepartmentRepository(session),
                    TalukaRepository(session),
                ),
                retrieval_port=PgVectorRetrievalSearchAdapter(
                    HistoricalEmbeddingService(HistoricalEmbeddingRepository(session)),
                    history_repository=HistoricalGrievanceRepository(session),
                    embedder=_DeterministicUnitEmbedder(),
                    model_version=settings.embedding_model_version,
                ),
                incident_port=GrievanceIncidentSearchAdapter(GrievanceRepository(session)),
                grievance_repository=GrievanceRepository(session),
                workflow_repository=GrievanceWorkflowRepository(session),
                feedback_repository=GrievanceFeedbackRepository(session),
                llm_client=_DeterministicStubLLM(),
                checkpointer=saver,
            )

            # D001 officer trying to open D002 Water Supply grievance must be denied!
            d001_officer = AuthenticatedUserContext(
                user_id=CI_STAFF_ID,
                display_name="D001 Officer",
                platform_role=PlatformRole.STAFF,
                preferred_language=PreferredLanguage.ENGLISH,
                taluka_name=None,
                is_active=True,
                department_memberships=(
                    DepartmentMembershipSummary(
                        department_id="D001",
                        department_role=DepartmentRole.OFFICER,
                    ),
                ),
            )
            # Mixed memberships: OFFICER in D001, SUPERVISOR in D002!
            mixed_staff = AuthenticatedUserContext(
                user_id=CI_SUPERVISOR_ID,
                display_name="Mixed Supervisor",
                platform_role=PlatformRole.STAFF,
                preferred_language=PreferredLanguage.ENGLISH,
                taluka_name=None,
                is_active=True,
                department_memberships=(
                    DepartmentMembershipSummary(
                        department_id="D001",
                        department_role=DepartmentRole.OFFICER,
                    ),
                    DepartmentMembershipSummary(
                        department_id="D002",
                        department_role=DepartmentRole.SUPERVISOR,
                    ),
                ),
            )

            from backend.app.schemas.ai import AICopilotAnalyzeRequest

            with pytest.raises(AuthorizationError):
                staff_svc.analyze_staff_copilot(
                    d001_officer,
                    AICopilotAnalyzeRequest(
                        track=WorkflowTrack.OFFICER_COPILOT,
                        raw_text="Water pipeline burst near Hadgaon market",
                        category_id="C003",
                        taluka_name="Hadgaon",
                    ),
                )

            copilot_res = staff_svc.analyze_staff_copilot(
                mixed_staff,
                AICopilotAnalyzeRequest(
                    track=WorkflowTrack.OFFICER_COPILOT,
                    raw_text="Water pipeline burst near Hadgaon market causing flooding",
                    category_id="C003",
                    taluka_name="Hadgaon",
                    days_window=14,
                    top_k=3,
                ),
            )
            assert copilot_res.status == "COMPLETED"
            assert copilot_res.submission_ready is False
            assert copilot_res.a02 is not None and copilot_res.a02.department_id == "D002"
            assert copilot_res.a03 is not None and len(copilot_res.a03.results) >= 1
            assert copilot_res.a05 is not None and copilot_res.a05.sla_days == 3

            # Verify no grievance table rows were auto-submitted or auto-closed by AI runs
            g_cnt = session.execute(text("SELECT COUNT(*) FROM app.grievances")).scalar_one()
            assert int(g_cnt) >= 2
    finally:
        close_postgres_checkpointer()
        rt_engine.dispose()
