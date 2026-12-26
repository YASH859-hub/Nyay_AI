from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
import uuid

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app.api.auth_dependencies import get_current_user
from backend.app.api.v1.ai import get_ai_orchestration_service
from backend.app.core.config import Settings
from backend.app.core.exceptions import AuthorizationError
from backend.app.database.catalog import load_catalog
from backend.app.intelligence.llm import (
    DisabledLLMClient,
    LLMOutputValidationError,
    LLMUnavailableError,
    OllamaQwenClient,
    build_llm_client,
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
    redact_text,
)
from backend.app.main import app
from backend.app.schemas.ai import AIIntakeAnalyzeRequest
from backend.app.schemas.auth import (
    AuthenticatedUserContext,
    DepartmentMembershipSummary,
)
from backend.app.schemas.identity import (
    DepartmentRole,
    PlatformRole,
    PreferredLanguage,
)
from backend.app.services.ai_orchestration import (
    AIOrchestrationService,
    reset_shared_ai_checkpointer,
)


def _master_adapter() -> CatalogPolicyMasterAdapter:
    return CatalogPolicyMasterAdapter(load_catalog())


def _sample_categories():
    catalog = load_catalog()
    routine = next(
        c
        for c in catalog.categories.values()
        if not c.sensitive and not c.identity_hiding and c.auto_resolution_allowed
    )
    sensitive = next(
        c for c in catalog.categories.values() if c.sensitive and c.identity_hiding
    )
    return routine, sensitive


def _citizen_context(user_id: uuid.UUID | None = None) -> AuthenticatedUserContext:
    return AuthenticatedUserContext(
        user_id=user_id or uuid.uuid4(),
        platform_role=PlatformRole.CITIZEN,
        preferred_language=PreferredLanguage.MARATHI,
        taluka_name="Hadgaon",
        display_name="Test Citizen",
        is_active=True,
        department_memberships=(),
    )


def _staff_context(
    *,
    department_id: str,
    role: DepartmentRole = DepartmentRole.OFFICER,
) -> AuthenticatedUserContext:
    return AuthenticatedUserContext(
        user_id=uuid.uuid4(),
        platform_role=PlatformRole.STAFF,
        preferred_language=PreferredLanguage.ENGLISH,
        taluka_name=None,
        display_name="Staff Reviewer",
        is_active=True,
        department_memberships=(
            DepartmentMembershipSummary(
                department_id=department_id,
                department_role=role,
            ),
        ),
    )


class _FakeLLMClient:
    def __init__(self, payload: dict[str, object]) -> None:
        self._payload = payload

    @property
    def model_name(self) -> str:
        return "qwen3:8b-mock"

    def extract_structured(self, *, system_prompt: str, user_prompt: str, schema):
        assert "NEVER decide policy flags" in system_prompt
        return schema.model_validate(self._payload)


class _FakeRetrievalPort:
    def __init__(self, *, items: tuple[HistoricalEvidenceItem, ...] = ()) -> None:
        self._items = items
        self.recorded_top_k: int | None = None
        self.recorded_scope: CallerScope | None = None

    def search_historical_evidence(
        self,
        *,
        query_redacted: str,
        locale: str,
        category_id: str | None,
        taluka_name: str | None,
        top_k: int,
        scope: CallerScope,
    ) -> Agent03EvidencePackage:
        self.recorded_top_k = top_k
        self.recorded_scope = scope
        if not self._items:
            return Agent03EvidencePackage(
                results=(),
                abstained=True,
                reason="insufficient_evidence",
            )
        return Agent03EvidencePackage(
            results=self._items[:top_k],
            abstained=False,
            reason=None,
        )


