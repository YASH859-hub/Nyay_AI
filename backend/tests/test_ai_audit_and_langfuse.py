"""Phase 6.5 offline regression tests for AI_SYSTEM audit logging, LangGraph trace fixes,
privacy allowlists, Ollama metrics, fail-closed audit, fail-open Langfuse, and real SDK export."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import uuid
from typing import Any

import httpx
from langgraph.checkpoint.memory import MemorySaver
from opentelemetry import trace as otel_trace
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
)
import pytest
from pydantic import BaseModel, ValidationError

from backend.app.core.config import Settings
from backend.app.core.exceptions import AuthorizationError
from backend.app.database.catalog import load_catalog
from backend.app.intelligence.llm.base import LLMUnavailableError
from backend.app.intelligence.llm.ollama import DisabledLLMClient, OllamaQwenClient
from backend.app.intelligence.observability import (
    InMemoryObservabilityAdapter,
    LangfuseObservabilityAdapter,
    ModelGenerationMetrics,
    NoOpObservabilityAdapter,
    build_observability_adapter,
    contains_forbidden_telemetry_pattern,
    opaque_correlation_id,
    project_evidence_summary_codes,
    project_langfuse_metadata,
)
from backend.app.intelligence.observability.privacy import (
    sanitize_logical_run_key,
    sanitize_trace_id,
)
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
from backend.app.schemas.ai import (
    AIConfirmationClarifications,
    AICopilotAnalyzeRequest,
    AIIntakeAnalyzeRequest,
    AIIntakeConfirmRequest,
)
from backend.app.schemas.auth import AuthenticatedUserContext, DepartmentMembershipSummary
from backend.app.schemas.identity import DepartmentRole, PlatformRole, PreferredLanguage
from backend.app.services.ai_audit import (
    AIAuditPersistenceError,
    AIAuditService,
    NoOpAIAuditService,
    build_ai_audit_service,
)
from backend.app.services.ai_orchestration import (
    AIOrchestrationService,
    execute_citizen_intake_released,
)


# ---------------------------------------------------------------------------
# Synthetic Privacy Canaries (NEVER real personal data)
# ---------------------------------------------------------------------------
CANARY_NAME = "CanaryCitizenRameshDeshmukh"
CANARY_EMAIL = "canary.ramesh@example.invalid"
CANARY_PHONE = "+91 9876543210"
CANARY_AADHAAR = "1234 5678 9012"
CANARY_JWT = "eyJhbGciOiJFUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiJjYW5hcnkifQ.signaturepart123456"
CANARY_SIGNED_URL = "https://storage.example.invalid/object/sign/grievance-evidence/secret-token-xyz?token=abc"
CANARY_COORDS = "19.138312, 77.321045"
CANARY_MARATHI = "नांदेड तालुक्यात पिण्याच्या पाण्याची पाइपलाइन फुटली आहे"
CANARY_HINDI = "नांदेड़ तहसील में पानी की पाइपलाइन पांच दिन से टूटी है"
CANARY_USER_UUID = "11111111-2222-4333-8444-555555555555"
CANARY_GRIEVANCE_UUID = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
CANARY_EVIDENCE_REF = "HIST-REF-SECRET-CASE-998877"

ALL_CANARIES = (
    CANARY_NAME,
    CANARY_EMAIL,
    "9876543210",
    "1234 5678 9012",
    CANARY_JWT,
    "storage.example.invalid",
    "secret-token-xyz",
    "19.138312",
    "पाइपलाइन",
    "तहसील",
    CANARY_USER_UUID,
    CANARY_GRIEVANCE_UUID,
    CANARY_EVIDENCE_REF,
)


def _catalog_master() -> CatalogPolicyMasterAdapter:
    return CatalogPolicyMasterAdapter(load_catalog())


def _citizen_ctx(user_id: str = CANARY_USER_UUID, *, is_active: bool = True) -> AuthenticatedUserContext:
    return AuthenticatedUserContext(
        user_id=uuid.UUID(user_id),
        platform_role=PlatformRole.CITIZEN,
        preferred_language=PreferredLanguage.ENGLISH,
        is_active=is_active,
        department_memberships=(),
    )


def _staff_ctx(
    dept_ids: tuple[str, ...] = ("DEP-WATER",),
    *,
    role: DepartmentRole = DepartmentRole.SUPERVISOR,
) -> AuthenticatedUserContext:
    uid = uuid.uuid4()
    return AuthenticatedUserContext(
        user_id=uid,
        platform_role=PlatformRole.STAFF,
        preferred_language=PreferredLanguage.ENGLISH,
        is_active=True,
        department_memberships=tuple(
            DepartmentMembershipSummary(
                department_id=d,
                department_role=role,
            )
            for d in dept_ids
        ),
    )


class _StubLLMClient:
    """Deterministic structured LLM stub returning valid JSON schema with optional metrics."""

    def __init__(
        self,
        *,
        payload: dict[str, Any] | None = None,
        fail: bool = False,
        metrics: ModelGenerationMetrics | None = None,
        model_name: str = "qwen3:8b",
    ) -> None:
        self._payload = payload or {
            "title": "Water supply pipeline broken in Nanded",
            "category_id": "C001",
            "taluka_name": "Nanded",
            "location_description": "Near main chowk",
            "survival_risk_signal": False,
            "preferred_language": "en",
            "confidence": 0.91,
        }
        self._fail = fail
        self._metrics = metrics
        self._model_name = model_name
        self.call_count = 0
        self._last_metrics: ModelGenerationMetrics | None = None

    @property
    def model_name(self) -> str:
        return self._model_name

    def consume_last_metrics(self) -> ModelGenerationMetrics | None:
        m = self._last_metrics
        self._last_metrics = None
        return m

    def extract_structured(self, *, system_prompt: str, user_prompt: str, schema: type[BaseModel]):
        self.call_count += 1
        if self._fail:
            self._last_metrics = self._metrics or ModelGenerationMetrics(
                model_name=self._model_name,
                duration_ms=12,
                input_token_count=None,
                output_token_count=None,
                fallback_used=True,
                reason_code="OLLAMA_UNREACHABLE",
            )
            raise LLMUnavailableError("stub unavailable")
        self._last_metrics = self._metrics or ModelGenerationMetrics(
            model_name=self._model_name,
            duration_ms=42,
            input_token_count=180,
            output_token_count=64,
            fallback_used=False,
            reason_code=None,
        )
        return schema.model_validate(self._payload)


class _StubRetrievalPort:
    def __init__(self, *, evidence_ref: str = CANARY_EVIDENCE_REF) -> None:
        self.calls = 0
        self._evidence_ref = evidence_ref

    def search_historical_evidence(self, **kwargs: Any) -> Agent03EvidencePackage:
        self.calls += 1
        return Agent03EvidencePackage(
            backend_available=True,
            abstained=False,
            reason=None,
            results=(
                HistoricalEvidenceItem(
                    grievance_id=CANARY_GRIEVANCE_UUID,
                    evidence_reference=self._evidence_ref,
                    category_id=kwargs.get("category_id") or "C001",
                    department_id="DEP-WATER",
                    taluka=kwargs.get("taluka_name") or "Nanded",
                    score=0.88,
                    why_relevant_redacted="Similar municipal pipeline failure precedent",
                ),
            ),
        )


class _StubIncidentPort:
    def __init__(self) -> None:
        self.calls = 0

    def find_active_candidates(self, **kwargs: Any) -> Agent04IncidentCandidates:
        self.calls += 1
        return Agent04IncidentCandidates(
            backend_available=True,
            abstained=False,
            reason=None,
            candidate_incident_id="INC-CLUSTER-01",
            member_grievance_refs=(CANARY_GRIEVANCE_UUID,),
            review_recommendation="SUPERVISOR_CLUSTER_REVIEW",
        )


def _assert_no_canaries(serialized: str) -> None:
    for canary in ALL_CANARIES:
        assert canary not in serialized, f"Leaked forbidden canary {canary!r} in telemetry/audit!"


# ---------------------------------------------------------------------------
# 1. Configuration, Secrets, and Disabled-Mode Safety
# ---------------------------------------------------------------------------
def test_phase65_settings_defaults_validation_and_secret_redaction() -> None:
    cfg = Settings(_env_file=None)
    assert cfg.ai_audit_enabled is False
    assert cfg.langfuse_enabled is False
    assert cfg.langfuse_environment == "development"
    assert cfg.langfuse_sample_rate == 1.0
    assert cfg.langfuse_is_configured() is False

    # NoOp adapters by default (zero DB/network calls)
    assert isinstance(build_ai_audit_service(cfg), NoOpAIAuditService)
    assert isinstance(build_observability_adapter(cfg), NoOpObservabilityAdapter)

    # Secrets must never appear in repr()
    configured = Settings(
        _env_file=None,
        langfuse_enabled=True,
        langfuse_public_key="pk-lf-synthetic-public-1234",
        langfuse_secret_key="sk-lf-synthetic-secret-5678",
        langfuse_base_url="https://cloud.langfuse.com",
        langfuse_sample_rate=0.5,
    )
    assert configured.langfuse_is_configured() is True
    rep = repr(configured)
    assert "pk-lf-synthetic-public-1234" not in rep
    assert "sk-lf-synthetic-secret-5678" not in rep
    assert "cloud.langfuse.com" not in rep

    # Non-local HTTP rejected; loopback HTTP allowed in dev; rejected in prod
    with pytest.raises(ValidationError):
        Settings(_env_file=None, langfuse_base_url="http://cloud.langfuse.com")
    dev_loopback = Settings(_env_file=None, langfuse_base_url="http://127.0.0.1:3000/")
    assert dev_loopback.langfuse_base_url == "http://127.0.0.1:3000"
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            app_env="production",
            cors_allowed_origins=["https://nyay.example.gov.in"],
            langfuse_base_url="http://127.0.0.1:3000",
        )
    with pytest.raises(ValidationError):
        Settings(_env_file=None, langfuse_sample_rate=1.5)

    # Enabled with missing creds degrades safely to NoOp without raising
    missing_creds = Settings(_env_file=None, langfuse_enabled=True)
    assert missing_creds.langfuse_is_configured() is False
    assert isinstance(build_observability_adapter(missing_creds), NoOpObservabilityAdapter)


# ---------------------------------------------------------------------------
# 2. Privacy Allowlist Projections (DB Audit vs Stricter Langfuse)
# ---------------------------------------------------------------------------
def test_privacy_projections_block_en_mr_hi_pii_tokens_urls_coords_and_uuids() -> None:
    for bad in (
        CANARY_EMAIL,
        CANARY_PHONE,
        CANARY_AADHAAR,
        CANARY_JWT,
        f"Bearer {CANARY_JWT}",
        CANARY_SIGNED_URL,
        CANARY_COORDS,
        CANARY_MARATHI,
        CANARY_HINDI,
        "postgresql://user:pass@db.example.com:5432/postgres",
    ):
        assert contains_forbidden_telemetry_pattern(bad) is True

    projected = project_langfuse_metadata(
        {
            "trace_id": "trace-abc123456789",
            "workflow_track": "INTAKE_DRAFT",
            "initiating_role": "CITIZEN",
            "user_id": CANARY_USER_UUID,  # not allowlisted
            "grievance_id": CANARY_GRIEVANCE_UUID,  # not allowlisted
            "raw_text": CANARY_MARATHI,  # not allowlisted
            "prompt": "System prompt secret",  # not allowlisted
            "reason_code": f"Failed for {CANARY_EMAIL}",  # contains email -> dropped!
            "policy_rule_codes": ["R1_DEFAULT", CANARY_GRIEVANCE_UUID, CANARY_SIGNED_URL],
            "evidence_count": 2,
            "confidence": 0.87,
        }
    )
    assert "user_id" not in projected
    assert "grievance_id" not in projected
    assert "raw_text" not in projected
    assert "prompt" not in projected
    assert "reason_code" not in projected
    assert projected["policy_rule_codes"] == ["R1_DEFAULT"]
    assert projected["evidence_count"] == 2
    _assert_no_canaries(json.dumps(projected, ensure_ascii=False))

    # Langfuse evidence projection never emits individual refs
    count, lf_codes = project_evidence_summary_codes(
        (CANARY_EVIDENCE_REF, CANARY_GRIEVANCE_UUID),
        abstained=False,
        for_langfuse=True,
    )
    assert count == 2
    assert lf_codes == ("EVIDENCE_PRESENT",)
    _assert_no_canaries(json.dumps(lf_codes))

    # Opaque correlation IDs are deterministic & one-way
    h1 = opaque_correlation_id(CANARY_GRIEVANCE_UUID, namespace="case")
    h2 = opaque_correlation_id(CANARY_GRIEVANCE_UUID, namespace="case")
    assert h1 == h2 and h1 is not None and h1.startswith("case-")
    assert CANARY_GRIEVANCE_UUID not in h1


# ---------------------------------------------------------------------------
# 3. Genuine Ollama Metrics (Never Invent Token Counts)
# ---------------------------------------------------------------------------
def test_ollama_client_captures_genuine_metrics_and_never_invents_missing_tokens() -> None:
    class _Schema(BaseModel):
        title: str

    # Case A: Genuine prompt_eval_count and eval_count returned
    def _ok_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "model": "qwen3:8b",
                "prompt_eval_count": 215,
                "eval_count": 48,
                "message": {"content": '{"title": "Broken water main"}'},
            },
        )

    client_ok = OllamaQwenClient(
        model="qwen3:8b",
        transport=httpx.MockTransport(_ok_handler),
    )
    parsed = client_ok.extract_structured(
        system_prompt="sys", user_prompt="usr", schema=_Schema
    )
    assert parsed.title == "Broken water main"
    metrics = client_ok.consume_last_metrics()
    assert metrics is not None
    assert metrics.model_name == "qwen3:8b"
    assert metrics.input_token_count == 215
    assert metrics.output_token_count == 48
    assert metrics.duration_ms is not None and metrics.duration_ms >= 0
    assert metrics.fallback_used is False

    # Case B: Missing token counts remain None (NEVER invented as 0)
    def _no_tokens_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"model": "qwen3:8b", "message": {"content": '{"title": "No count"}'}},
        )

    client_no_tok = OllamaQwenClient(
        model="qwen3:8b",
        transport=httpx.MockTransport(_no_tokens_handler),
    )
    client_no_tok.extract_structured(system_prompt="sys", user_prompt="usr", schema=_Schema)
    m_no_tok = client_no_tok.consume_last_metrics()
    assert m_no_tok is not None
    assert m_no_tok.input_token_count is None
    assert m_no_tok.output_token_count is None
    assert m_no_tok.duration_ms is not None and m_no_tok.duration_ms >= 0

    # Case C: HTTP 503 failure records fallback metrics
    def _err_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="service down")

    client_err = OllamaQwenClient(
        model="qwen3:8b",
        transport=httpx.MockTransport(_err_handler),
    )
    with pytest.raises(LLMUnavailableError):
        client_err.extract_structured(system_prompt="sys", user_prompt="usr", schema=_Schema)
    m_err = client_err.consume_last_metrics()
    assert m_err is not None
    assert m_err.fallback_used is True
    assert m_err.reason_code == "OLLAMA_HTTP_503"
    assert m_err.input_token_count is None
    assert m_err.output_token_count is None


# ---------------------------------------------------------------------------
# 4. FIX-01, FIX-02, FIX-03, FIX-04, FIX-05 — End-to-End Trace & Audit Tests
# ---------------------------------------------------------------------------
def test_fix01_released_citizen_intake_preserves_a01_llm_trace_without_second_call_and_closes_db(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify FIX-01: initial A01 LLM trace & genuine metrics are preserved, graph A01 is marked
    intake_revalidate without calling LLM twice, and DB sessions are closed during Ollama."""
    import backend.app.services.ai_orchestration as ai_orch_mod

    master = _catalog_master()
    open_sessions = 0
    sessions_open_during_llm: list[int] = []
    sessions_open_during_obs: list[int] = []

    class _TrackingSession:
        def __init__(self) -> None:
            nonlocal open_sessions
            open_sessions += 1

        def connection(self):
            class _Conn:
                def execute(self, *a, **kw):
                    return None

            return _Conn()

        def rollback(self) -> None:
            return None

        def close(self) -> None:
            nonlocal open_sessions
            open_sessions -= 1

    class _TrackingLLM(_StubLLMClient):
        def extract_structured(self, *, system_prompt: str, user_prompt: str, schema: type[BaseModel]):
            sessions_open_during_llm.append(open_sessions)
            return super().extract_structured(
                system_prompt=system_prompt, user_prompt=user_prompt, schema=schema
            )

    class _TrackingObs(InMemoryObservabilityAdapter):
        def finish_trace(self, *args, **kwargs):
            sessions_open_during_obs.append(open_sessions)
            return super().finish_trace(*args, **kwargs)

    monkeypatch.setattr(ai_orch_mod, "build_snapshot_master_from_repos", lambda *a, **kw: master)
    monkeypatch.setattr(ai_orch_mod, "RepositoryPolicyMasterAdapter", lambda *a, **kw: master)
    monkeypatch.setattr(ai_orch_mod, "PgVectorRetrievalSearchAdapter", lambda *a, **kw: _StubRetrievalPort())
    monkeypatch.setattr(ai_orch_mod, "GrievanceIncidentSearchAdapter", lambda *a, **kw: _StubIncidentPort())
    monkeypatch.setattr(ai_orch_mod, "get_shared_e5_embedder", lambda **kw: object())

    store = InMemoryAIAuditStore()
    audit_svc = AIAuditService(memory_store=store)
    obs = _TrackingObs()
    llm = _TrackingLLM(
        metrics=ModelGenerationMetrics(
            model_name="qwen3:8b",
            duration_ms=77,
            input_token_count=310,
            output_token_count=85,
            fallback_used=False,
        )
    )
    cp = MemorySaver()
    citizen = _citizen_ctx()
    req = AIIntakeAnalyzeRequest(
        raw_text=(
            f"Citizen {CANARY_NAME} email {CANARY_EMAIL} phone {CANARY_PHONE} "
            f"Aadhaar {CANARY_AADHAAR} coords {CANARY_COORDS} says: {CANARY_MARATHI}"
        ),
        locale=PreferredLanguage.MARATHI,
        title="Broken municipal water pipeline",
        category_id_hint="C001",
        taluka_hint="Nanded",
    )

    resp = execute_citizen_intake_released(
        citizen,
        req,
        llm_client=llm,
        session_factory=_TrackingSession,
        checkpointer=cp,
        audit_service=audit_svc,
        observability=obs,
    )

    # DB session was CLOSED during Ollama AND during Langfuse export!
    assert open_sessions == 0
    assert sessions_open_during_llm == [0]
    assert sessions_open_during_obs == [0]
    # LLM invoked ONCE (not twice!)
    assert llm.call_count == 1
    assert resp.status == "AWAITING_CONFIRMATION"
    assert resp.submission_ready is False

    # Mandatory DB audit has exact 1 run + monotonic events including intake_extract AND intake_revalidate!
    runs = store.list_runs()
    assert len(runs) == 1
    run = runs[0]
    assert run.actor_type == "AI_SYSTEM"
    assert run.initiating_role == "CITIZEN"
    assert run.logical_run_key == sanitize_logical_run_key(resp.thread_id)
    assert run.trace_id == sanitize_trace_id(resp.trace_id)

    events = store.list_events_for_run(run.id)
    seqs = [e.sequence_number for e in events]
    assert seqs == list(range(1, len(events) + 1))

    actions = [(e.agent_id, e.action, e.event_type) for e in events]
    assert ("A01", "intake_extract", "AGENT_COMPLETED") in actions
    assert ("A01", "intake_revalidate", "AGENT_COMPLETED") in actions
    assert ("A02", "master_policy_gate", "POLICY_EVALUATED") in actions
    assert ("A03", "historical_evidence_search", "AGENT_COMPLETED") in actions
    assert ("A04", "active_incident_match", "HUMAN_REVIEW_REQUIRED") in actions
    assert (None, "workflow_pause", "RUN_PAUSED") in actions

    # Genuine Ollama metrics recorded on intake_extract ONLY (never duplicated on intake_revalidate!)
    extract_ev = next(e for e in events if e.action == "intake_extract")
    reval_ev = next(e for e in events if e.action == "intake_revalidate")
    assert extract_ev.model_name == "qwen3:8b"
    assert extract_ev.input_token_count == 310
    assert extract_ev.output_token_count == 85
    assert extract_ev.duration_ms == 77
    assert reval_ev.input_token_count is None
    assert reval_ev.output_token_count is None

    # Observability trace was CLOSED BEFORE human confirmation wait!
    assert len(obs.traces) == 1
    assert obs.traces[0]["closed"] is True
    assert len(obs.generations) == 1
    assert obs.generations[0]["metadata"]["input_token_count"] == 310
    assert obs.generations[0]["metadata"]["output_token_count"] == 85

    # Zero PII / canary leakage in either DB audit OR Langfuse telemetry!
    audit_dump = json.dumps([e.__dict__ for e in events], default=str, ensure_ascii=False)
    obs_dump = json.dumps(
        {"traces": obs.traces, "obs": obs.observations, "gens": obs.generations},
        default=str,
        ensure_ascii=False,
    )
    _assert_no_canaries(audit_dump)
    _assert_no_canaries(obs_dump)


