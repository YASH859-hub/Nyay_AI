"""Typed V9 contracts, ports, and server-derived CallerScope for agents A01-A06."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
import math
from typing import Any, Literal, Mapping, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, field_validator

from ...database.catalog import Catalog, Category
from ...repositories import CategoryRepository, DepartmentRepository, TalukaRepository
from ...repositories.pagination import MAX_PAGE_SIZE, PaginationRequest
from ...schemas.identity import PreferredLanguage


class AgentId(StrEnum):
    A01 = "A01"
    A02 = "A02"
    A03 = "A03"
    A04 = "A04"
    A05 = "A05"
    A06 = "A06"


class WorkflowTrack(StrEnum):
    INTAKE_DRAFT = "INTAKE_DRAFT"
    OFFICER_COPILOT = "OFFICER_COPILOT"
    RESOLUTION_REVIEW = "RESOLUTION_REVIEW"
    FULL_LIFECYCLE = "FULL_LIFECYCLE"


class CallerScope(BaseModel):
    """Server-derived caller authorization envelope matching docs/mcp-tools.md."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    caller_id: str = Field(min_length=1, repr=False)
    role: Literal["CITIZEN", "OFFICER", "SUPERVISOR", "ADMIN", "SYSTEM_AGENT"]
    agent_id: AgentId
    allowed_departments: tuple[str, ...] = ()
    department_roles: dict[str, Literal["OFFICER", "SUPERVISOR"]] = Field(
        default_factory=dict
    )
    allowed_talukas: tuple[str, ...] = ()
    include_sensitive: StrictBool = False
    case_id: str | None = Field(default=None, repr=False)
    trace_id: str = Field(min_length=1)

    def role_for_department(
        self, department_id: str
    ) -> Literal["OFFICER", "SUPERVISOR"] | None:
        return self.department_roles.get(department_id)

    def __repr__(self) -> str:
        return (
            "CallerScope(caller_id='<redacted>', "
            f"role={self.role!r}, "
            f"agent_id={self.agent_id.value!r}, "
            f"include_sensitive={self.include_sensitive!r}, "
            f"trace_id={self.trace_id!r})"
        )

    __str__ = __repr__

    def with_agent(self, agent_id: AgentId) -> "CallerScope":
        """Return a scoped view for a specific downstream agent without widening permissions."""
        return self.model_copy(update={"agent_id": agent_id})


class RedactedTraceEntry(BaseModel):
    """Non-PII AI_SYSTEM execution trace record emitted by each LangGraph node."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    step_index: StrictInt = Field(ge=1)
    agent_id: AgentId
    action: str = Field(min_length=1, max_length=100)
    outcome: Literal[
        "OK",
        "CLARIFICATION_REQUIRED",
        "HUMAN_REVIEW",
        "CONFIRMATION_REQUIRED",
        "ABSTAINED",
        "VETOED",
        "FALLBACK",
        "DENIED",
    ]
    abstained: StrictBool = False
    policy_rules: tuple[str, ...] = ()
    evidence_refs: tuple[str, ...] = ()
    summary_redacted: str = Field(min_length=1, max_length=300)
    trace_id: str = Field(min_length=1)
    timestamp_utc: datetime


class Agent01Extraction(BaseModel):
    """Structured multilingual intake slots produced by Agent A01."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    title: str | None = None
    description_redacted: str | None = None
    category_id: str | None = None
    taluka_name: str | None = None
    preferred_language: PreferredLanguage = PreferredLanguage.MARATHI
    location_description_redacted: str | None = None
    survival_risk_signal: bool | None = None
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    missing_fields: tuple[str, ...] = ()
    clarification_questions: tuple[str, ...] = ()
    needs_clarification: StrictBool = False
    model_name: str = Field(min_length=1)
    fallback_used: StrictBool = False