class _FakeIncidentPort:
    def __init__(self, member_refs: tuple[str, ...] = ()) -> None:
        self._member_refs = member_refs

    def find_active_candidates(
        self,
        *,
        query_redacted: str,
        category_id: str | None,
        taluka_name: str | None,
        days_window: int,
        scope: CallerScope,
    ) -> Agent04IncidentCandidates:
        return Agent04IncidentCandidates(
            candidate_incident_id="INC-CLUSTER-01" if self._member_refs else None,
            matching_factors=("same_category", "same_taluka") if self._member_refs else (),
            differences=("distinct_households",),
            days_window=days_window,
            member_grievance_refs=self._member_refs,
            review_recommendation="SUPERVISOR_CLUSTER_REVIEW" if self._member_refs else "NONE",
            preserves_individual_rights=False,  # Deliberately test that A04 enforces True
            auto_merged=True,  # Deliberately test that A04 enforces False
        )


def test_pii_redaction_strips_emails_ids_phones_jwts_and_db_urls():
    raw = (
        "Contact citizen@example.com or +91 9876543210 Aadhaar 1234-5678-9012 "
        "PAN ABCDE1234F Bearer eyJhbGciOiJFUzI1NiJ9.payload.sig "
        "postgresql://admin:secret@db.local:5432/nyay"
    )
    cleaned = redact_text(raw)
    for forbidden in (
        "citizen@example.com",
        "9876543210",
        "1234-5678-9012",
        "ABCDE1234F",
        "eyJhbGciOiJFUzI1NiJ9",
        "postgresql://",
        "secret",
    ):
        assert forbidden not in cleaned
    assert "[REDACTED_EMAIL]" in cleaned
    assert "[REDACTED_ID]" in cleaned
    assert "[REDACTED_NUMBER]" in cleaned
    assert "[REDACTED_SECRET]" in cleaned


def test_ollama_qwen_client_structured_extraction_and_error_handling():
    captured_requests: list[dict[str, object]] = []

    def handler_ok(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured_requests.append(body)
        return httpx.Response(
            200,
            json={
                "message": {
                    "role": "assistant",
                    "content": '<think>reasoning</think>\n{"title": "Street light broken", "confidence": 0.94}',
                }
            },
        )

    from pydantic import BaseModel

    class _Out(BaseModel):
        title: str
        confidence: float

    client = OllamaQwenClient(
        base_url="http://127.0.0.1:11434",
        model="qwen3:8b",
        transport=httpx.MockTransport(handler_ok),
    )
    parsed = client.extract_structured(
        system_prompt="Extract slots.",
        user_prompt="Street light broken in Hadgaon",
        schema=_Out,
    )
    assert parsed.title == "Street light broken"
    assert parsed.confidence == 0.94
    assert captured_requests[0]["model"] == "qwen3:8b"
    assert captured_requests[0]["think"] is False
    assert captured_requests[0]["options"] == {"temperature": 0}

    bad_json_client = OllamaQwenClient(
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(200, json={"message": {"content": "not json"}})
        )
    )
    with pytest.raises(LLMOutputValidationError):
        bad_json_client.extract_structured(system_prompt="s", user_prompt="u", schema=_Out)

    down_client = OllamaQwenClient(
        transport=httpx.MockTransport(lambda _req: httpx.Response(503))
    )
    with pytest.raises(LLMUnavailableError):
        down_client.extract_structured(system_prompt="s", user_prompt="u", schema=_Out)

    disabled = build_llm_client(Settings(_env_file=None, llm_provider="disabled"))
    assert isinstance(disabled, DisabledLLMClient)