def test_fix02_fix03_fix04_multi_turn_resume_monotonic_steps_and_unauthorized_denial_isolation() -> None:
    """Verify FIX-02/03/04:
    - Clarification + confirmation recheck preserves a01_recheck & a02_recheck traces.
    - All trace step_index values are strictly monotonic with zero duplicates.
    - Same logical audit_run_id & trace_id correlate across interrupt -> resume.
    - Unauthorized resume by another citizen creates an isolated denial run and NEVER touches victim's run!
    """
    master = _catalog_master()
    store = InMemoryAIAuditStore()
    audit_svc = AIAuditService(memory_store=store)
    obs = InMemoryObservabilityAdapter()
    cp = MemorySaver()
    ret = _StubRetrievalPort()
    inc = _StubIncidentPort()

    svc = AIOrchestrationService(
        master_port=master,
        llm_client=_StubLLMClient(
            payload={
                "title": "Water leak",
                "category_id": None,  # missing -> requires clarification!
                "taluka_name": "Nanded",
                "location_description": "Station Road",
                "survival_risk_signal": False,
                "preferred_language": "en",
                "confidence": None,
            }
        ),
        retrieval_port=ret,
        incident_port=inc,
        checkpointer=cp,
        audit_service=audit_svc,
        observability=obs,
    )

    citizen_owner = _citizen_ctx(CANARY_USER_UUID)
    other_citizen = _citizen_ctx("99999999-8888-4777-8666-555555555555")

    # Turn 1: Initial intake pauses in CLARIFICATION_REQUIRED
    turn1 = svc.analyze_citizen_intake(
        citizen_owner,
        AIIntakeAnalyzeRequest(
            raw_text="Municipal water pipeline broken near Station Road in Nanded.",
            locale=PreferredLanguage.ENGLISH,
        ),
    )
    assert turn1.status == "CLARIFICATION_REQUIRED"
    assert len(store.list_runs()) == 1
    owner_run = store.list_runs()[0]
    owner_events_before = store.list_events_for_run(owner_run.id)

    # Unauthorized resume attempt by another citizen -> isolated denial run; owner's run untouched!
    with pytest.raises(AuthorizationError):
        svc.confirm_citizen_intake(
            other_citizen,
            thread_id=turn1.thread_id,
            payload=AIIntakeConfirmRequest(confirmed=True),
        )

    assert len(store.list_runs()) == 2
    assert store.list_events_for_run(owner_run.id) == owner_events_before
    denial_run = next(r for r in store.list_runs() if r.id != owner_run.id)
    assert denial_run.workflow_track == "AUTHORIZATION_DENIAL"
    assert denial_run.logical_run_key is None
    denial_events = store.list_events_for_run(denial_run.id)
    assert any(
        e.event_type == "AUTHORIZATION_DENIED" and e.reason_code == "THREAD_OWNERSHIP_DENIED"
        for e in denial_events
    )

    # Turn 2: Owner provides missing category & confirms -> same logical trace_id & same audit_run_id!
    turn2 = svc.confirm_citizen_intake(
        citizen_owner,
        thread_id=turn1.thread_id,
        payload=AIIntakeConfirmRequest(
            confirmed=True,
            clarifications=AIConfirmationClarifications(
                category_id="C001",
                taluka_name="Nanded",
            ),
        ),
    )
    assert turn2.status == "COMPLETED"
    assert turn2.submission_ready is True
    assert turn2.trace_id == turn1.trace_id

    # Still only 2 runs total (owner's original run + attacker's isolated denial run)
    assert len(store.list_runs()) == 2
    owner_events_after = store.list_events_for_run(owner_run.id)
    assert len(owner_events_after) > len(owner_events_before)
    assert [e.sequence_number for e in owner_events_after] == list(
        range(1, len(owner_events_after) + 1)
    )
    # Verify FIX-02: post-resume a01_recheck (intake_revalidate) & a02_recheck (policy_master_gate)
    # plus RUN_RESUMED, CITIZEN_CONFIRMED, RUN_COMPLETED are ALL persisted without duplicates!
    post_events = owner_events_after[len(owner_events_before) :]
    post_types = [e.event_type for e in post_events]
    assert "RUN_RESUMED" in post_types
    assert "POLICY_EVALUATED" in post_types
    assert "CITIZEN_CONFIRMED" in post_types
    assert "RUN_COMPLETED" in post_types
    assert any(e.agent_id == "A01" and e.action == "intake_revalidate" for e in post_events)

    # Verify FIX-03: LangGraph state trace itself has strictly increasing unique step_index!
    snapshot = svc._orchestrator._graph.get_state(
        {"configurable": {"thread_id": turn1.thread_id}}
    )
    step_indices = [int(t["step_index"]) for t in snapshot.values["trace"]]
    assert step_indices == sorted(step_indices)
    assert len(step_indices) == len(set(step_indices))


