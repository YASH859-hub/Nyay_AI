from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
import uuid

from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import MemorySaver

from backend.app.api.auth_dependencies import get_current_user, require_citizen_released, require_staff
from backend.app.api.dependencies import get_reference_db
from backend.app.api.v1.ai import get_ai_orchestration_service, get_citizen_intake_runner
from backend.app.database.catalog import load_catalog
from backend.app.intelligence.llm import DisabledLLMClient, LLMUnavailableError
from backend.app.intelligence.orchestration import (
    Agent03EvidencePackage,
    Agent04IncidentCandidates,
    CallerScope,
    CatalogPolicyMasterAdapter,
    HistoricalEvidenceItem,
    WorkflowTrack,
)
from backend.app.main import app
from backend.app.schemas.ai import AIIntakeAnalyzeRequest, CitizenAIIntakeResponse
from backend.app.schemas.auth import AuthenticatedUserContext, DepartmentMembershipSummary
from backend.app.schemas.identity import DepartmentRole, PlatformRole, PreferredLanguage
from backend.app.services.ai_orchestration import AIOrchestrationService, _project_citizen_response

FORBIDDEN_CITIZEN_KEYS = frozenset(
    {
        "a02",
        "a03",
        "a04",
        "a05",
        "a06",
        "trace",
        "rules",
        "decision",
        "grievance_id",
        "evidence_reference",
        "why_relevant_redacted",
        "candidate_incident_id",
        "member_grievance_refs",
        "matching_factors",
        "differences",
        "review_recommendation",
        "ranking_score",
        "cosine_similarity",
        "dense_rank",
        "lexical_rank",
        "retrieval_sources",
        "interrupt_payload",
        "halted_reason",
    }
)

CANARY_STRINGS = (
    "HIST-CANARY-9001",
    "Approved repair by Ramesh Sharma at Ward 4",
    "INC-CANARY-777",
    "GRV-PEER-CANARY-01",
    "SUPERVISOR_CLUSTER_REVIEW",
    "R4_HIGH_CONFIDENCE",
    "R1_ROUTINE",
)


def _master() -> CatalogPolicyMasterAdapter:
    return CatalogPolicyMasterAdapter(load_catalog())


def _routine_and_sensitive():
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


def _citizen_user() -> AuthenticatedUserContext:
    return AuthenticatedUserContext(
        user_id=uuid.uuid4(),
        platform_role=PlatformRole.CITIZEN,
        preferred_language=PreferredLanguage.ENGLISH,
        taluka_name="Hadgaon",
        display_name="Privacy Citizen",
        is_active=True,
        department_memberships=(),
    )


def _staff_user(department_id: str) -> AuthenticatedUserContext:
    return AuthenticatedUserContext(
        user_id=uuid.uuid4(),
        platform_role=PlatformRole.STAFF,
        preferred_language=PreferredLanguage.ENGLISH,
        taluka_name="Hadgaon",
        display_name="Staff Reviewer",
        is_active=True,
        department_memberships=(
            DepartmentMembershipSummary(
                department_id=department_id,
                department_role=DepartmentRole.SUPERVISOR,
            ),
        ),
    )


class _CanaryRetrievalPort:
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
        return Agent03EvidencePackage(
            backend_available=True,
            results=(
                HistoricalEvidenceItem(
                    grievance_id="HIST-CANARY-9001",
                    evidence_reference="HIST-CANARY-9001",
                    category_id=category_id or "C001",
                    department_id="D001",
                    taluka=taluka_name or "Hadgaon",
                    score_type="cosine_similarity",
                    score=0.91,
                    ranking_score=0.91,
                    cosine_similarity=0.91,
                    dense_rank=1,
                    retrieval_sources=("dense",),
                    why_relevant_redacted=(
                        "Matched pump breakdown; Approved repair by Ramesh Sharma at Ward 4"
                    ),
                ),
            ),
            abstained=False,
            reason=None,
        )


class _EmptyRetrievalPort:
    def search_historical_evidence(self, **kwargs: Any) -> Agent03EvidencePackage:
        return Agent03EvidencePackage(backend_available=True, results=(), abstained=True, reason="no_matches")


class _CanaryIncidentPort:
    def find_active_candidates(self, **kwargs: Any) -> Agent04IncidentCandidates:
        return Agent04IncidentCandidates(
            backend_available=True,
            abstained=False,
            candidate_incident_id="INC-CANARY-777",
            matching_factors=("same_taluka", "same_facility"),
            differences=("different_reporter",),
            days_window=14,
            member_grievance_refs=("GRV-PEER-CANARY-01",),
            duplicate_retry_count=1,
            review_recommendation="SUPERVISOR_CLUSTER_REVIEW",
            preserves_individual_rights=True,
            auto_merged=False,
        )