def test_langgraph_intake_interrupt_clarification_and_explicit_confirmation():
    routine, _ = _sample_categories()
    master = _master_adapter()
    orchestrator = NyaySaathiOrchestrator(
        master_port=master,
        llm_client=DisabledLLMClient(),
        retrieval_port=_FakeRetrievalPort(),
        incident_port=_FakeIncidentPort(("NYAY-2026-23456789ABCD",)),
    )
    scope = CallerScope(
        caller_id="citizen-1",
        role="CITIZEN",
        agent_id=AgentId.A01,
        trace_id="trace-intake-001",
    )

    # Start with missing category & taluka while LLM is disabled -> pauses for clarification
    first = orchestrator.start_workflow(
        track=WorkflowTrack.INTAKE_DRAFT,
        caller_scope=scope,
        raw_text="Water supply pipeline has been leaking near main chowk citizen@example.com 9876543210.",
        locale="mr",
        title="पाणीपुरवठा गळती तक्रार",
    )
    assert first.status == "CLARIFICATION_REQUIRED"
    assert first.submission_ready is False
    assert first.human_review_required is True
    assert first.a01 is not None
    assert first.a01.fallback_used is True
    assert "category_id" in first.a01.missing_fields
    assert "taluka_name" in first.a01.missing_fields
    assert "[REDACTED_EMAIL]" in (first.a01.description_redacted or "")
    assert "citizen@example.com" not in json.dumps(first.model_dump(mode="json"))
    assert first.a02 is not None and "R3_UNKNOWN_CATEGORY" in first.a02.rules
    assert first.a03 is not None and first.a03.abstained is True
    assert first.a04 is not None
    assert first.a04.preserves_individual_rights is True
    assert first.a04.auto_merged is False

    # Cross-user resume must be rejected
    with pytest.raises(AuthorizationError):
        orchestrator.resume_confirmation(
            thread_id=first.thread_id,
            caller_id="citizen-attacker",
            confirmed=True,
        )

    # Citizen supplies clarifications AND explicitly confirms -> master is rechecked
    resumed = orchestrator.resume_confirmation(
        thread_id=first.thread_id,
        caller_id="citizen-1",
        confirmed=True,
        clarifications={
            "category_id": routine.category_id,
            "taluka_name": "Hadgaon",
            "survival_risk": False,
        },
    )
    assert resumed.status == "COMPLETED"
    assert resumed.submission_ready is True
    assert resumed.a02 is not None
    assert resumed.a02.category_id == routine.category_id
    assert resumed.a02.department_id == routine.responsible_department_id
    assert resumed.a02.sla_days == routine.sla_days
    assert resumed.a02.can_close is False


def test_langgraph_intake_decline_never_submits():
    routine, _ = _sample_categories()
    orchestrator = NyaySaathiOrchestrator(
        master_port=_master_adapter(),
        llm_client=_FakeLLMClient(
            {
                "title": "Routine sanitation delay",
                "category_id": routine.category_id,
                "taluka_name": "Hadgaon",
                "preferred_language": "en",
                "survival_risk_signal": False,
                "confidence": 0.95,
            }
        ),
    )
    scope = CallerScope(
        caller_id="citizen-2",
        role="CITIZEN",
        agent_id=AgentId.A01,
        trace_id="trace-decline-001",
    )

    paused = orchestrator.start_workflow(
        track=WorkflowTrack.INTAKE_DRAFT,
        caller_scope=scope,
        raw_text="Garbage collection missed in ward 4 for three days.",
        locale="en",
    )
    assert paused.status == "AWAITING_CONFIRMATION"
    assert paused.submission_ready is False
    assert paused.interrupt_payload is not None
    assert paused.a02 is not None and paused.a02.decision == "REQUIRES_ACTION_VERIFICATION"

    declined = orchestrator.resume_confirmation(
        thread_id=paused.thread_id,
        caller_id="citizen-2",
        confirmed=False,
    )
    assert declined.status == "DECLINED"
    assert declined.submission_ready is False
    assert declined.halted_reason == "CITIZEN_DECLINED_CONFIRMATION"