def test_fix02_department_scope_denial_in_confirmation_gate_preserves_a01_a02_and_denial() -> None:
    """When a staff FULL_LIFECYCLE confirmation edit changes category into an unauthorized dept,
    node_confirmation_gate must preserve a01_recheck, a02_recheck, AND post_edit_authorization denial."""
    master = _catalog_master()
    store = InMemoryAIAuditStore()
    audit_svc = AIAuditService(memory_store=store)
    orch = NyaySaathiOrchestrator(
        master_port=master,
        llm_client=_StubLLMClient(),
        retrieval_port=_StubRetrievalPort(),
        incident_port=_StubIncidentPort(),
        checkpointer=MemorySaver(),
        audit_service=audit_svc,
    )
    # Supervisor authorized ONLY for DEP-WATER
    water_dept = master.get_category("C001").responsible_department_id
    other_cat = next(
        c["category_id"]
        for c in master.list_category_summaries()
        if master.get_category(c["category_id"]).responsible_department_id != water_dept
    )
    scope = CallerScope(
        caller_id="staff-water-1",
        role="SUPERVISOR",
        agent_id=AgentId.A01,
        allowed_departments=(water_dept,),
        department_roles={water_dept: "SUPERVISOR"},
        trace_id="trace-staff-scope-01",
    )
    res1 = orch.start_workflow(
        track=WorkflowTrack.FULL_LIFECYCLE,
        caller_scope=scope,
        raw_text="Broken municipal water pipeline near Nanded chowk.",
        title="Water pipeline broken",
        category_id_hint="C001",
        taluka_hint="Nanded",
        requires_confirmation=True,
    )
    assert res1.status == "AWAITING_CONFIRMATION"

    # Resume with edit changing category to unauthorized department -> must halt cleanly with traces preserved!
    res2 = orch.resume_confirmation(
        thread_id=res1.thread_id,
        caller_id="staff-water-1",
        confirmed=True,
        clarifications={"category_id": other_cat},
        caller_scope=scope,
    )
    assert res2.status == "HALTED"
    assert res2.halted_reason == "DEPARTMENT_SCOPE_DENIED"
    step_indices = [t.step_index for t in res2.trace]
    assert step_indices == list(range(1, len(step_indices) + 1))
    # Tail of trace must include a01_recheck, a02_recheck, AND post_edit_authorization DENIED!
    tail_actions = [(t.agent_id.value, t.action, t.outcome) for t in res2.trace[-3:]]
    assert tail_actions[0][0] == "A01" and tail_actions[0][1] == "intake_revalidate"
    assert tail_actions[1][0] == "A02" and tail_actions[1][1] == "master_policy_gate"
    assert tail_actions[2] == ("A02", "post_edit_authorization", "DENIED")

    run = store.list_runs()[0]
    events = store.list_events_for_run(run.id)
    assert any(
        e.event_type == "AUTHORIZATION_DENIED" and e.reason_code == "DEPARTMENT_SCOPE_DENIED"
        for e in events
    )


