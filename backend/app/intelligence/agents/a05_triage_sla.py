"""Agent A05 — Department-Scoped SLA Risk & Officer Queue Assessment."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any, Literal

from ...services.grievance_policy import compute_sla_metrics
from ..orchestration.contracts import Agent05QueueAssessment, AgentId
from ..orchestration.state import NyaySaathiGraphState
from ..prediction.deadline import CohortCase
from .common import make_trace_entry, resolve_caller_scope
from .prediction import predict_deadline


def _parse_datetime(raw: object) -> datetime | None:
    if isinstance(raw, datetime):
        parsed = raw
    elif isinstance(raw, str) and raw.strip():
        try:
            parsed = datetime.fromisoformat(raw.strip())
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _build_cohort_cases(raw_cohort: Any) -> tuple[CohortCase, ...]:
    if not raw_cohort or not isinstance(raw_cohort, Sequence) or isinstance(raw_cohort, (str, bytes)):
        return ()
    cases: list[CohortCase] = []
    for item in raw_cohort:
        if isinstance(item, CohortCase):
            cases.append(item)
        elif isinstance(item, dict):
            sub = _parse_datetime(item.get("submitted_at"))
            res = _parse_datetime(item.get("resolved_at"))
            sla = item.get("sla_days")
            if sub is not None and res is not None and isinstance(sla, int) and sla > 0:
                cases.append(CohortCase(submitted_at=sub, resolved_at=res, sla_days=sla))
    return tuple(cases)


def run_a05_triage_sla(
    state: NyaySaathiGraphState,
    *,
    prediction_fn: Callable[..., Any] | None = None,
    cohort: Sequence[CohortCase | dict[str, Any]] | None = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Compute SLA status, queue lane, and advisory deadline risk without mutating stored priority."""
    scope = resolve_caller_scope(state, AgentId.A05)
    a01 = state.get("a01") or {}
    a02 = state.get("a02") or {}
    verified_case = state.get("verified_case") or {}

    department_id = verified_case.get("department_id") or a02.get("department_id")
    sla_days = verified_case.get("sla_days") or a02.get("sla_days")
    stored_priority = (
        str(verified_case["priority"])
        if verified_case.get("priority")
        else a02.get("stored_priority")
    )
    risk_conflict = bool(
        state.get("risk_conflict_detected")
        or a02.get("risk_conflict_detected")
    )
    survival_risk_detected = bool(
        risk_conflict
        or state.get("survival_risk_detected")
        or state.get("survival_risk_hint") is True
        or a01.get("survival_risk_signal") is True
        or a02.get("survival_risk_detected")
        or "R2_SURVIVAL" in (a02.get("rules") or ())
    )
    effective_review_priority = (
        "CRITICAL"
        if survival_risk_detected
        else (stored_priority or a02.get("effective_review_priority") or a02.get("priority"))
    )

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

    now = now_utc.astimezone(UTC) if now_utc is not None else datetime.now(UTC)
    submitted_at = _parse_datetime(verified_case.get("submitted_at") or state.get("submitted_at"))
    sla_due_at = _parse_datetime(verified_case.get("sla_due_at") or state.get("sla_due_at"))
    existing_status = str(
        verified_case.get("status") or state.get("existing_status") or "SUBMITTED"
    )
    is_closed = existing_status == "CLOSED"
    is_terminal = existing_status in {"RESOLVED", "CLOSED"}
    is_overdue = False
    remaining_seconds = 0

    if sla_due_at is not None:
        is_overdue, remaining_seconds = compute_sla_metrics(
            status=existing_status,
            sla_due_at=sla_due_at,
            now=now,
        )
    elif not is_terminal and isinstance(sla_days, int) and sla_days > 0:
        remaining_seconds = sla_days * 86400

    # FIX-09: Advisory Raj deadline prediction (never overrides deterministic SLA or authorizes actions).
    cohort_cases = _build_cohort_cases(cohort if cohort is not None else state.get("prediction_cohort"))
    active_predictor = prediction_fn or predict_deadline
    prediction_available = False
    deadline_risk: Literal["none", "warning", "overdue"] | None = None
    risk_level: Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"] | None = None
    prediction_reason: str | None = None
    historical_sample_size = 0
    prediction_fallback = False
    late_fraction: float | None = None
    median_resolution_days: float | None = None

    if is_closed:
        prediction_available = False
        prediction_fallback = False
        prediction_reason = "case_closed_no_reopen"
    elif submitted_at is None or not isinstance(sla_days, int) or sla_days <= 0:
        prediction_available = False
        prediction_fallback = True
        prediction_reason = "missing_authoritative_timestamp"
    else:
        try:
            pred = active_predictor(
                submitted_at=submitted_at,
                sla_days=sla_days,
                now=now,
                cohort=cohort_cases,
            )
            prediction_available = True
            deadline_risk = str(getattr(pred.alert, "value", pred.alert))  # type: ignore[assignment]
            historical_sample_size = int(pred.cohort_size)
            late_fraction = float(pred.late_fraction) if pred.late_fraction is not None else None
            median_resolution_days = float(pred.median_days) if pred.median_days is not None else None
            if historical_sample_size == 0:
                prediction_reason = "empty_historical_cohort"
            elif historical_sample_size < 5:
                prediction_reason = "insufficient_historical_sample"
            else:
                prediction_reason = "cohort_assessed"

            if survival_risk_detected or is_overdue or effective_review_priority == "CRITICAL":
                risk_level = "CRITICAL"
            elif deadline_risk == "warning" or (late_fraction is not None and late_fraction >= 0.5):
                risk_level = "HIGH"
            elif effective_review_priority == "HIGH":
                risk_level = "MEDIUM"
            else:
                risk_level = "LOW"
        except Exception:
            prediction_available = False
            prediction_fallback = True
            prediction_reason = "prediction_unavailable"

    escalation_recommended = bool(
        not is_closed
        and (
            is_overdue
            or survival_risk_detected
            or risk_conflict
            or effective_review_priority == "CRITICAL"
            or (not is_terminal and isinstance(remaining_seconds, int) and 0 < remaining_seconds <= 43200)
        )
    )
    if hide_identity:
        lane: Literal["STANDARD", "PRIORITY_ESCALATION", "SENSITIVE_SUPERVISOR"] = "SENSITIVE_SUPERVISOR"
    elif escalation_recommended:
        lane = "PRIORITY_ESCALATION"
    else:
        lane = "STANDARD"

    assessment = Agent05QueueAssessment(
        grievance_id=verified_case.get("grievance_id") or state.get("existing_grievance_id"),
        department_id=department_id,
        sla_days=sla_days if isinstance(sla_days, int) else None,
        stored_priority=stored_priority,
        effective_review_priority=effective_review_priority,
        survival_risk_detected=survival_risk_detected,
        risk_conflict_detected=risk_conflict,
        is_overdue=is_overdue,
        remaining_seconds=remaining_seconds,
        identity_hidden=hide_identity,
        escalation_recommended=escalation_recommended,
        requires_human_assignment=not is_closed,
        case_verified_from_db=bool(verified_case),
        assigned_officer_membership_id=verified_case.get("assigned_officer_membership_id"),
        caller_department_role=caller_dept_role or scope.role,
        recommended_queue_lane=lane,
        prediction_available=prediction_available,
        deadline_risk=deadline_risk,
        risk_level=risk_level,
        prediction_reason=prediction_reason,
        historical_sample_size=historical_sample_size,
        fallback_used=prediction_fallback,
        late_fraction=late_fraction,
        median_resolution_days=median_resolution_days,
    )

    trace_entry = make_trace_entry(
        state,
        agent_id=AgentId.A05,
        action="sla_queue_triage",
        outcome="HUMAN_REVIEW" if (escalation_recommended or hide_identity or survival_risk_detected) else "OK",
        summary=(
            f"lane={lane}; overdue={is_overdue}; hide_identity={hide_identity}; "
            f"survival_risk={survival_risk_detected}; pred_avail={prediction_available}; verified_db={bool(verified_case)}"
        ),
    )
    return {
        "a05": assessment.model_dump(mode="json"),
        "trace": [trace_entry],
    }