class Agent02PolicyAssessment(BaseModel):
    """Deterministic master-table policy decision produced by Agent A02."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    decision: Literal["HUMAN_REVIEW", "REQUIRES_ACTION_VERIFICATION"]
    rules: tuple[str, ...]
    category_id: str | None = None
    category_name: str | None = None
    department_id: str | None = None
    department_name: str | None = None
    default_assignee: str | None = None
    sla_days: int | None = None
    priority: str | None = None
    stored_priority: str | None = None
    effective_review_priority: str | None = None
    survival_risk_detected: StrictBool = False
    risk_conflict_detected: StrictBool = False
    is_sensitive: StrictBool = True
    identity_hiding: StrictBool = True
    auto_resolution_allowed: StrictBool = False
    hide_identity: StrictBool = True
    can_close: StrictBool = False
    policy_source: Literal["CURRENT_MASTER"] = "CURRENT_MASTER"


class HistoricalEvidenceItem(BaseModel):
    """Redacted historical precedent citation surfaced by Agent A03."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    grievance_id: str = Field(min_length=1)
    evidence_reference: str = Field(min_length=1)
    category_id: str = Field(min_length=1)
    department_id: str = Field(min_length=1)
    taluka: str = Field(min_length=1)
    score_type: Literal[
        "cosine_similarity",
        "rrf_rank_score",
        "rerank_score",
        "lexical_score",
    ] = "cosine_similarity"
    score: float
    ranking_score: float | None = None
    cosine_similarity: float | None = None
    dense_rank: StrictInt | None = Field(default=None, ge=1)
    lexical_rank: StrictInt | None = Field(default=None, ge=1)
    retrieval_sources: tuple[str, ...] = ()
    why_relevant_redacted: str = Field(min_length=1, max_length=300)

    @field_validator("score", "ranking_score", "cosine_similarity")
    @classmethod
    def _ensure_finite_score(cls, value: float | None) -> float | None:
        if value is not None and not math.isfinite(float(value)):
            raise ValueError("Retrieval score must be finite.")
        return value


class Agent03EvidencePackage(BaseModel):
    """Bounded historical evidence package; abstains when below threshold."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    backend_available: StrictBool = True
    results: tuple[HistoricalEvidenceItem, ...] = ()
    abstained: StrictBool = True
    reason: str | None = "insufficient_evidence"
    untrusted_data_notice: Literal["HISTORICAL_DATA_ONLY_NON_AUTHORITATIVE"] = (
        "HISTORICAL_DATA_ONLY_NON_AUTHORITATIVE"
    )

    @field_validator("results")
    @classmethod
    def check_bounded_results(
        cls, value: tuple[HistoricalEvidenceItem, ...]
    ) -> tuple[HistoricalEvidenceItem, ...]:
        if len(value) > 15:
            raise ValueError("Agent A03 evidence results cannot exceed 15 items.")
        return value


class Agent04IncidentCandidates(BaseModel):
    """Active-case recurrence candidates for review only (never auto-merged)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    backend_available: StrictBool = True
    abstained: StrictBool = False
    reason: str | None = None
    candidate_incident_id: str | None = None
    matching_factors: tuple[str, ...] = ()
    differences: tuple[str, ...] = ()
    days_window: StrictInt = Field(default=14, ge=1, le=90)
    member_grievance_refs: tuple[str, ...] = ()
    duplicate_retry_count: StrictInt = Field(default=0, ge=0)
    review_recommendation: Literal["NONE", "SUPERVISOR_CLUSTER_REVIEW"] = "NONE"
    preserves_individual_rights: StrictBool = True
    auto_merged: StrictBool = False


class Agent05QueueAssessment(BaseModel):
    """Department-scoped SLA & queue triage assessment produced by Agent A05."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    grievance_id: str | None = None
    department_id: str | None = None
    sla_days: int | None = None
    stored_priority: str | None = None
    effective_review_priority: str | None = None
    survival_risk_detected: StrictBool = False
    risk_conflict_detected: StrictBool = False
    is_overdue: StrictBool = False
    remaining_seconds: StrictInt = Field(default=0, ge=0)
    identity_hidden: StrictBool = True
    escalation_recommended: StrictBool = False
    requires_human_assignment: StrictBool = True
    case_verified_from_db: StrictBool = False
    assigned_officer_membership_id: str | None = None
    caller_department_role: str | None = None
    recommended_queue_lane: Literal[
        "STANDARD",
        "PRIORITY_ESCALATION",
        "SENSITIVE_SUPERVISOR",
    ] = "STANDARD"
    prediction_available: StrictBool = False
    deadline_risk: Literal["none", "warning", "overdue"] | None = None
    risk_level: Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"] | None = None
    prediction_reason: str | None = None
    historical_sample_size: StrictInt = Field(default=0, ge=0)
    fallback_used: StrictBool = False
    late_fraction: float | None = None
    median_resolution_days: float | None = None


class ResolutionStepItem(BaseModel):
    """Single actionable resolution step synthesized by Agent A06."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    step_number: StrictInt = Field(ge=1, le=10)
    title: str = Field(min_length=1, max_length=160)
    detail: str = Field(min_length=1, max_length=500)
    responsible_party: str = Field(min_length=1, max_length=100)