def test_citizen_decline_and_llm_fallback_and_staff_copilot_resolution_review() -> None:
    """Verify citizen decline, LLM fallback, officer copilot, and resolution review audit + observability."""
    master = _catalog_master()
    store = InMemoryAIAuditStore()
    audit_svc = AIAuditService(memory_store=store)
    obs = InMemoryObservabilityAdapter()
    cp = MemorySaver()

    # 1. LLM fallback + citizen decline
    svc = AIOrchestrationService(
        master_port=master,
        llm_client=_StubLLMClient(fail=True),
        retrieval_port=_StubRetrievalPort(),
        incident_port=_StubIncidentPort(),
        checkpointer=cp,
        audit_service=audit_svc,
        observability=obs,
    )
    citizen = _citizen_ctx()
    t1 = svc.analyze_citizen_intake(
        citizen,
        AIIntakeAnalyzeRequest(
            raw_text="Drinking water line broken for 4 days in Nanded taluka.",
            locale=PreferredLanguage.ENGLISH,
            title="Water pipe broken in Nanded",
            category_id_hint="C001",
            taluka_hint="Nanded",
        ),
    )
    assert t1.status == "AWAITING_CONFIRMATION"
    assert t1.draft is not None and t1.draft.fallback_used is True

    t2 = svc.confirm_citizen_intake(
        citizen,
        thread_id=t1.thread_id,
        payload=AIIntakeConfirmRequest(confirmed=False),
    )
    assert t2.status == "DECLINED"
    assert t2.submission_ready is False
    assert len(obs.fallbacks) == 1

    run1 = store.list_runs()[0]
    ev_types_1 = [e.event_type for e in store.list_events_for_run(run1.id)]
    assert "MODEL_FALLBACK" in ev_types_1
    assert "CITIZEN_DECLINED" in ev_types_1
    assert "RUN_COMPLETED" in ev_types_1

    # 2. Officer copilot (A02->A03->A04->A05) & Resolution review (A02->A03->A06)
    water_dept = master.get_category("C001").responsible_department_id
    staff = _staff_ctx((water_dept,))
    copilot = svc.analyze_staff_copilot(
        staff,
        AICopilotAnalyzeRequest(
            track=WorkflowTrack.OFFICER_COPILOT,
            category_id="C001",
            taluka_name="Nanded",
            raw_text="Pipe burst at Ward 5",
        ),
    )
    assert copilot.status == "COMPLETED"
    assert copilot.a02 is not None and copilot.a05 is not None

    review = svc.analyze_staff_copilot(
        staff,
        AICopilotAnalyzeRequest(
            track=WorkflowTrack.RESOLUTION_REVIEW,
            category_id="C001",
            taluka_name="Nanded",
            raw_text="Repair verified by ward engineer",
            proposed_resolution_summary="Valve replaced and pressure restored.",
        ),
    )
    assert review.status == "COMPLETED"
    assert review.a06 is not None and review.a06.can_close is False

    # Verify all 3 runs recorded with distinct tracks & valid agent coverage
    tracks = {r.workflow_track for r in store.list_runs()}
    assert {"INTAKE_DRAFT", "OFFICER_COPILOT", "RESOLUTION_REVIEW"}.issubset(tracks)
    all_agents = {e.agent_id for e in store.list_all_events() if e.agent_id}
    assert {"A01", "A02", "A03", "A04", "A05", "A06"}.issubset(all_agents)