class _EmptyIncidentPort:
    def find_active_candidates(self, **kwargs: Any) -> Agent04IncidentCandidates:
        return Agent04IncidentCandidates(
            backend_available=True,
            abstained=True,
            reason="no_active_candidates",
            days_window=14,
            review_recommendation="NONE",
        )


class _StaticLLM:
    model_name = "test-static-llm"

    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def extract_structured(self, *, system_prompt: str, user_prompt: str, schema: type[Any]) -> Any:
        return schema.model_validate(self._payload)


class _FailingLLM:
    model_name = "test-failing-llm"

    def extract_structured(self, **kwargs: Any) -> Any:
        raise LLMUnavailableError("simulated offline fallback")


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


def _assert_no_leaks(payload: dict[str, Any], raw_body: str) -> None:
    keys = _collect_keys(payload)
    leaked_keys = keys & FORBIDDEN_CITIZEN_KEYS
    assert not leaked_keys, f"Forbidden internal keys leaked to citizen: {leaked_keys}"
    for canary in CANARY_STRINGS:
        assert canary not in raw_body, f"Canary string {canary!r} leaked to citizen payload"


def _build_citizen_service(
    *,
    retrieval_port: Any,
    incident_port: Any,
    llm_client: Any,
    checkpointer: MemorySaver,
) -> AIOrchestrationService:
    return AIOrchestrationService(
        master_port=_master(),
        llm_client=llm_client,
        retrieval_port=retrieval_port,
        incident_port=incident_port,
        checkpointer=checkpointer,
    )


def _dummy_db():
    yield None


