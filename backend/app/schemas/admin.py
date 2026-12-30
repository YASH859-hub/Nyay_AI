"""Pydantic v2 contracts for District Administrator governance, staff, and analytics APIs."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, field_validator


def _strip_required_reason(value: str) -> str:
    cleaned = value.strip()
    if len(cleaned) < 5:
        raise ValueError("Reason must be at least 5 characters.")
    if len(cleaned) > 500:
        raise ValueError("Reason must not exceed 500 characters.")
    return cleaned


class AdminMembershipItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    membership_id: UUID
    department_id: str
    department_name: str | None = None
    department_role: Literal["OFFICER", "SUPERVISOR"]
    is_active: bool
    active_assigned_count: int = 0
    created_at: datetime
    updated_at: datetime


class AdminStaffSummaryItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    user_id: UUID
    display_name: str | None = None
    platform_role: Literal["CITIZEN", "STAFF", "ADMIN"]
    preferred_language: str
    taluka_name: str | None = None
    is_active: bool
    memberships: tuple[AdminMembershipItem, ...] = ()
    assigned_grievances: int = 0
    pending_grievances: int = 0
    in_progress_grievances: int = 0
    resolved_grievances: int = 0
    overdue_grievances: int = 0
    created_at: datetime
    updated_at: datetime


class AdminStaffListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    items: tuple[AdminStaffSummaryItem, ...]
    page: int
    page_size: int
    total_items: int
    total_pages: int


class AdminStaffWorkloadItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    grievance_id: UUID
    tracking_number: str
    title: str
    department_id: str
    status: str
    priority: str
    sla_due_at: datetime
    is_overdue: bool
    assigned_at: datetime


class AdminStaffWorkloadResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    user_id: UUID
    display_name: str | None = None
    platform_role: str
    is_active: bool
    total_active_assignments: int
    pending_count: int
    in_progress_count: int
    resolved_count: int
    overdue_count: int
    active_items: tuple[AdminStaffWorkloadItem, ...] = ()


class AdminStaffDetailResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    profile: AdminStaffSummaryItem
    recent_assignments: tuple[AdminStaffWorkloadItem, ...] = ()


class AdminCreateMembershipRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    department_id: str = Field(min_length=1, max_length=100)
    department_role: Literal["OFFICER", "SUPERVISOR"]
    is_active: StrictBool = True
    reason: str = Field(min_length=5, max_length=500)

    _validate_reason = field_validator("reason")(_strip_required_reason)


class AdminUpdateMembershipRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    department_id: str | None = Field(default=None, min_length=1, max_length=100)
    department_role: Literal["OFFICER", "SUPERVISOR"] | None = None
    is_active: StrictBool | None = None
    reason: str = Field(min_length=5, max_length=500)

    _validate_reason = field_validator("reason")(_strip_required_reason)


class AdminUpdateStaffStatusRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    is_active: StrictBool
    reason: str = Field(min_length=5, max_length=500)

    _validate_reason = field_validator("reason")(_strip_required_reason)


class AdminAssignGrievanceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    officer_membership_id: UUID
    assignment_reason: str = Field(min_length=5, max_length=500)
    expected_version: StrictInt = Field(ge=1)

    _validate_reason = field_validator("assignment_reason")(_strip_required_reason)


class AdminReassignGrievanceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    officer_membership_id: UUID
    reason: str = Field(min_length=5, max_length=500)
    expected_version: StrictInt = Field(ge=1)

    _validate_reason = field_validator("reason")(_strip_required_reason)


class AdminDashboardKpis(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    total_grievances: int
    pending_action: int
    in_progress: int
    resolved_closed: int
    overdue_grievances: int
    escalated_cases: int
    awaiting_human_review: int
    active_staff: int


class AdminSlaOverview(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    within_sla: int
    due_soon: int
    overdue: int
    escalated: int
    compliance_percentage: float


class AdminDepartmentPerformanceItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    department_id: str
    department_name: str
    jurisdiction_type: str | None = None
    total_grievances: int = 0
    pending_count: int = 0
    in_progress_count: int = 0
    resolved_closed_count: int = 0
    overdue_count: int = 0
    reopened_count: int = 0
    compliance_percentage: float = 100.0
    active_officers: int = 0
    active_supervisors: int = 0


class AdminOfficerWorkloadItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    membership_id: UUID
    user_id: UUID
    display_name: str
    department_id: str
    department_name: str
    department_role: str
    active_count: int
    pending_count: int
    in_progress_count: int
    overdue_count: int
    resolved_count: int


class AdminGrievanceListItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    grievance_id: UUID
    tracking_number: str
    title: str
    category_id: str
    category_name: str | None = None
    department_id: str
    department_name: str | None = None
    taluka_name: str
    priority: str
    status: str
    sla_days: int
    sla_due_at: datetime
    submitted_at: datetime
    version: int
    is_overdue: bool
    is_due_soon: bool
    is_sensitive: bool
    identity_hiding: bool
    human_review_required: bool
    assigned_officer_membership_id: UUID | None = None
    assigned_officer_name: str | None = None
    citizen_display_name: str | None = None
    policy_version: str | None = None
    escalation_level: str | None = None


class AdminGrievanceListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    items: tuple[AdminGrievanceListItem, ...]
    page: int
    page_size: int
    total_items: int
    total_pages: int


class AdminTimelineEventItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    event_id: UUID
    event_type: str
    previous_status: str | None = None
    new_status: str
    actor_type: str
    occurred_at: datetime
    metadata: dict[str, Any] = {}


class AdminAssignmentHistoryItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    assignment_id: UUID
    department_id: str
    officer_membership_id: UUID
    officer_name: str | None = None
    assigned_by_role: str
    assigned_by_label: str
    assigned_at: datetime
    assignment_reason: str | None = None
    is_active: bool
    ended_at: datetime | None = None
    end_reason: str | None = None


class AdminResolutionHistoryItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    resolution_id: UUID
    resolution_cycle: int
    public_summary: str
    resolved_at: datetime
    resolved_within_sla: bool


class AdminReopeningHistoryItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    reopening_id: UUID
    reopening_sequence: int
    reason_redacted: str
    reopened_at: datetime


class AdminEvidenceItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    attachment_id: UUID
    grievance_id: UUID
    tracking_number: str | None = None
    department_id: str | None = None
    evidence_type: str
    upload_status: str
    mime_type: str
    file_size_bytes: int
    width: int
    height: int
    caption_redacted: str | None = None
    created_at: datetime
    human_verification_required: bool = True


class AdminTaskItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    task_id: UUID
    task_key: str
    grievance_id: UUID
    tracking_number: str | None = None
    title_redacted: str
    department_id: str
    owner_role: str
    status: str
    is_required: bool
    deadline_at: datetime
    transfers_locked: bool
    human_intervention_required: bool
    progress_count: int
    version: int
    updated_at: datetime


class AdminFollowupItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    followup_id: UUID
    grievance_id: UUID
    tracking_number: str | None = None
    department_id: str | None = None
    followup_type: str
    status: str
    reminder_count: int
    maximum_reminders: int
    urgency_level: str
    response_due_at: datetime | None = None
    last_reminder_at: datetime | None = None
    next_reminder_at: datetime | None = None
    human_intervention_required: bool
    created_at: datetime


class AdminGrievanceDetailResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    grievance: AdminGrievanceListItem
    description_redacted: str
    location_description_redacted: str | None = None
    original_language: str
    updated_at: datetime
    events: tuple[AdminTimelineEventItem, ...] = ()
    assignments: tuple[AdminAssignmentHistoryItem, ...] = ()
    resolutions: tuple[AdminResolutionHistoryItem, ...] = ()
    reopenings: tuple[AdminReopeningHistoryItem, ...] = ()
    evidence: tuple[AdminEvidenceItem, ...] = ()
    tasks: tuple[AdminTaskItem, ...] = ()
    followups: tuple[AdminFollowupItem, ...] = ()
    eligible_officers: tuple[AdminOfficerWorkloadItem, ...] = ()


class AdminAssignmentActionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    grievance_id: UUID
    tracking_number: str
    assignment_id: UUID
    department_id: str
    officer_membership_id: UUID
    officer_display_name: str | None = None
    status: str
    version: int
    assigned_by_role: str = "ADMIN"
    assigned_at: datetime


class AdminAssignmentsOverviewResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    unassigned_count: int
    assigned_count: int
    unassigned_grievances: tuple[AdminGrievanceListItem, ...] = ()
    assigned_grievances: tuple[AdminGrievanceListItem, ...] = ()
    officer_workloads: tuple[AdminOfficerWorkloadItem, ...] = ()
    recent_reassignments: tuple[AdminAssignmentHistoryItem, ...] = ()


class AdminAuditLogItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    actor_user_id: UUID
    actor_display_name: str | None = None
    action: str
    target_entity_type: str
    target_entity_id: str
    reason: str
    previous_state: dict[str, Any] = {}
    new_state: dict[str, Any] = {}
    outcome: str
    correlation_id: str
    occurred_at: datetime


class AdminAuditLogListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    items: tuple[AdminAuditLogItem, ...]
    page: int
    page_size: int
    total_items: int
    total_pages: int
    audit_table_available: bool = True


class AdminActivePolicySummary(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    policy_version: str
    policy_revision: str
    activated_at: datetime | None = None
    category_count: int = 0
    department_count: int = 0
    field_count: int = 0


class AdminDashboardResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    generated_at: datetime
    kpis: AdminDashboardKpis
    sla_overview: AdminSlaOverview
    recent_grievances: tuple[AdminGrievanceListItem, ...] = ()
    department_performance: tuple[AdminDepartmentPerformanceItem, ...] = ()
    officer_workload: tuple[AdminOfficerWorkloadItem, ...] = ()
    immediate_intervention: tuple[AdminGrievanceListItem, ...] = ()
    recently_reopened: tuple[AdminGrievanceListItem, ...] = ()
    active_policy: AdminActivePolicySummary | None = None
    recent_audit_logs: tuple[AdminAuditLogItem, ...] = ()


class AdminAgentMetricItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    agent_id: str
    agent_name: str
    executions: int = 0
    successes: int = 0
    failures: int = 0
    fallbacks: int = 0
    human_review_flags: int = 0
    avg_latency_ms: float | None = None


class AdminSecurityEventItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    event_id: UUID
    trace_id: str
    event_type: str
    outcome: str
    reason_code: str | None = None
    grievance_id: UUID | None = None
    occurred_at: datetime


class AdminAIMonitoringResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    generated_at: datetime
    telemetry_available: bool = True
    total_runs: int = 0
    llm_provider: str
    embedding_provider: str
    location_enabled: bool
    langfuse_enabled: bool
    agent_metrics: tuple[AdminAgentMetricItem, ...] = ()
    security_events: tuple[AdminSecurityEventItem, ...] = ()


class AdminBreakdownItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    label: str
    count: int
    overdue_count: int = 0
    resolved_count: int = 0


class AdminAnalyticsResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    generated_at: datetime
    kpis: AdminDashboardKpis
    sla_overview: AdminSlaOverview
    by_department: tuple[AdminDepartmentPerformanceItem, ...] = ()
    by_status: tuple[AdminBreakdownItem, ...] = ()
    by_priority: tuple[AdminBreakdownItem, ...] = ()
    by_taluka: tuple[AdminBreakdownItem, ...] = ()


class AdminNotificationItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    outbox_id: UUID
    event_id: str
    event_type: str
    grievance_id: UUID | None = None
    recipient_alias: str
    preferred_language: str
    template: str
    is_sensitive_masked: bool
    delivery_statuses: dict[str, str] = {}
    created_at: datetime


class AdminNotificationListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    items: tuple[AdminNotificationItem, ...]
    page: int
    page_size: int
    total_items: int
    total_pages: int


class AdminDepartmentListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    items: tuple[AdminDepartmentPerformanceItem, ...]


class AdminEscalationListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    items: tuple[AdminGrievanceListItem, ...]
    page: int
    page_size: int
    total_items: int
    total_pages: int
    overdue_count: int = 0
    reopened_count: int = 0
    critical_count: int = 0
    human_review_count: int = 0


class AdminTaskListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    items: tuple[AdminTaskItem, ...]
    page: int
    page_size: int
    total_items: int
    total_pages: int
    blocked_count: int = 0
    loop_locked_count: int = 0
    table_available: bool = True


class AdminFollowupListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    items: tuple[AdminFollowupItem, ...]
    page: int
    page_size: int
    total_items: int
    total_pages: int
    human_intervention_count: int = 0
    table_available: bool = True


class AdminEvidenceListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    items: tuple[AdminEvidenceItem, ...]
    page: int
    page_size: int
    total_items: int
    total_pages: int
    table_available: bool = True