# ---------------------------------------------------------------------------
# 5. Mandatory Audit Failure (Fail Closed) vs Langfuse Outage (Fail Open)
# ---------------------------------------------------------------------------
def test_mandatory_audit_failure_fails_closed_with_sanitized_error() -> None:
    def _broken_session_factory():
        raise RuntimeError("postgresql://secret_user:secret_pass@db.internal:5432/prod refused")

    failing_audit = AIAuditService(session_factory=_broken_session_factory, fail_closed=True)
    orch = NyaySaathiOrchestrator(
        master_port=_catalog_master(),
        llm_client=_StubLLMClient(),
        checkpointer=MemorySaver(),
        audit_service=failing_audit,
    )
    scope = CallerScope(
        caller_id="cit-1",
        role="CITIZEN",
        agent_id=AgentId.A01,
        trace_id="trace-failclosed-01",
    )
    with pytest.raises(AIAuditPersistenceError) as exc_info:
        orch.start_workflow(
            track=WorkflowTrack.INTAKE_DRAFT,
            caller_scope=scope,
            raw_text="Streetlight not working in Nanded.",
            title="Streetlight outage",
            category_id_hint="C001",
            taluka_hint="Nanded",
        )
    # Error message must be sanitized (no DB credentials or URLs!)
    msg = str(exc_info.value)
    assert "secret_pass" not in msg
    assert "postgresql://" not in msg