class Agent06ResolutionVerification(BaseModel):
    """Resolution verification & citizen accountability guard produced by Agent A06."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    grievance_id: str | None = None
    proposal_status: Literal[
        "READY_FOR_CITIZEN_REVIEW",
        "REQUIRES_HUMAN_REVIEW",
        "BLOCKED_SENSITIVE_AUTO_CLOSE",
        "INSUFFICIENT_EVIDENCE",
    ]
    proposed_action_redacted: str = Field(min_length=1, max_length=400)
    evidence_refs: tuple[str, ...] = ()
    requires_human_review: StrictBool = True
    requires_citizen_confirmation: StrictBool = True
    can_close: StrictBool = False
    dispute_rights_preserved: StrictBool = True
    case_verified_from_db: StrictBool = False
    resolution_cycle: int | None = None
    reopening_count: int = 0
    latest_feedback_decision: str | None = None
    veto_reasons: tuple[str, ...] = ()
    problem_assessment: str | None = Field(default=None, max_length=1000)
    resolution_steps: tuple[ResolutionStepItem, ...] = ()
    citizen_next_steps: tuple[str, ...] = ()
    preventive_measures: tuple[str, ...] = ()
    estimated_timeline_note: str | None = Field(default=None, max_length=500)
    synthesis_mode: Literal["LLM_GROUNDED", "DETERMINISTIC_PLAYBOOK"] = (
        "DETERMINISTIC_PLAYBOOK"
    )


@runtime_checkable
class PolicyMasterPort(Protocol):
    """Read-only port for reading the current authoritative category/department/taluka master."""

    def get_category(self, category_id: str) -> Category | None: ...

    def get_department_name(self, department_id: str) -> str | None: ...

    def list_category_summaries(self) -> tuple[dict[str, str], ...]: ...

    def list_taluka_names(self) -> tuple[str, ...]: ...

    def is_valid_taluka(self, taluka_name: str) -> bool: ...


@runtime_checkable
class RetrievalSearchPort(Protocol):
    """Scoped historical retrieval port (Agent A03)."""

    def search_historical_evidence(
        self,
        *,
        query_redacted: str,
        locale: str,
        category_id: str | None,
        taluka_name: str | None,
        top_k: int,
        scope: CallerScope,
    ) -> Agent03EvidencePackage: ...


@runtime_checkable
class IncidentSearchPort(Protocol):
    """Scoped active-case incident clustering port (Agent A04)."""

    def find_active_candidates(
        self,
        *,
        query_redacted: str,
        category_id: str | None,
        taluka_name: str | None,
        days_window: int,
        scope: CallerScope,
        department_id: str | None = None,
        location_description: str | None = None,
        source_metadata: Mapping[str, Any] | None = None,
    ) -> Agent04IncidentCandidates: ...


class CatalogPolicyMasterAdapter:
    """In-memory PolicyMasterPort backed by the validated synthetic catalog & talukas."""

    DEFAULT_TALUKAS: tuple[str, ...] = (
        "Ardhapur",
        "Bhokar",
        "Biloli",
        "Degloor",
        "Dharmabad",
        "Hadgaon",
        "Himayatnagar",
        "Kandhar",
        "Kinwat",
        "Loha",
        "Mahur",
        "Mudkhed",
        "Mukhed",
        "Naigaon",
        "Nanded",
        "Umri",
    )

    def __init__(self, catalog: Catalog, talukas: tuple[str, ...] | None = None) -> None:
        self._catalog = catalog
        self._talukas = talukas or self.DEFAULT_TALUKAS
        self._taluka_lookup = {name.casefold(): name for name in self._talukas}

    def get_category(self, category_id: str) -> Category | None:
        return self._catalog.categories.get(category_id.strip())

    def get_department_name(self, department_id: str) -> str | None:
        return self._catalog.departments.get(department_id.strip())

    def list_category_summaries(self) -> tuple[dict[str, str], ...]:
        return tuple(
            {
                "category_id": cat.category_id,
                "category": cat.category,
                "subcategory": cat.subcategory,
            }
            for cat in self._catalog.categories.values()
        )

    def list_taluka_names(self) -> tuple[str, ...]:
        return self._talukas

    def is_valid_taluka(self, taluka_name: str) -> bool:
        return taluka_name.strip().casefold() in self._taluka_lookup

    def normalize_taluka(self, taluka_name: str) -> str | None:
        return self._taluka_lookup.get(taluka_name.strip().casefold())


class RepositoryPolicyMasterAdapter:
    """Database-backed PolicyMasterPort reading current live master tables."""

    def __init__(
        self,
        category_repo: CategoryRepository,
        department_repo: DepartmentRepository,
        taluka_repo: TalukaRepository,
    ) -> None:
        self._category_repo = category_repo
        self._department_repo = department_repo
        self._taluka_repo = taluka_repo

    def get_category(self, category_id: str) -> Category | None:
        row = self._category_repo.get_by_id(category_id)
        if row is None:
            return None
        return Category(
            category_id=row.category_id,
            category=row.category,
            subcategory=row.subcategory,
            responsible_department_id=row.responsible_department_id,
            default_assignee=row.default_assignee,
            sla_days=row.sla_days,
            sensitive=bool(row.sensitive),
            identity_hiding=bool(row.identity_hiding),
            auto_resolution_allowed=bool(row.auto_resolution_allowed),
            default_priority=row.default_priority,
            policy_note=row.policy_note,
        )

    def get_department_name(self, department_id: str) -> str | None:
        row = self._department_repo.get_by_id(department_id)
        return row.department_name if row is not None else None

    def list_category_summaries(self) -> tuple[dict[str, str], ...]:
        summaries: list[dict[str, str]] = []
        page = 1
        while True:
            result = self._category_repo.list_all(
                pagination=PaginationRequest(page=page, page_size=MAX_PAGE_SIZE)
            )
            for item in result.items:
                summaries.append(
                    {
                        "category_id": item.category_id,
                        "category": item.category,
                        "subcategory": item.subcategory,
                    }
                )
            if not result.has_next:
                break
            page += 1
        return tuple(summaries)

    def list_taluka_names(self) -> tuple[str, ...]:
        names: list[str] = []
        page = 1
        while True:
            result = self._taluka_repo.list_all(
                PaginationRequest(page=page, page_size=MAX_PAGE_SIZE)
            )
            names.extend(item.name for item in result.items)
            if not result.has_next:
                break
            page += 1
        return tuple(names)

    def is_valid_taluka(self, taluka_name: str) -> bool:
        return self._taluka_repo.exists(taluka_name.strip())


def build_snapshot_master_from_repos(
    category_repo: CategoryRepository,
    department_repo: DepartmentRepository,
    taluka_repo: TalukaRepository,
) -> CatalogPolicyMasterAdapter:
    """Load an immutable master-catalogue snapshot so DB sessions close before LLM inference."""
    categories: dict[str, Category] = {}
    page = 1
    while True:
        cat_page = category_repo.list_all(
            pagination=PaginationRequest(page=page, page_size=MAX_PAGE_SIZE)
        )
        for row in cat_page.items:
            categories[row.category_id] = Category(
                category_id=row.category_id,
                category=row.category,
                subcategory=row.subcategory,
                responsible_department_id=row.responsible_department_id,
                default_assignee=row.default_assignee,
                sla_days=row.sla_days,
                sensitive=bool(row.sensitive),
                identity_hiding=bool(row.identity_hiding),
                auto_resolution_allowed=bool(row.auto_resolution_allowed),
                default_priority=row.default_priority,
                policy_note=row.policy_note,
            )
        if not cat_page.has_next:
            break
        page += 1

    departments: dict[str, str] = {}
    page = 1
    while True:
        dept_page = department_repo.list_all(
            pagination=PaginationRequest(page=page, page_size=MAX_PAGE_SIZE)
        )
        for row in dept_page.items:
            departments[row.department_id] = row.department_name
        if not dept_page.has_next:
            break
        page += 1

    talukas: list[str] = []
    page = 1
    while True:
        taluka_page = taluka_repo.list_all(
            PaginationRequest(page=page, page_size=MAX_PAGE_SIZE)
        )
        talukas.extend(row.name for row in taluka_page.items)
        if not taluka_page.has_next:
            break
        page += 1

    return CatalogPolicyMasterAdapter(
        Catalog(categories=categories, departments=departments, history_count=0),
        talukas=tuple(talukas),
    )