def test_all_six_agents_full_lifecycle_and_sensitive_auto_close_veto():
    _, sensitive = _sample_categories()
    retrieval = _FakeRetrievalPort(
        items=(
            HistoricalEvidenceItem(
                grievance_id="GRV-00008",
                evidence_reference="history:GRV-00008",
                category_id=sensitive.category_id,
                department_id=sensitive.responsible_department_id,
                taluka="Hadgaon",
                score_type="cosine_similarity",
                score=0.91,
                why_relevant_redacted="Matches non-identifying precedent metadata.",
            ),
        )
    )
    orchestrator = NyaySaathiOrchestrator(
        master_port=_master_adapter(),
        llm_client=_FakeLLMClient(
            {
                "title": "Sensitive safety escalation case",
                "category_id": sensitive.category_id,
                "taluka_name": "Hadgaon",
                "preferred_language": "en",
                "survival_risk_signal": True,
                "confidence": 0.99,
            }
        ),
        retrieval_port=retrieval,
        incident_port=_FakeIncidentPort(("NYAY-2026-23456789ABCD", "NYAY-2026-3456789ABCDE")),
    )
    scope = CallerScope(
        caller_id="supervisor-1",
        role="SUPERVISOR",
        agent_id=AgentId.A01,
        allowed_departments=(sensitive.responsible_department_id,),
        include_sensitive=False,
        trace_id="trace-full-001",
    )

    result = orchestrator.start_workflow(
        track=WorkflowTrack.FULL_LIFECYCLE,
        caller_scope=scope,
        raw_text="Urgent sensitive distress incident requiring immediate protection.",
        locale="en",
        existing_grievance_id="00000000-0000-4000-8000-000000000001",
        existing_status="IN_PROGRESS",
        submitted_at=datetime.now(UTC) - timedelta(days=1),
        sla_due_at=datetime.now(UTC) + timedelta(hours=4),
        proposed_resolution_summary="Attempted resolution proposal for supervisor review.",
        top_k=99,
        requires_confirmation=False,
    )

    assert result.status == "COMPLETED"
    seen_agents = [entry.agent_id for entry in result.trace]
    assert seen_agents == [
        AgentId.A01,
        AgentId.A02,
        AgentId.A03,
        AgentId.A04,
        AgentId.A05,
        AgentId.A06,
    ]
    assert retrieval.recorded_top_k == 15  # Bounded k <= 15 enforced
    assert result.a02 is not None
    assert "R1_SENSITIVE" in result.a02.rules
    assert "R2_SURVIVAL" in result.a02.rules
    assert "R5_HIDE_IDENTITY" in result.a02.rules
    assert result.a02.priority == "CRITICAL"
    assert result.a02.can_close is False
    assert result.a04 is not None
    assert result.a04.review_recommendation == "SUPERVISOR_CLUSTER_REVIEW"
    assert result.a04.auto_merged is False
    assert result.a04.preserves_individual_rights is True
    assert result.a05 is not None
    assert result.a05.recommended_queue_lane == "SENSITIVE_SUPERVISOR"
    assert result.a05.identity_hidden is True
    assert result.a05.escalation_recommended is True
    assert result.a06 is not None
    assert result.a06.proposal_status == "BLOCKED_SENSITIVE_AUTO_CLOSE"
    assert result.a06.can_close is False
    assert result.a06.dispute_rights_preserved is True
    assert "SENSITIVE_CASE_AUTO_CLOSE_FORBIDDEN" in result.a06.veto_reasons


def test_a03_denies_citizen_include_sensitive_and_a05_enforces_department_scope():
    routine, _ = _sample_categories()
    orchestrator = NyaySaathiOrchestrator(
        master_port=_master_adapter(),
        retrieval_port=_FakeRetrievalPort(),
    )

    # Citizen attempting include_sensitive=True must be denied by A03
    res_cit = orchestrator.start_workflow(
        track=WorkflowTrack.RESOLUTION_REVIEW,
        caller_scope=CallerScope(
            caller_id="cit-1",
            role="CITIZEN",
            agent_id=AgentId.A03,
            include_sensitive=True,
            trace_id="trace-sec-01",
        ),
        raw_text="Trying to read sensitive precedents.",
        category_id_hint=routine.category_id,
    )
    assert res_cit.a03 is not None
    assert res_cit.a03.abstained is True
    assert res_cit.a03.reason == "sensitive_scope_denied_for_citizen"

    # Officer from another department must be halted by A05 jurisdiction guard
    res_staff = orchestrator.start_workflow(
        track=WorkflowTrack.OFFICER_COPILOT,
        caller_scope=CallerScope(
            caller_id="officer-other",
            role="OFFICER",
            agent_id=AgentId.A05,
            allowed_departments=("D999",),
            trace_id="trace-sec-02",
        ),
        raw_text="Cross-department access probe.",
        category_id_hint=routine.category_id,
    )
    assert res_staff.status == "HALTED"
    assert res_staff.halted_reason == "DEPARTMENT_SCOPE_DENIED"
    assert res_staff.a05 is None