def test_langfuse_outage_fails_open_without_affecting_result_or_db_audit() -> None:
    class _BrokenObservability(InMemoryObservabilityAdapter):
        def start_trace(self, *args, **kwargs):
            # Simulate SDK/exporter crash inside real Langfuse adapter (which catches internally)
            return super().start_trace(*args, **kwargs)

    # Test real LangfuseObservabilityAdapter against a local HTTP 500 endpoint -> must fail open!
    class _FailingOTLPHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            if length > 0:
                self.rfile.read(length)
            self.send_response(500)
            self.end_headers()
            self.wfile.write(b"langfuse simulated outage")

        def log_message(self, format, *args):
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), _FailingOTLPHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        lf_adapter = LangfuseObservabilityAdapter(
            public_key="pk-lf-outage-test",
            secret_key="sk-lf-outage-test",
            base_url=f"http://127.0.0.1:{port}",
            environment="test",
            timeout_seconds=1.0,
            flush_at=1,
            flush_interval_seconds=0.2,
            otel_compression="none",
        )
        store = InMemoryAIAuditStore()
        audit_svc = AIAuditService(memory_store=store)
        orch = NyaySaathiOrchestrator(
            master_port=_catalog_master(),
            llm_client=_StubLLMClient(),
            retrieval_port=_StubRetrievalPort(),
            incident_port=_StubIncidentPort(),
            checkpointer=MemorySaver(),
            audit_service=audit_svc,
            observability=lf_adapter,
        )
        scope = CallerScope(
            caller_id="cit-outage",
            role="CITIZEN",
            agent_id=AgentId.A01,
            trace_id="trace-outage-001",
        )
        res = orch.start_workflow(
            track=WorkflowTrack.INTAKE_DRAFT,
            caller_scope=scope,
            raw_text="Broken pipeline in Nanded.",
            title="Water pipe broken",
            category_id_hint="C001",
            taluka_hint="Nanded",
        )
        assert res.status == "AWAITING_CONFIRMATION"
        assert len(store.list_runs()) == 1
        assert len(store.list_all_events()) >= 5
        lf_adapter.flush()
        lf_adapter.shutdown()
    finally:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------------------
