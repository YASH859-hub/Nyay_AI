"""Agent A05 — Department-Scoped SLA Risk & Officer Queue Assessment."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from ...services.grievance_policy import compute_sla_metrics
from ..orchestration.contracts import Agent05QueueAssessment, AgentId
from ..orchestration.state import NyaySaathiGraphState
from .common import make_trace_entry, resolve_caller_scope


def _parse_datetime(raw: object) -> datetime | None:
    if isinstance(raw, datetime):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            return datetime.fromisoformat(raw.strip())
        except ValueError:
            return None
    return None


def run_a05_triage_sla(state: NyaySaathiGraphState) -> dict[str, Any]:
    """Compute SLA status and queue lane using verified DB records & per-department roles."""
    scope = resolve_caller_scope(state, AgentId.A05)
    a02 = state.get("a02") or {}
    verified_case = state.get("verified_case") or {}

    department_id = verified_case.get("department_id") or a02.get("department_id")
    sla_days = verified_case.get("sla_days") or a02.get("sla_days")
    priority = verified_case.get("priority") or a02.get("priority")
    is_sensitive = bool(
        verified_case.get("is_sensitive", False) or a02.get("is_sensitive", True)
    )
    identity_hiding = bool(
        verified_case.get("identity_hiding", False) or a02.get("identity_hiding", True)
    )
    hide_identity = bool(is_sensitive or identity_hiding)

    caller_dept_role: str | None = None
    if scope.role in {"OFFICER", "SUPERVISOR"}:
        caller_dept_role = (
            scope.role_for_department(department_id) if department_id else None
        )
        jurisdiction_denied = (
            not department_id
            or department_id not in scope.allowed_departments
            or (bool(scope.department_roles) and caller_dept_role is None)
        )
        if jurisdiction_denied:
            trace_entry = make_trace_entry(
                state,
                agent_id=AgentId.A05,
                action="sla_queue_triage",
                outcome="DENIED",
                summary="department jurisdiction check failed for staff scope",
            )
            return {
                "a05": None,
                "halted_reason": "DEPARTMENT_SCOPE_DENIED",
                "trace": [trace_entry],
            }

    sla_due_at = _parse_datetime(verified_case.get("sla_due_at") or state.get("sla_due_at"))
    existing_status = str(
        verified_case.get("status") or state.get("existing_status") or "SUBMITTED"
    )
    is_overdue = False
    remaining_seconds = 0

    if sla_due_at is not None:
        is_overdue, remaining_seconds = compute_sla_metrics(
            status=existing_status,
            sla_due_at=sla_due_at,
            now=datetime.now(UTC),
        )
    elif isinstance(sla_days, int) and sla_days > 0:
        remaining_seconds = sla_days * 86400

    escalation_recommended = bool(
        is_overdue
        or priority == "CRITICAL"
        or (isinstance(remaining_seconds, int) and 0 < remaining_seconds <= 43200)
    )
    if hide_identity:
        lane = "SENSITIVE_SUPERVISOR"
    elif escalation_recommended:
        lane = "PRIORITY_ESCALATION"
    else:
        lane = "STANDARD"

    assessment = Agent05QueueAssessment(
        grievance_id=verified_case.get("grievance_id") or state.get("existing_grievance_id"),
        department_id=department_id,
        sla_days=sla_days if isinstance(sla_days, int) else None,
        is_overdue=is_overdue,
        remaining_seconds=remaining_seconds,
        identity_hidden=hide_identity,
        escalation_recommended=escalation_recommended,
        requires_human_assignment=True,
        case_verified_from_db=bool(verified_case),
        assigned_officer_membership_id=verified_case.get("assigned_officer_membership_id"),
        caller_department_role=caller_dept_role or scope.role,
        recommended_queue_lane=lane,
    )

    trace_entry = make_trace_entry(
        state,
        agent_id=AgentId.A05,
        action="sla_queue_triage",
        outcome="HUMAN_REVIEW" if escalation_recommended or hide_identity else "OK",
        summary=(
            f"lane={lane}; overdue={is_overdue}; hide_identity={hide_identity}; "
            f"verified_db={bool(verified_case)}"
        ),
    )
    return {
        "a05": assessment.model_dump(mode="json"),
        "trace": [trace_entry],
    }
