from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
import uuid

from langgraph.checkpoint.memory import MemorySaver

from backend.app.database.catalog import load_catalog
from backend.app.intelligence.agents import (
    run_a02_policy,
    run_a05_triage_sla,
    run_a06_resolution,
)
from backend.app.intelligence.llm import DisabledLLMClient
from backend.app.intelligence.orchestration import (
    AgentId,
    CallerScope,
    CatalogPolicyMasterAdapter,
    NyaySaathiOrchestrator,
    WorkflowTrack,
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


def _staff_scope(dept_id: str) -> CallerScope:
    return CallerScope(
        caller_id=str(uuid.uuid4()),
        role="SUPERVISOR",
        agent_id=AgentId.A02,
        allowed_departments=(dept_id,),
        department_roles={dept_id: "SUPERVISOR"},
        allowed_talukas=(),
        include_sensitive=False,
        trace_id="trace-risk-staff",
    )


_CITIZEN_ID = str(uuid.uuid4())


def _citizen_scope() -> CallerScope:
    return CallerScope(
        caller_id=_CITIZEN_ID,
        role="CITIZEN",
        agent_id=AgentId.A01,
        allowed_departments=(),
        department_roles={},
        allowed_talukas=(),
        include_sensitive=False,
        trace_id="trace-risk-citizen",
    )


class _RiskLLM:
    model_name = "test-risk-llm"

    def __init__(self, *, survival_risk_signal: bool | None, category_id: str) -> None:
        self._risk = survival_risk_signal
        self._cat = category_id

    def extract_structured(self, *, system_prompt: str, user_prompt: str, schema: type[Any]) -> Any:
        return schema.model_validate(
            {
                "title": "Urgent water and power emergency",
                "category_id": self._cat,
                "taluka_name": "Hadgaon",
                "preferred_language": "en",
                "survival_risk_signal": self._risk,
                "confidence": 0.90,
                "clarification_questions": [],
            }
        )


def test_survival_risk_with_existing_medium_or_low_priority_escalates_without_mutating_stored_priority() -> None:
    master = _master()
    routine, _ = _routine_and_sensitive()
    orchestrator = NyaySaathiOrchestrator(
        master_port=master,
        llm_client=DisabledLLMClient(),
        checkpointer=MemorySaver(),
    )

    for stored_prio in ("MEDIUM", "LOW"):
        verified_case = {
            "grievance_id": str(uuid.uuid4()),
            "tracking_number": "GRV-2026-000101",
            "title": "Hospital water contamination emergency",
            "description_redacted": "Severely contaminated supply threatening ICU patients.",
            "category_id": routine.category_id,
            "department_id": routine.responsible_department_id,
            "taluka_name": "Hadgaon",
            "status": "ASSIGNED",
            "priority": stored_prio,
            "sla_days": routine.sla_days,
            "is_sensitive": False,
            "identity_hiding": False,
            "submitted_at": datetime.now(UTC) - timedelta(days=1),
            "sla_due_at": datetime.now(UTC) + timedelta(days=4),
        }
        res = orchestrator.start_workflow_with_verified_case(
            thread_id=f"risk-{stored_prio}-{uuid.uuid4()}",
            track=WorkflowTrack.FULL_LIFECYCLE,
            caller_scope=_staff_scope(routine.responsible_department_id),
            verified_case=verified_case,
            survival_risk_hint=True,
            citizen_confirmed=True,
            requires_confirmation=False,
        )
        assert res.a02 is not None
        assert res.a02.stored_priority == stored_prio
        assert res.a02.priority == stored_prio  # DB stored priority preserved untouched
        assert res.a02.effective_review_priority == "CRITICAL"
        assert res.a02.survival_risk_detected is True
        assert res.a02.decision == "HUMAN_REVIEW"
        assert res.human_review_required is True

        assert res.a05 is not None
        assert res.a05.stored_priority == stored_prio
        assert res.a05.effective_review_priority == "CRITICAL"
        assert res.a05.survival_risk_detected is True
        assert res.a05.escalation_recommended is True

        assert res.a06 is not None
        assert res.a06.can_close is False
        assert res.a06.requires_human_review is True
        assert "SURVIVAL_RISK_REQUIRES_HUMAN_REVIEW" in res.a06.veto_reasons


def test_model_positive_risk_with_false_client_hint_triggers_conflict_and_critical_review() -> None:
    master = _master()
    routine, _ = _routine_and_sensitive()
    orchestrator = NyaySaathiOrchestrator(
        master_port=master,
        llm_client=_RiskLLM(survival_risk_signal=True, category_id=routine.category_id),
        checkpointer=MemorySaver(),
    )
    tid = f"conflict-{uuid.uuid4()}"
    r1 = orchestrator.start_workflow(
        thread_id=tid,
        track=WorkflowTrack.INTAKE_DRAFT,
        caller_scope=_citizen_scope(),
        raw_text="No food or medical water supply in Hadgaon shelter for 4 days.",
        locale="en",
        category_id_hint=routine.category_id,
        taluka_hint="Hadgaon",
        survival_risk_hint=False,
    )
    assert r1.status == "AWAITING_CONFIRMATION"
    assert r1.a02 is not None
    assert r1.a02.risk_conflict_detected is True
    assert r1.a02.survival_risk_detected is True
    assert r1.a02.effective_review_priority == "CRITICAL"
    assert "R3_RISK_SIGNAL_CONFLICT" in r1.a02.rules


def test_positive_prior_risk_survives_subsequent_clarification_even_if_false_sent() -> None:
    master = _master()
    routine, _ = _routine_and_sensitive()
    orchestrator = NyaySaathiOrchestrator(
        master_port=master,
        llm_client=_RiskLLM(survival_risk_signal=True, category_id=routine.category_id),
        checkpointer=MemorySaver(),
    )
    tid = f"sticky-{uuid.uuid4()}"
    r1 = orchestrator.start_workflow(
        thread_id=tid,
        track=WorkflowTrack.INTAKE_DRAFT,
        caller_scope=_citizen_scope(),
        raw_text="Patient facing life threat due to power loss in Hadgaon.",
        locale="en",
        category_id_hint=routine.category_id,
        taluka_hint="Hadgaon",
        survival_risk_hint=True,
    )
    assert r1.status == "AWAITING_CONFIRMATION"

    # Clarification resume tries to set survival_risk=False
    r2 = orchestrator.resume_confirmation(
        thread_id=tid,
        caller_id=_CITIZEN_ID,
        confirmed=True,
        clarifications={"survival_risk": False},
    )
    assert r2.a02 is not None
    assert r2.a02.survival_risk_detected is True
    assert r2.a02.risk_conflict_detected is True
    assert r2.a02.effective_review_priority == "CRITICAL"


def test_sensitive_plus_risk_and_routine_without_risk_and_overdue_and_closed_and_unknown() -> None:
    master = _master()
    routine, sensitive = _routine_and_sensitive()

    # 5. Sensitive + survival risk
    a02_sens = run_a02_policy(
        {
            "trace_id": "t-sens",
            "caller_scope": _staff_scope(sensitive.responsible_department_id).model_dump(mode="json"),
            "a01": {"category_id": sensitive.category_id, "survival_risk_signal": True, "confidence": 0.95},
        },
        master_port=master,
    )["a02"]
    assert a02_sens["is_sensitive"] is True
    assert a02_sens["survival_risk_detected"] is True
    assert a02_sens["effective_review_priority"] == "CRITICAL"
    assert a02_sens["decision"] == "HUMAN_REVIEW"

    # 6. Routine without risk
    a02_norm = run_a02_policy(
        {
            "trace_id": "t-norm",
            "caller_scope": _staff_scope(routine.responsible_department_id).model_dump(mode="json"),
            "a01": {"category_id": routine.category_id, "survival_risk_signal": False, "confidence": 0.95},
        },
        master_port=master,
    )["a02"]
    assert a02_norm["survival_risk_detected"] is False
    assert a02_norm["risk_conflict_detected"] is False
    a05_norm = run_a05_triage_sla(
        {
            "trace_id": "t-norm",
            "caller_scope": _staff_scope(routine.responsible_department_id).model_dump(mode="json"),
            "a02": a02_norm,
            "submitted_at": datetime.now(UTC) - timedelta(hours=2),
            "sla_due_at": datetime.now(UTC) + timedelta(days=4),
        }
    )["a05"]
    assert a05_norm["escalation_recommended"] is False

    # 7. Overdue case
    a05_overdue = run_a05_triage_sla(
        {
            "trace_id": "t-over",
            "caller_scope": _staff_scope(routine.responsible_department_id).model_dump(mode="json"),
            "a02": a02_norm,
            "submitted_at": datetime.now(UTC) - timedelta(days=10),
            "sla_due_at": datetime.now(UTC) - timedelta(days=2),
        }
    )["a05"]
    assert a05_overdue["is_overdue"] is True
    assert a05_overdue["deadline_risk"] == "overdue"
    assert a05_overdue["escalation_recommended"] is True

    # 8. CLOSED case with risk does NOT trigger escalation/reopen or mutate status
    closed_state = {
        "trace_id": "t-closed",
        "track": WorkflowTrack.RESOLUTION_REVIEW.value,
        "caller_scope": _staff_scope(routine.responsible_department_id).model_dump(mode="json"),
        "verified_case": {
            "grievance_id": str(uuid.uuid4()),
            "category_id": routine.category_id,
            "department_id": routine.responsible_department_id,
            "taluka_name": "Hadgaon",
            "status": "CLOSED",
            "priority": "MEDIUM",
            "sla_days": routine.sla_days,
            "is_sensitive": False,
            "identity_hiding": False,
            "submitted_at": datetime.now(UTC) - timedelta(days=6),
            "sla_due_at": datetime.now(UTC) + timedelta(days=1),
        },
        "survival_risk_hint": True,
        "a02": {
            "category_id": routine.category_id,
            "department_id": routine.responsible_department_id,
            "priority": "MEDIUM",
            "stored_priority": "MEDIUM",
            "effective_review_priority": "CRITICAL",
            "survival_risk_detected": True,
            "risk_conflict_detected": False,
            "sla_days": routine.sla_days,
            "is_sensitive": False,
            "identity_hiding": False,
            "rules": ["R2_SURVIVAL"],
            "decision": "HUMAN_REVIEW",
        },
    }
    closed_a05 = run_a05_triage_sla(closed_state)["a05"]
    assert closed_a05["escalation_recommended"] is False
    closed_a06 = run_a06_resolution({**closed_state, "a05": closed_a05})["a06"]
    assert closed_a06["can_close"] is False
    assert closed_a06["requires_human_review"] is True
    assert "SURVIVAL_RISK_REQUIRES_HUMAN_REVIEW" in closed_a06["veto_reasons"]

    # 9. Unknown risk (None, no signal) stays non-escalated
    a02_unk = run_a02_policy(
        {
            "trace_id": "t-unk",
            "caller_scope": _staff_scope(routine.responsible_department_id).model_dump(mode="json"),
            "a01": {"category_id": routine.category_id, "survival_risk_signal": None, "confidence": 0.90},
        },
        master_port=master,
    )["a02"]
    assert a02_unk["survival_risk_detected"] is False
    assert a02_unk["effective_review_priority"] != "CRITICAL"