# 6. REAL Langfuse v5 SDK End-to-End OTLP HTTP Payload Serialization Audit
# ---------------------------------------------------------------------------
def test_real_langfuse_sdk_exported_otlp_payload_contains_metadata_and_zero_canaries() -> None:
    """Inspect the ACTUAL serialized OTLP protobuf HTTP payload emitted by langfuse==5.3.0
    against a local loopback collector and verify:
    1. Global OTel TracerProvider is NOT mutated.
    2. Trace, agent, and generation spans are genuinely serialized & exported.
    3. ZERO PII, EN/MR/HI complaint text, JWTs, URLs, coords, real user/grievance UUIDs,
       or individual evidence references appear in the raw HTTP bytes or decoded protobuf."""
    global_provider_before = otel_trace.get_tracer_provider()
    captured_bodies: list[bytes] = []
    captured_paths: list[str] = []

    class _CaptureOTLPHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length) if length > 0 else b""
            captured_paths.append(self.path)
            captured_bodies.append(body)
            self.send_response(200)
            self.send_header("Content-Type", "application/x-protobuf")
            self.end_headers()
            self.wfile.write(b"")

        def log_message(self, format, *args):
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), _CaptureOTLPHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        lf_adapter = LangfuseObservabilityAdapter(
            public_key="pk-lf-real-sdk-audit",
            secret_key="sk-lf-real-sdk-audit",
            base_url=f"http://127.0.0.1:{port}",
            environment="ci-offline",
            timeout_seconds=2.0,
            flush_at=1,
            flush_interval_seconds=0.2,
            otel_compression="none",
        )
        assert lf_adapter.enabled is True
        # Global OTel provider must remain untouched!
        assert otel_trace.get_tracer_provider() is global_provider_before

        store = InMemoryAIAuditStore()
        audit_svc = AIAuditService(memory_store=store)
        orch = NyaySaathiOrchestrator(
            master_port=_catalog_master(),
            llm_client=_StubLLMClient(
                metrics=ModelGenerationMetrics(
                    model_name="qwen3:8b",
                    duration_ms=55,
                    input_token_count=256,
                    output_token_count=72,
                    fallback_used=False,
                )
            ),
            retrieval_port=_StubRetrievalPort(evidence_ref=CANARY_EVIDENCE_REF),
            incident_port=_StubIncidentPort(),
            checkpointer=MemorySaver(),
            audit_service=audit_svc,
            observability=lf_adapter,
        )
        scope = CallerScope(
            caller_id=CANARY_USER_UUID,
            role="CITIZEN",
            agent_id=AgentId.A01,
            case_id=CANARY_GRIEVANCE_UUID,
            trace_id="trace-realsdk-9900",
        )
        res = orch.start_workflow(
            track=WorkflowTrack.INTAKE_DRAFT,
            caller_scope=scope,
            raw_text=(
                f"{CANARY_NAME} {CANARY_EMAIL} {CANARY_PHONE} {CANARY_AADHAAR} "
                f"{CANARY_JWT} {CANARY_SIGNED_URL} {CANARY_COORDS} {CANARY_MARATHI} {CANARY_HINDI}"
            ),
            title="Water supply broken",
            category_id_hint="C001",
            taluka_hint="Nanded",
        )
        assert res.status == "AWAITING_CONFIRMATION"

        lf_adapter.flush()
        lf_adapter.shutdown()
    finally:
        server.shutdown()
        server.server_close()

    assert len(captured_bodies) >= 1
    assert any("/api/public/otel/v1/traces" in p for p in captured_paths)

    # Decode EVERY OTLP ExportTraceServiceRequest and inspect spans & raw bytes!
    span_names: list[str] = []
    all_decoded_text: list[str] = []
    for raw_body in captured_bodies:
        # Check raw wire bytes (decoded permissively) against every canary
        wire_text = raw_body.decode("utf-8", errors="ignore")
        _assert_no_canaries(wire_text)

        req_proto = ExportTraceServiceRequest()
        req_proto.ParseFromString(raw_body)
        for rs in req_proto.resource_spans:
            for ss in rs.scope_spans:
                for span in ss.spans:
                    span_names.append(span.name)
                    all_decoded_text.append(span.name)
                    for attr in span.attributes:
                        all_decoded_text.append(f"{attr.key}={attr.value}")

    combined = "\n".join(all_decoded_text)
    _assert_no_canaries(combined)
    assert "nyay.intake_draft" in span_names
    assert "A01.intake_extract" in span_names
    assert "A01.llm.intake_extract" in span_names
    assert "A02.master_policy_gate" in span_names
    assert "qwen3:8b" in combined
    assert "256" in combined
    assert "72" in combined
    assert "trace-realsdk-9900" in combined


def test_disabled_langfuse_makes_zero_network_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    """When LANGFUSE_ENABLED=false, zero sockets or HTTP calls are ever attempted."""
    import socket

    def _forbid_network(*args, **kwargs):
        raise AssertionError("Network call attempted while LANGFUSE_ENABLED=false!")

    monkeypatch.setattr(socket, "create_connection", _forbid_network)
    cfg = Settings(_env_file=None, langfuse_enabled=False)
    adapter = build_observability_adapter(cfg)
    assert isinstance(adapter, NoOpObservabilityAdapter)
    handle = adapter.start_trace(
        trace_id="trace-nonet-001",
        workflow_track="INTAKE_DRAFT",
        initiating_role="CITIZEN",
    )
    obs = adapter.start_agent_observation(handle, agent_id="A01", action="intake_extract")
    adapter.finish_agent_observation(obs, outcome="OK")
    adapter.finish_trace(handle, status="COMPLETED")
    adapter.flush()
    adapter.shutdown()


def test_audit_service_replay_idempotency_never_duplicates_events_or_sequence_numbers() -> None:
    store = InMemoryAIAuditStore()
    svc = AIAuditService(memory_store=store)
    run1 = svc.start_run(
        trace_id="trace-replay-001",
        initiating_role="CITIZEN",
        workflow_track="INTAKE_DRAFT",
        logical_run_key="thread-replay-001",
    )
    run2 = svc.start_run(
        trace_id="trace-replay-001",
        initiating_role="CITIZEN",
        workflow_track="INTAKE_DRAFT",
        logical_run_key="thread-replay-001",
    )
    assert run1.id == run2.id
    assert len(store.list_runs()) == 1

    ev1 = svc.record_agent_event(
        run_id=run1.id,
        event_key="step:1:A01:intake_extract",
        agent_id="A01",
        action="intake_extract",
        outcome="OK",
        confidence=0.9,
    )
    ev2 = svc.record_agent_event(
        run_id=run1.id,
        event_key="step:1:A01:intake_extract",
        agent_id="A01",
        action="intake_extract",
        outcome="OK",
        confidence=0.9,
    )
    assert ev1.id == ev2.id
    assert ev1.sequence_number == ev2.sequence_number
    events = svc.list_events(run1.id)
    assert [e.sequence_number for e in events] == [1, 2]


