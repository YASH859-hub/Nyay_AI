"""Live PostgreSQL 17 integration tests for Phase 6.1 hardening fixes."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
import os
from typing import Any
import uuid

from fastapi.testclient import TestClient
from pydantic import SecretStr
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from backend.app.api import auth_dependencies, dependencies
from backend.app.core.config import Settings
from backend.app.core.exceptions import AuthorizationError
from backend.app.database.connection import normalize_database_url
from backend.app.intelligence.llm import DisabledLLMClient
from backend.app.intelligence.orchestration import (
    CatalogPolicyMasterAdapter,
    GrievanceIncidentSearchAdapter,
    NyaySaathiOrchestrator,
    PgVectorRetrievalSearchAdapter,
    RepositoryPolicyMasterAdapter,
    WorkflowTrack,
    close_postgres_checkpointer,
    get_postgres_checkpointer,
)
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
from backend.app.schemas.ai import (
    AIConfirmationClarifications,
    AICopilotAnalyzeRequest,
    AIIntakeAnalyzeRequest,
    AIIntakeConfirmRequest,
)
from backend.app.schemas.auth import AuthenticatedUserContext, DepartmentMembershipSummary
from backend.app.schemas.embedding import DEFAULT_EMBEDDING_DIMENSION
from backend.app.schemas.identity import DepartmentRole, PlatformRole, PreferredLanguage
from backend.app.services.ai_orchestration import AIOrchestrationService, execute_citizen_intake_released
from backend.app.services.embedding import HistoricalEmbeddingService
from backend.tests.ai_checkpoint_db_support import (
    LEAST_PRIVILEGED_RUNTIME_PASSWORD,
    LEAST_PRIVILEGED_RUNTIME_ROLE,
    build_role_database_url,
    cleanup_isolated_grievance_database,
    provision_isolated_phase6_database,
    validate_disposable_grievance_bootstrap,
)
from scripts.ci.verify_phase_5a_postgres import CI_CITIZEN_ID
from scripts.ci.verify_phase_6_postgres import CI_PHASE6_ACTIVE_GRV_1, seed_phase6_preservation_fixture

pytestmark = pytest.mark.integration

PII_SECRET_CANARIES = (
    "pg.citizen.canary@example.org",
    "9876501234",
    "1234 5678 9012",
    "ABCDE1234F",
    "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJwZyJ9.sigPgCanary",
    "Bearer pgCanaryBearerToken123456",
    "postgresql://pguser:PgSecretPass99@localhost:5432/nyay",
    "sk-pgCanarySecretKey123456",
    "password=PgCanaryPassword99",
)


class _UnitEmbedder:
    def embed_query(self, text_value: str, *, sanitize: bool = True) -> list[float]:
        val = 1.0 / (DEFAULT_EMBEDDING_DIMENSION ** 0.5)
        return [val] * DEFAULT_EMBEDDING_DIMENSION


class _SpyLLM:
    def __init__(self, payload: dict[str, Any], pool_tracker: list[int] | None = None, engine: Any = None) -> None:
        self._payload = payload
        self._pool_tracker = pool_tracker
        self._engine = engine

    @property
    def model_name(self) -> str:
        return "qwen3:8b"

    def extract_structured(self, *, system_prompt: str, user_prompt: str, schema: Any):
        if self._pool_tracker is not None and self._engine is not None:
            self._pool_tracker.append(self._engine.pool.checkedout())
        return schema.model_validate(self._payload)


@pytest.fixture(scope="module")
def phase6_1_pg_db():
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
    return Settings(
        _env_file=None,
        database_url=build_role_database_url(
            isolated.url,
            username=LEAST_PRIVILEGED_RUNTIME_ROLE,
            password=LEAST_PRIVILEGED_RUNTIME_PASSWORD,
        ),
        embedding_model_version="d128750597153bb5987e10b1c3493a34e5a4502a",
    )


def _runtime_engine(rt_settings: Settings):
    if rt_settings.database_url is None:
        raise RuntimeError("Runtime database_url is required")
    return create_engine(normalize_database_url(rt_settings.database_url), pool_pre_ping=True)


def _assert_no_canary_in_pg_checkpoint(isolated, checkpointer, thread_id: str) -> None:
    """Inspect raw PG17 tables AND deserialized PostgresSaver blobs/writes/tuple state for canaries."""
    with isolated.engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT c.checkpoint::text AS cp, c.metadata::text AS md "
                "FROM app.checkpoints AS c WHERE c.thread_id = :tid"
            ),
            {"tid": thread_id},
        ).mappings().all()
        blobs = conn.execute(
            text(
                "SELECT b.type AS codec, b.blob AS raw_blob, "
                "pg_catalog.encode(b.blob, 'escape') AS blob_txt "
                "FROM app.checkpoint_blobs AS b WHERE b.thread_id = :tid"
            ),
            {"tid": thread_id},
        ).mappings().all()
        writes = conn.execute(
            text(
                "SELECT w.type AS codec, w.blob AS raw_blob, "
                "pg_catalog.encode(w.blob, 'escape') AS write_txt "
                "FROM app.checkpoint_writes AS w WHERE w.thread_id = :tid"
            ),
            {"tid": thread_id},
        ).mappings().all()

    decoded_chunks: list[str] = []
    for row in blobs:
        decoded_chunks.append(str(row["blob_txt"]))
        if row["codec"] and row["raw_blob"] is not None:
            decoded_val = checkpointer.serde.loads_typed((str(row["codec"]), bytes(row["raw_blob"])))
            decoded_chunks.append(json.dumps(decoded_val, default=str, ensure_ascii=False))
    for row in writes:
        decoded_chunks.append(str(row["write_txt"]))
        if row["codec"] and row["raw_blob"] is not None:
            decoded_val = checkpointer.serde.loads_typed((str(row["codec"]), bytes(row["raw_blob"])))
            decoded_chunks.append(json.dumps(decoded_val, default=str, ensure_ascii=False))
    for row in rows:
        decoded_chunks.append(str(row["cp"]) + str(row["md"]))

    tup = checkpointer.get_tuple({"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}})
    assert tup is not None
    decoded_chunks.append(json.dumps(tup.checkpoint, default=str, ensure_ascii=False))
    decoded_chunks.append(json.dumps(tup.metadata, default=str, ensure_ascii=False))

    combined = "\n".join(decoded_chunks)
    for canary in PII_SECRET_CANARIES:
        assert canary not in combined, f"Canary {canary!r} persisted into PG17 checkpoint!"
    assert "नांदेड" in combined or "Nanded" in combined


def _delete_threads(engine, thread_ids: list[str]) -> None:
    if not thread_ids:
        return
    with engine.begin() as conn:
        for tid in thread_ids:
            conn.execute(text("DELETE FROM app.checkpoint_writes WHERE thread_id = :t"), {"t": tid})
            conn.execute(text("DELETE FROM app.checkpoint_blobs WHERE thread_id = :t"), {"t": tid})
            conn.execute(text("DELETE FROM app.checkpoints WHERE thread_id = :t"), {"t": tid})


def _assert_cleanup_empty(engine, thread_ids: list[str], grievance_id: str | None = None) -> None:
    with engine.connect() as conn:
        for tid in thread_ids:
            for tbl in ("app.checkpoints", "app.checkpoint_blobs", "app.checkpoint_writes"):
                cnt = conn.execute(text(f"SELECT COUNT(*) FROM {tbl} WHERE thread_id = :t"), {"t": tid}).scalar_one()
                assert cnt == 0, f"Thread {tid} leaked into {tbl}"
        if grievance_id is not None:
            cnt = conn.execute(
                text("SELECT COUNT(*) FROM app.grievances WHERE id = :gid"),
                {"gid": grievance_id},
            ).scalar_one()
            assert cnt == 0, f"Temporary grievance {grievance_id} was not cleaned up"


def _citizen_user() -> AuthenticatedUserContext:
    return AuthenticatedUserContext(
        user_id=CI_CITIZEN_ID,
        platform_role=PlatformRole.CITIZEN,
        preferred_language=PreferredLanguage.MARATHI,
        taluka_name="Hadgaon",
        display_name="PG Citizen",
        is_active=True,
        department_memberships=(),
    )


def _staff_user(dept_id: str = "D002") -> AuthenticatedUserContext:
    return AuthenticatedUserContext(
        user_id=uuid.uuid4(),
        platform_role=PlatformRole.STAFF,
        preferred_language=PreferredLanguage.ENGLISH,
        taluka_name="Hadgaon",
        display_name="PG Supervisor",
        is_active=True,
        department_memberships=(
            DepartmentMembershipSummary(
                department_id=dept_id,
                department_role=DepartmentRole.SUPERVISOR,
            ),
        ),
    )


def _collect_keys(obj: Any) -> set[str]:
    keys: set[str] = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            keys.add(str(k))
            keys.update(_collect_keys(v))
    elif isinstance(obj, list):
        for item in obj:
            keys.update(_collect_keys(item))
    return keys


def test_pg_checkpoint_redaction_and_citizen_privacy_isolation(phase6_1_pg_db) -> None:
    _, isolated = phase6_1_pg_db
    rt_settings = _runtime_settings(isolated)
    assert isinstance(rt_settings.database_url, SecretStr)
    close_postgres_checkpointer()
    checkpointer = get_postgres_checkpointer(rt_settings)
    rt_engine = _runtime_engine(rt_settings)
    SessionLocal = sessionmaker(bind=rt_engine, expire_on_commit=False)
    created_threads: list[str] = []
    primary_exc: BaseException | None = None

    try:
        citizen = _citizen_user()
        other_citizen = AuthenticatedUserContext(
            user_id=uuid.uuid4(),
            platform_role=PlatformRole.CITIZEN,
            preferred_language=PreferredLanguage.ENGLISH,
            taluka_name="Hadgaon",
            display_name="Other Citizen",
            is_active=True,
            department_memberships=(),
        )
        with SessionLocal() as session:
            history_repo = HistoricalGrievanceRepository(session)
            grievance_repo = GrievanceRepository(session)
            master_adapter = RepositoryPolicyMasterAdapter(
                CategoryRepository(session),
                DepartmentRepository(session),
                TalukaRepository(session),
            )
            retrieval_adapter = PgVectorRetrievalSearchAdapter(
                HistoricalEmbeddingService(HistoricalEmbeddingRepository(session)),
                history_repository=history_repo,
                embedder=_UnitEmbedder(),  # type: ignore[arg-type]
                model_version=rt_settings.embedding_model_version,
            )
            incident_adapter = GrievanceIncidentSearchAdapter(grievance_repo)

            # A. Valid-hint privacy flow -> AWAITING_CONFIRMATION -> confirm -> COMPLETED
            service = AIOrchestrationService(
                master_port=master_adapter,
                llm_client=_SpyLLM(
                    {
                        "title": "Water leak in Hadgaon pg.citizen.canary@example.org",
                        "category_id": "C003",
                        "taluka_name": "Nanded",
                        "preferred_language": "mr",
                        "location_description": "Ward 2 9876501234",
                        "survival_risk_signal": False,
                        "confidence": 0.91,
                        "clarification_questions": [],
                    }
                ),
                retrieval_port=retrieval_adapter,
                incident_port=incident_adapter,
                grievance_repository=grievance_repo,
                history_repository=history_repo,
                checkpointer=checkpointer,
            )

            app.dependency_overrides[dependencies.get_reference_db] = lambda: session
            app.dependency_overrides[auth_dependencies.get_current_user] = lambda: citizen
            app.dependency_overrides[auth_dependencies.require_citizen_released] = lambda: citizen
            from backend.app.api.v1 import ai as ai_router

            app.dependency_overrides[ai_router.get_ai_orchestration_service] = lambda: service
            app.dependency_overrides[ai_router.get_citizen_intake_runner] = (
                lambda: lambda u, p: service.analyze_citizen_intake(u, p)
            )

            with TestClient(app) as client:
                raw_canary_text = (
                    "मी हदगाव येथे राहतो पण नांदेड मध्ये पाणी बंद आहे. "
                    "pg.citizen.canary@example.org 9876501234 1234 5678 9012 ABCDE1234F "
                    "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJwZyJ9.sigPgCanary "
                    "Bearer pgCanaryBearerToken123456 "
                    "postgresql://pguser:PgSecretPass99@localhost:5432/nyay "
                    "sk-pgCanarySecretKey123456 password=PgCanaryPassword99"
                )
                r1 = client.post(
                    "/api/v1/ai/intake/analyze",
                    json={
                        "raw_text": raw_canary_text,
                        "locale": "mr",
                        "category_id_hint": "C003",
                        "taluka_hint": "Nanded",
                    },
                )
                assert r1.status_code == 200
                body1 = r1.json()
                tid = body1["thread_id"]
                created_threads.append(tid)
                assert body1["status"] == "AWAITING_CONFIRMATION"
                assert body1["draft"]["taluka_name"] == "Nanded"
                leaked_keys = _collect_keys(body1) & {"a02", "a03", "a04", "a05", "a06", "trace", "rules", "grievance_id"}
                assert not leaked_keys, f"Forbidden keys in citizen response: {leaked_keys}"
                for forbidden in ("CI6HIST", "R1_ROUTINE", "SUPERVISOR_CLUSTER_REVIEW"):
                    assert forbidden not in r1.text

                # Capture checkpoint snapshot before unauthorized Citizen B attempts
                tup_before_unauth = checkpointer.get_tuple(
                    {"configurable": {"thread_id": tid, "checkpoint_ns": ""}}
                )
                assert tup_before_unauth is not None

                # Wrong citizen caller must be denied at both service & HTTP boundaries
                with pytest.raises(AuthorizationError):
                    service.confirm_citizen_intake(
                        other_citizen,
                        thread_id=tid,
                        payload=AIIntakeConfirmRequest(confirmed=True),
                    )
                app.dependency_overrides[auth_dependencies.get_current_user] = lambda: other_citizen
                app.dependency_overrides[auth_dependencies.require_citizen_released] = lambda: other_citizen
                try:
                    unauth_http = client.post(
                        f"/api/v1/ai/intake/{tid}/confirm",
                        json={"confirmed": True},
                    )
                    assert unauth_http.status_code == 403
                finally:
                    app.dependency_overrides[auth_dependencies.get_current_user] = lambda: citizen
                    app.dependency_overrides[auth_dependencies.require_citizen_released] = lambda: citizen

                # Verify unauthorized attempt did not mutate Citizen A's persisted checkpoint
                tup_after_unauth = checkpointer.get_tuple(
                    {"configurable": {"thread_id": tid, "checkpoint_ns": ""}}
                )
                assert tup_after_unauth is not None
                assert tup_after_unauth.checkpoint["id"] == tup_before_unauth.checkpoint["id"]

                # Citizen A remains capable of confirming the same thread inside active lifespan
                r2 = service.confirm_citizen_intake(
                    citizen,
                    thread_id=tid,
                    payload=AIIntakeConfirmRequest(
                        confirmed=True,
                        clarifications=AIConfirmationClarifications(
                            location_description="School gate pg.citizen.canary@example.org 9876501234",
                        ),
                    ),
                )
                assert r2.status == "COMPLETED"
                assert r2.submission_ready is True

                # B. Invalid-hint clarification flow -> CLARIFICATION_REQUIRED -> location-only stays CLARIFICATION_REQUIRED -> supply C003+Nanded -> COMPLETED
                clarify_service = AIOrchestrationService(
                    master_port=master_adapter,
                    llm_client=_SpyLLM(
                        {
                            "title": "नांदेड पाणी पुरवठा बंद आहे",
                            "category_id": None,
                            "taluka_name": None,
                            "preferred_language": "mr",
                            "location_description": None,
                            "survival_risk_signal": False,
                            "confidence": 0.45,
                            "clarification_questions": ["Please confirm category and taluka."],
                        }
                    ),
                    retrieval_port=retrieval_adapter,
                    incident_port=incident_adapter,
                    grievance_repository=grievance_repo,
                    history_repository=history_repo,
                    checkpointer=checkpointer,
                )
                c1 = clarify_service.analyze_citizen_intake(
                    citizen,
                    AIIntakeAnalyzeRequest(
                        raw_text=raw_canary_text,
                        locale=PreferredLanguage.MARATHI,
                        category_id_hint="INVALID-CAT-sk-pgCanarySecretKey123456",
                        taluka_hint="InvalidTaluka-9876501234",
                    ),
                )
                clarify_tid = c1.thread_id
                created_threads.append(clarify_tid)
                assert c1.status == "CLARIFICATION_REQUIRED"
                assert c1.draft is not None
                assert c1.draft.category_id is None
                assert c1.draft.taluka_name is None

                c2 = clarify_service.confirm_citizen_intake(
                    citizen,
                    thread_id=clarify_tid,
                    payload=AIIntakeConfirmRequest(
                        confirmed=True,
                        clarifications=AIConfirmationClarifications(
                            location_description="Near ward tank",
                        ),
                    ),
                )
                assert c2.status == "CLARIFICATION_REQUIRED"
                assert c2.submission_ready is False

                c3 = clarify_service.confirm_citizen_intake(
                    citizen,
                    thread_id=clarify_tid,
                    payload=AIIntakeConfirmRequest(
                        confirmed=True,
                        clarifications=AIConfirmationClarifications(
                            category_id="C003",
                            taluka_name="Nanded",
                        ),
                    ),
                )
                assert c3.status == "COMPLETED"
                assert c3.submission_ready is True

                # Both raw AND deserialized PG17 checkpoint inspection while checkpointer pool is active
                for inspected_tid in (tid, clarify_tid):
                    _assert_no_canary_in_pg_checkpoint(isolated, checkpointer, inspected_tid)
    except BaseException as exc:
        primary_exc = exc
        raise
    finally:
        try:
            app.dependency_overrides.clear()
        finally:
            try:
                close_postgres_checkpointer()
            except BaseException:
                if primary_exc is None:
                    raise
            finally:
                try:
                    rt_engine.dispose()
                finally:
                    try:
                        _delete_threads(isolated.engine, created_threads)
                        _assert_cleanup_empty(isolated.engine, created_threads)
                    except BaseException:
                        if primary_exc is None:
                            raise


def test_pg_survival_risk_incident_metadata_retrieval_scores_prediction_and_session_release(
    phase6_1_pg_db,
) -> None:
    _, isolated = phase6_1_pg_db
    rt_settings = _runtime_settings(isolated)
    checkpointer = get_postgres_checkpointer(rt_settings)
    rt_engine = _runtime_engine(rt_settings)
    SessionLocal = sessionmaker(bind=rt_engine, expire_on_commit=False)
    created_threads: list[str] = []
    temp_grievance_id = str(uuid.uuid4())
    submitted_at = datetime(2026, 4, 15, 10, 5, tzinfo=UTC)
    sla_due_at = submitted_at + timedelta(days=3)

    # Seed one temporary REOPENED MEDIUM-priority grievance to verify DB priority immutability,
    # REOPENED incident matching, pgvector rrf_rank_score/cosine_similarity, and cohort prediction.
    with isolated.engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO app.grievances ("
                "id, tracking_number, citizen_id, title, description, original_language, "
                "category_id, department_id, taluka_name, location_description, "
                "status, priority, sla_days, sla_due_at, "
                "is_sensitive, identity_hiding, auto_resolution_allowed, submission_channel, "
                "submitted_at, created_at, updated_at, version"
                ") VALUES ("
                ":gid, :trk, :cid, 'Water pipeline burst near Hadgaon market', "
                "'Severe water pipeline burst near Hadgaon market affecting hospital supply.', 'en', "
                "'C003', 'D002', 'Hadgaon', 'Main chowk Hadgaon', "
                "'REOPENED', 'MEDIUM', 3, :due, false, false, true, 'WEB', :ts, :ts, :ts, 1)"
            ),
            {
                "gid": temp_grievance_id,
                "trk": f"NYAY-2026-PG61{uuid.uuid4().hex[:8].upper()}",
                "cid": CI_CITIZEN_ID,
                "due": sla_due_at,
                "ts": submitted_at,
            },
        )

    try:
        # 1. Verify staff copilot against real PG17: survival risk, A03 rrf_rank_score, A04 REOPENED match, A05 cohort
        staff = _staff_user("D002")
        with SessionLocal() as session:
            history_repo = HistoricalGrievanceRepository(session)
            grievance_repo = GrievanceRepository(session)
            service = AIOrchestrationService(
                master_port=RepositoryPolicyMasterAdapter(
                    CategoryRepository(session),
                    DepartmentRepository(session),
                    TalukaRepository(session),
                ),
                llm_client=DisabledLLMClient(),
                retrieval_port=PgVectorRetrievalSearchAdapter(
                    HistoricalEmbeddingService(HistoricalEmbeddingRepository(session)),
                    history_repository=history_repo,
                    embedder=_UnitEmbedder(),  # type: ignore[arg-type]
                    model_version=rt_settings.embedding_model_version,
                ),
                incident_port=GrievanceIncidentSearchAdapter(grievance_repo),
                grievance_repository=grievance_repo,
                workflow_repository=GrievanceWorkflowRepository(session),
                feedback_repository=GrievanceFeedbackRepository(session),
                history_repository=history_repo,
                checkpointer=checkpointer,
            )
            copilot_res = service.analyze_staff_copilot(
                staff,
                AICopilotAnalyzeRequest(
                    track=WorkflowTrack.OFFICER_COPILOT,
                    existing_grievance_id=uuid.UUID(temp_grievance_id),
                    survival_risk_hint=True,
                ),
            )
            created_threads.append(copilot_res.thread_id)
            assert copilot_res.a02 is not None
            assert copilot_res.a02.stored_priority == "MEDIUM"
            assert copilot_res.a02.effective_review_priority == "CRITICAL"
            assert copilot_res.a02.survival_risk_detected is True
            assert copilot_res.a05 is not None
            assert copilot_res.a05.escalation_recommended is True
            assert copilot_res.a05.prediction_available is True
            assert copilot_res.a05.historical_sample_size > 0
            assert copilot_res.a04 is not None
            assert all(isinstance(ref, str) for ref in copilot_res.a04.member_grievance_refs)
            assert temp_grievance_id not in copilot_res.a04.member_grievance_refs
            assert str(CI_PHASE6_ACTIVE_GRV_1) in copilot_res.a04.member_grievance_refs
            assert copilot_res.a03 is not None
            assert copilot_res.a03.backend_available is True
            assert copilot_res.a03.abstained is False
            assert len(copilot_res.a03.results) >= 1
            assert copilot_res.a03.results[0].score_type == "rrf_rank_score"
            assert copilot_res.a03.results[0].cosine_similarity is not None

        # Verify stored DB priority remained MEDIUM untouched
        with isolated.engine.connect() as conn:
            stored_prio = conn.execute(
                text("SELECT priority FROM app.grievances WHERE id = :gid"),
                {"gid": temp_grievance_id},
            ).scalar_one()
            assert stored_prio == "MEDIUM"

        # 2. Verify execute_citizen_intake_released checks out 0 PG connections during slow LLM call
        checked_out_during_llm: list[int] = []
        resp = execute_citizen_intake_released(
            _citizen_user(),
            AIIntakeAnalyzeRequest(
                raw_text="Water leakage near Hadgaon Ward 2.",
                title="Water leak Hadgaon Ward 2",
                locale=PreferredLanguage.ENGLISH,
                category_id_hint="C003",
                taluka_hint="Hadgaon",
            ),
            llm_client=_SpyLLM(
                {
                    "title": "Water leak Hadgaon Ward 2",
                    "category_id": "C003",
                    "taluka_name": "Hadgaon",
                    "preferred_language": "en",
                    "survival_risk_signal": False,
                    "confidence": 0.9,
                    "clarification_questions": [],
                },
                pool_tracker=checked_out_during_llm,
                engine=rt_engine,
            ),
            session_factory=SessionLocal,
            embedding_model_version=rt_settings.embedding_model_version,
            embedder=_UnitEmbedder(),
            checkpointer=checkpointer,
        )
        created_threads.append(resp.thread_id)
        assert resp.status == "AWAITING_CONFIRMATION"
        assert checked_out_during_llm == [0]
        assert rt_engine.pool.checkedout() == 0
    finally:
        try:
            close_postgres_checkpointer()
        finally:
            try:
                rt_engine.dispose()
            finally:
                try:
                    _delete_threads(isolated.engine, created_threads)
                    with isolated.engine.begin() as conn:
                        conn.execute(text("DELETE FROM app.grievances WHERE id = :gid"), {"gid": temp_grievance_id})
                finally:
                    _assert_cleanup_empty(isolated.engine, created_threads, temp_grievance_id)