def test_citizen_intake_endpoints_block_all_internal_evidence_rules_and_traces() -> None:
    routine, sensitive = _routine_and_sensitive()
    citizen = _citizen_user()
    checkpointer = MemorySaver()
    service = _build_citizen_service(
        retrieval_port=_CanaryRetrievalPort(),
        incident_port=_CanaryIncidentPort(),
        llm_client=_StaticLLM(
            {
                "title": "Water pump failure in Hadgaon",
                "category_id": routine.category_id,
                "taluka_name": "Hadgaon",
                "preferred_language": "en",
                "survival_risk_signal": False,
                "confidence": 0.92,
                "clarification_questions": [],
            }
        ),
        checkpointer=checkpointer,
    )

    app.dependency_overrides[get_reference_db] = _dummy_db
    app.dependency_overrides[get_current_user] = lambda: citizen
    app.dependency_overrides[require_citizen_released] = lambda: citizen
    app.dependency_overrides[get_ai_orchestration_service] = lambda: service
    app.dependency_overrides[get_citizen_intake_runner] = (
        lambda: lambda user, req: service.analyze_citizen_intake(user, req)
    )

    try:
        client = TestClient(app)

        # 1. Populated A03/A04 during initial analyze -> AWAITING_CONFIRMATION
        resp = client.post(
            "/api/v1/ai/intake/analyze",
            json={
                "raw_text": "Water pump has failed in Hadgaon Ward 2 since Monday.",
                "locale": "en",
                "category_id_hint": routine.category_id,
                "taluka_hint": "Hadgaon",
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "AWAITING_CONFIRMATION"
        assert body["requires_confirmation"] is True
        assert body["draft"]["category_id"] == routine.category_id
        assert body["draft"]["category_name"] == f"{routine.category} - {routine.subcategory}"
        assert body["clarification"]["draft_preview"]["category_name"] == f"{routine.category} - {routine.subcategory}"
        _assert_no_leaks(body, resp.text)

        thread_id = body["thread_id"]

        # 2. Confirm completion (post-A03/A04/A05/A06 full pipeline)
        confirm_resp = client.post(
            f"/api/v1/ai/intake/{thread_id}/confirm",
            json={"confirmed": True},
        )
        assert confirm_resp.status_code == 200
        confirm_body = confirm_resp.json()
        assert confirm_body["status"] == "COMPLETED"
        assert confirm_body["submission_ready"] is True
        _assert_no_leaks(confirm_body, confirm_resp.text)

        # 3. Decline flow
        resp2 = client.post(
            "/api/v1/ai/intake/analyze",
            json={
                "raw_text": "Handpump is leaking badly in Hadgaon bazar.",
                "locale": "en",
                "category_id_hint": routine.category_id,
                "taluka_hint": "Hadgaon",
            },
        )
        assert resp2.status_code == 200
        tid2 = resp2.json()["thread_id"]
        decl_resp = client.post(
            f"/api/v1/ai/intake/{tid2}/confirm",
            json={"confirmed": False},
        )
        assert decl_resp.status_code == 200
        decl_body = decl_resp.json()
        assert decl_body["status"] == "DECLINED"
        assert decl_body["submission_ready"] is False
        _assert_no_leaks(decl_body, decl_resp.text)

        # 4. Clarification loop (missing taluka)
        clar_service = _build_citizen_service(
            retrieval_port=_CanaryRetrievalPort(),
            incident_port=_CanaryIncidentPort(),
            llm_client=DisabledLLMClient(),
            checkpointer=MemorySaver(),
        )
        app.dependency_overrides[get_ai_orchestration_service] = lambda: clar_service
        app.dependency_overrides[get_citizen_intake_runner] = (
            lambda: lambda user, req: clar_service.analyze_citizen_intake(user, req)
        )
        clar_resp = client.post(
            "/api/v1/ai/intake/analyze",
            json={"raw_text": "Road has big potholes causing trouble.", "locale": "en"},
        )
        assert clar_resp.status_code == 200
        clar_body = clar_resp.json()
        assert clar_body["requires_clarification"] is True
        _assert_no_leaks(clar_body, clar_resp.text)

        # 5. Fallback LLM unavailable
        fb_service = _build_citizen_service(
            retrieval_port=_CanaryRetrievalPort(),
            incident_port=_CanaryIncidentPort(),
            llm_client=_FailingLLM(),
            checkpointer=MemorySaver(),
        )
        app.dependency_overrides[get_ai_orchestration_service] = lambda: fb_service
        app.dependency_overrides[get_citizen_intake_runner] = (
            lambda: lambda user, req: fb_service.analyze_citizen_intake(user, req)
        )
        fb_resp = client.post(
            "/api/v1/ai/intake/analyze",
            json={
                "raw_text": "Corruption demand for certificate in Hadgaon.",
                "locale": "en",
                "category_id_hint": sensitive.category_id,
                "taluka_hint": "Hadgaon",
            },
        )
        assert fb_resp.status_code == 200
        fb_body = fb_resp.json()
        assert fb_body["draft"]["fallback_used"] is True
        assert fb_body["human_review_required"] is True
        _assert_no_leaks(fb_body, fb_resp.text)

        # 6. Empty A03/A04 still conforms to strict schema
        empty_service = _build_citizen_service(
            retrieval_port=_EmptyRetrievalPort(),
            incident_port=_EmptyIncidentPort(),
            llm_client=DisabledLLMClient(),
            checkpointer=MemorySaver(),
        )
        app.dependency_overrides[get_ai_orchestration_service] = lambda: empty_service
        app.dependency_overrides[get_citizen_intake_runner] = (
            lambda: lambda user, req: empty_service.analyze_citizen_intake(user, req)
        )
        emp_resp = client.post(
            "/api/v1/ai/intake/analyze",
            json={
                "raw_text": "Streetlight is out in Hadgaon main square.",
                "title": "Streetlight outage in Hadgaon",
                "locale": "en",
                "category_id_hint": routine.category_id,
                "taluka_hint": "Hadgaon",
            },
        )
        assert emp_resp.status_code == 200
        emp_parsed = CitizenAIIntakeResponse.model_validate(emp_resp.json())
        assert emp_parsed.status == "AWAITING_CONFIRMATION"
        _assert_no_leaks(emp_resp.json(), emp_resp.text)
    finally:
        app.dependency_overrides.clear()


def test_staff_copilot_retains_permitted_a03_and_a04_evidence() -> None:
    routine, _ = _routine_and_sensitive()
    staff = _staff_user(routine.responsible_department_id)
    service = _build_citizen_service(
        retrieval_port=_CanaryRetrievalPort(),
        incident_port=_CanaryIncidentPort(),
        llm_client=DisabledLLMClient(),
        checkpointer=MemorySaver(),
    )

    app.dependency_overrides[get_reference_db] = _dummy_db
    app.dependency_overrides[get_current_user] = lambda: staff
    app.dependency_overrides[require_staff] = lambda: staff
    app.dependency_overrides[get_ai_orchestration_service] = lambda: service

    try:
        client = TestClient(app)
        resp = client.post(
            "/api/v1/ai/copilot/analyze",
            json={
                "track": WorkflowTrack.OFFICER_COPILOT.value,
                "raw_text": "Broken water pump in Hadgaon.",
                "locale": "en",
                "category_id": routine.category_id,
                "taluka_name": "Hadgaon",
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["a02"]["category_name"] == f"{routine.category} - {routine.subcategory}"
        assert body["a03"]["results"][0]["grievance_id"] == "HIST-CANARY-9001"
        assert body["a04"]["candidate_incident_id"] == "INC-CANARY-777"
        assert body["a04"]["member_grievance_refs"] == ["GRV-PEER-CANARY-01"]
        assert body["a04"]["review_recommendation"] == "SUPERVISOR_CLUSTER_REVIEW"
        assert body["a05"] is not None
    finally:
        app.dependency_overrides.clear()