def test_client_policy_spoof_rejected_and_ai_api_rbac_end_to_end():
    routine, _ = _sample_categories()
    # Client cannot pass policy/department/sensitive overrides
    with pytest.raises(Exception):
        AIIntakeAnalyzeRequest.model_validate(
            {
                "raw_text": "Pipeline leak in Hadgaon",
                "department_id": "D001",
                "is_sensitive": False,
            }
        )

    reset_shared_ai_checkpointer()
    master = _master_adapter()
    citizen = _citizen_context()
    other_citizen = _citizen_context()
    staff = _staff_context(department_id=routine.responsible_department_id)

    try:
        with TestClient(app) as client:
            # Unauthenticated fails closed with 401
            unauth = client.post(
                "/api/v1/ai/intake/analyze",
                json={"raw_text": "Water leak in Hadgaon village road."},
            )
            assert unauth.status_code == 401

            app.dependency_overrides[get_ai_orchestration_service] = lambda: AIOrchestrationService(
                master_port=master,
                llm_client=_FakeLLMClient(
                    {
                        "title": "Water pipe leak near school",
                        "category_id": routine.category_id,
                        "taluka_name": "Hadgaon",
                        "preferred_language": "en",
                        "survival_risk_signal": False,
                        "confidence": 0.93,
                    }
                ),
            )

            app.dependency_overrides[get_current_user] = lambda: citizen
            # Citizen cannot invoke staff copilot
            forbidden_copilot = client.post(
                "/api/v1/ai/copilot/analyze",
                json={"category_id": routine.category_id, "raw_text": "Review queue item"},
            )
            assert forbidden_copilot.status_code == 403

            analyzed = client.post(
                "/api/v1/ai/intake/analyze",
                json={"raw_text": "Water pipe leak near school in Hadgaon."},
            )
            assert analyzed.status_code == 200
            body = analyzed.json()
            assert body["status"] == "AWAITING_CONFIRMATION"
            assert body["submission_ready"] is False
            assert body["a02"]["department_id"] == routine.responsible_department_id
            thread_id = body["thread_id"]

            # Another citizen cannot confirm this thread
            app.dependency_overrides[get_current_user] = lambda: other_citizen
            hijack = client.post(
                f"/api/v1/ai/intake/{thread_id}/confirm",
                json={"confirmed": True},
            )
            assert hijack.status_code == 403

            # Owner citizen confirms -> COMPLETED
            app.dependency_overrides[get_current_user] = lambda: citizen
            confirmed = client.post(
                f"/api/v1/ai/intake/{thread_id}/confirm",
                json={"confirmed": True},
            )
            assert confirmed.status_code == 200
            confirmed_body = confirmed.json()
            assert confirmed_body["status"] == "COMPLETED"
            assert confirmed_body["submission_ready"] is True

            # Staff copilot allowed for matching department officer
            app.dependency_overrides[get_current_user] = lambda: staff
            copilot = client.post(
                "/api/v1/ai/copilot/analyze",
                json={
                    "track": "OFFICER_COPILOT",
                    "category_id": routine.category_id,
                    "taluka_name": "Hadgaon",
                    "raw_text": "Inspect routine backlog status.",
                },
            )
            assert copilot.status_code == 200
            copilot_body = copilot.json()
            assert copilot_body["status"] == "COMPLETED"
            assert copilot_body["a05"]["department_id"] == routine.responsible_department_id
    finally:
        app.dependency_overrides.clear()
        reset_shared_ai_checkpointer()