@pytest.mark.parametrize(
    ("synthetic_hex_id", "expect_hashed"),
    [
        ("a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4", False),
        ("8db787330931425697df7b9650161783", True),
    ],
)
def test_deterministic_logical_run_key_sanitization_and_multi_turn_correlation(
    monkeypatch: pytest.MonkeyPatch,
    synthetic_hex_id: str,
    expect_hashed: bool,
) -> None:
    """Verify privacy-safe logical_run_key sanitization for both normal 32-char hex IDs and
    the exact CI-triggering synthetic UUID hex (8db787330931425697df7b9650161783):
    - Privacy-triggering ID is transformed into its deterministic opaque `run-<24hex>` key
      and is never exposed raw in audit runs.
    - Initial intake (released path), clarification, confirmation, replay, and checkpoint resume
      all correlate cleanly to a single logical audit run with zero duplicates.
    """
    import hashlib
    import backend.app.services.ai_orchestration as ai_orch_mod

    expected_key = sanitize_logical_run_key(synthetic_hex_id)
    if expect_hashed:
        expected_opaque = (
            f"run-{hashlib.sha256(synthetic_hex_id.encode('utf-8')).hexdigest()[:24]}"
        )
        assert contains_forbidden_telemetry_pattern(synthetic_hex_id) is True
        assert expected_key == expected_opaque
        assert expected_key != synthetic_hex_id
    else:
        assert contains_forbidden_telemetry_pattern(synthetic_hex_id) is False
        assert expected_key == synthetic_hex_id

    # 1. Exercise execute_citizen_intake_released with deterministic thread_id
    master = _catalog_master()

    class _NoOpSession:
        def connection(self):
            class _Conn:
                def execute(self, *a, **kw):
                    return None

            return _Conn()

        def rollback(self) -> None:
            return None

        def close(self) -> None:
            return None

    monkeypatch.setattr(ai_orch_mod, "build_snapshot_master_from_repos", lambda *a, **kw: master)
    monkeypatch.setattr(ai_orch_mod, "RepositoryPolicyMasterAdapter", lambda *a, **kw: master)
    monkeypatch.setattr(ai_orch_mod, "PgVectorRetrievalSearchAdapter", lambda *a, **kw: _StubRetrievalPort())
    monkeypatch.setattr(ai_orch_mod, "GrievanceIncidentSearchAdapter", lambda *a, **kw: _StubIncidentPort())
    monkeypatch.setattr(ai_orch_mod, "get_shared_e5_embedder", lambda **kw: object())

    # Deterministic uuid4() sequence: first for scope.trace_id, second for thread_id
    fixed_thread_uuid = uuid.UUID(synthetic_hex_id)
    fixed_trace_uuid = uuid.UUID("a1a2a3a4-b1b2-4c1c-8d1d-e1e2e3e4e5e6")
    uuid_iter = iter([fixed_trace_uuid, fixed_thread_uuid])
    real_uuid4 = uuid.uuid4
    monkeypatch.setattr(
        ai_orch_mod.uuid,
        "uuid4",
        lambda: next(uuid_iter, real_uuid4()),
    )

    store_released = InMemoryAIAuditStore()
    audit_released = AIAuditService(memory_store=store_released)
    obs_released = InMemoryObservabilityAdapter()
    cp_released = MemorySaver()
    citizen = _citizen_ctx()

    resp = execute_citizen_intake_released(
        citizen,
        AIIntakeAnalyzeRequest(
            raw_text="Municipal water pipeline broken in Nanded taluka.",
            locale=PreferredLanguage.ENGLISH,
            title="Water pipeline broken",
            category_id_hint="C001",
            taluka_hint="Nanded",
        ),
        llm_client=_StubLLMClient(),
        session_factory=_NoOpSession,
        checkpointer=cp_released,
        audit_service=audit_released,
        observability=obs_released,
    )
    assert resp.thread_id == synthetic_hex_id
    assert len(store_released.list_runs()) == 1
    rel_run = store_released.list_runs()[0]
    assert rel_run.logical_run_key == expected_key
    if expect_hashed:
        assert rel_run.logical_run_key != synthetic_hex_id
        assert synthetic_hex_id not in json.dumps(rel_run.__dict__, default=str)

    # 2. Multi-turn correlation across initial intake -> clarification -> confirmation -> replay
    store_multi = InMemoryAIAuditStore()
    audit_multi = AIAuditService(memory_store=store_multi)
    obs_multi = InMemoryObservabilityAdapter()
    cp_multi = MemorySaver()
    orch = NyaySaathiOrchestrator(
        master_port=master,
        llm_client=_StubLLMClient(
            payload={
                "title": "Water leak",
                "category_id": None,  # triggers clarification
                "taluka_name": "Nanded",
                "location_description": "Station Road",
                "survival_risk_signal": False,
                "preferred_language": "en",
                "confidence": None,
            }
        ),
        retrieval_port=_StubRetrievalPort(),
        incident_port=_StubIncidentPort(),
        checkpointer=cp_multi,
        audit_service=audit_multi,
        observability=obs_multi,
    )
    scope = CallerScope(
        caller_id=str(citizen.user_id),
        role="CITIZEN",
        agent_id=AgentId.A01,
        trace_id="trace-corr-deterministic-01",
    )

    # Turn 1: initial intake pauses for clarification with exact synthetic_hex_id
    t1 = orch.start_workflow(
        track=WorkflowTrack.INTAKE_DRAFT,
        caller_scope=scope,
        raw_text="Water pipeline broken near Station Road in Nanded.",
        locale="en",
        requires_confirmation=True,
        thread_id=synthetic_hex_id,
    )
    assert t1.status == "CLARIFICATION_REQUIRED"
    assert len(store_multi.list_runs()) == 1
    run_after_t1 = store_multi.list_runs()[0]
    assert run_after_t1.logical_run_key == expected_key
    if expect_hashed:
        assert run_after_t1.logical_run_key != synthetic_hex_id

    # Replay start_run with identical raw synthetic_hex_id -> MUST resolve to same run (no duplicate!)
    replayed_run = audit_multi.start_run(
        trace_id=t1.trace_id,
        initiating_role="CITIZEN",
        workflow_track="INTAKE_DRAFT",
        logical_run_key=synthetic_hex_id,
    )
    assert replayed_run.id == run_after_t1.id
    assert len(store_multi.list_runs()) == 1

    # Turn 2: clarification + confirmation resumes SAME thread & SAME audit run
    t2 = orch.resume_confirmation(
        thread_id=synthetic_hex_id,
        caller_id=str(citizen.user_id),
        confirmed=True,
        clarifications={"category_id": "C001", "taluka_name": "Nanded"},
        caller_scope=scope,
    )
    assert t2.status == "COMPLETED"
    assert t2.submission_ready is True
    assert t2.trace_id == t1.trace_id
    assert len(store_multi.list_runs()) == 1
    final_events = store_multi.list_events_for_run(run_after_t1.id)
    assert [e.sequence_number for e in final_events] == list(range(1, len(final_events) + 1))
    ev_types = [e.event_type for e in final_events]
    assert "RUN_STARTED" in ev_types
    assert "RUN_PAUSED" in ev_types
    assert "RUN_RESUMED" in ev_types
    assert "CITIZEN_CONFIRMED" in ev_types
    assert "RUN_COMPLETED" in ev_types

