from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
import uuid

from langgraph.checkpoint.memory import MemorySaver

from backend.app.database.catalog import load_catalog
from backend.app.intelligence.agents import run_a05_triage_sla
from backend.app.intelligence.llm import DisabledLLMClient
from backend.app.intelligence.orchestration import (
    AgentId,
    CallerScope,
    CatalogPolicyMasterAdapter,
    NyaySaathiOrchestrator,
    WorkflowTrack,
)
from backend.app.intelligence.prediction.deadline import CohortCase, assess as real_assess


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
        agent_id=AgentId.A05,
        allowed_departments=(dept_id,),
        department_roles={dept_id: "SUPERVISOR"},
        allowed_talukas=(),
        include_sensitive=False,
        trace_id="trace-pred-01",
    )


def _healthy_cohort(now: datetime, count: int = 8) -> list[dict[str, Any]]:
    return [
        {
            "submitted_at": now - timedelta(days=10 + i),
            "resolved_at": now - timedelta(days=8 + i),
            "sla_days": 5,
        }
        for i in range(count)
    ]


def test_a05_prediction_integration_across_routine_warning_overdue_cohort_and_fallback_scenarios() -> None:
    routine, sensitive = _routine_and_sensitive()
    now = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    scope = _staff_scope(routine.responsible_department_id).model_dump(mode="json")

    def _base_state(
        *,
        status: str = "ASSIGNED",
        submitted_offset_days: float = 1.0,
        due_offset_days: float = 4.0,
        survival: bool = False,
        dept_id: str | None = None,
        cat: Any = routine,
        cohort: Any = None,
    ) -> dict[str, Any]:
        sub = now - timedelta(days=submitted_offset_days)
        due = now + timedelta(days=due_offset_days)
        return {
            "trace_id": "t-pred",
            "caller_scope": scope,
            "verified_case": {
                "grievance_id": str(uuid.uuid4()),
                "category_id": cat.category_id,
                "department_id": dept_id or cat.responsible_department_id,
                "status": status,
                "priority": "MEDIUM",
                "sla_days": 5,
                "is_sensitive": cat.sensitive,
                "identity_hiding": cat.identity_hiding,
                "submitted_at": sub,
                "sla_due_at": due,
            },
            "a02": {
                "category_id": cat.category_id,
                "department_id": dept_id or cat.responsible_department_id,
                "priority": "MEDIUM",
                "stored_priority": "MEDIUM",
                "effective_review_priority": "CRITICAL" if survival else "MEDIUM",
                "survival_risk_detected": survival,
                "risk_conflict_detected": False,
                "sla_days": 5,
                "is_sensitive": cat.sensitive,
                "identity_hiding": cat.identity_hiding,
                "rules": ["R2_SURVIVAL"] if survival else ["R1_ROUTINE"],
                "decision": "HUMAN_REVIEW" if survival else "PASS",
            },
            "prediction_cohort": cohort,
        }

    # 1. Routine with >=5 cohort cases
    r_routine = run_a05_triage_sla(
        _base_state(cohort=_healthy_cohort(now, 8)), now_utc=now
    )["a05"]
    assert r_routine["prediction_available"] is True
    assert r_routine["historical_sample_size"] == 8
    assert r_routine["fallback_used"] is False
    assert r_routine["median_resolution_days"] is not None

    # 2. Near deadline (warning window)
    r_warn = run_a05_triage_sla(
        _base_state(submitted_offset_days=4.5, due_offset_days=0.5, cohort=_healthy_cohort(now, 6)),
        now_utc=now,
    )["a05"]
    assert r_warn["deadline_risk"] == "warning"
    assert r_warn["prediction_available"] is True

    # 3. Overdue case -> is_overdue + deadline_risk overdue + escalation_recommended
    r_over = run_a05_triage_sla(
        _base_state(submitted_offset_days=8.0, due_offset_days=-3.0, cohort=_healthy_cohort(now, 6)),
        now_utc=now,
    )["a05"]
    assert r_over["is_overdue"] is True
    assert r_over["deadline_risk"] == "overdue"
    assert r_over["escalation_recommended"] is True

    # 4. High late fraction cohort
    late_cohort = [
        {
            "submitted_at": now - timedelta(days=20 + i),
            "resolved_at": now - timedelta(days=10 + i),
            "sla_days": 5,
        }
        for i in range(6)
    ]
    r_late = run_a05_triage_sla(_base_state(cohort=late_cohort), now_utc=now)["a05"]
    assert r_late["late_fraction"] == 1.0
    assert r_late["risk_level"] in {"HIGH", "CRITICAL"}

    # 5. Survival risk -> effective CRITICAL, stored MEDIUM
    r_surv = run_a05_triage_sla(
        _base_state(survival=True, cohort=_healthy_cohort(now, 6)), now_utc=now
    )["a05"]
    assert r_surv["stored_priority"] == "MEDIUM"
    assert r_surv["effective_review_priority"] == "CRITICAL"
    assert r_surv["escalation_recommended"] is True

    # 6. Sensitive case handled in authorized scope
    sens_scope = _staff_scope(sensitive.responsible_department_id).model_dump(mode="json")
    s_sens = _base_state(cat=sensitive, cohort=_healthy_cohort(now, 5))
    s_sens["caller_scope"] = sens_scope
    r_sens = run_a05_triage_sla(s_sens, now_utc=now)["a05"]
    assert r_sens["identity_hidden"] is True
    assert r_sens["prediction_available"] is True

    # 7. Reopened case
    r_reopen = run_a05_triage_sla(
        _base_state(status="REOPENED", cohort=_healthy_cohort(now, 6)), now_utc=now
    )["a05"]
    assert r_reopen["prediction_available"] is True

    # 8. CLOSED case -> no escalation
    r_closed = run_a05_triage_sla(
        _base_state(status="CLOSED", survival=True, due_offset_days=-2.0), now_utc=now
    )["a05"]
    assert r_closed["escalation_recommended"] is False

    # 9 & 10. Empty cohort and small cohort (<5) -> prediction runs safely with explicit cohort reason
    r_empty = run_a05_triage_sla(_base_state(cohort=[]), now_utc=now)["a05"]
    assert r_empty["prediction_available"] is True
    assert r_empty["prediction_reason"] == "empty_historical_cohort"
    assert r_empty["historical_sample_size"] == 0
    assert r_empty["late_fraction"] is None

    r_small = run_a05_triage_sla(_base_state(cohort=_healthy_cohort(now, 3)), now_utc=now)["a05"]
    assert r_small["prediction_available"] is True
    assert r_small["prediction_reason"] == "insufficient_historical_sample"
    assert r_small["historical_sample_size"] == 3

    # 11. Prediction exception -> graceful fallback without failing workflow
    def _boom(**kwargs: Any) -> Any:
        raise RuntimeError("prediction model failure")

    r_exc = run_a05_triage_sla(
        _base_state(cohort=_healthy_cohort(now, 6)),
        prediction_fn=_boom,
        now_utc=now,
    )["a05"]
    assert r_exc["prediction_available"] is False
    assert r_exc["fallback_used"] is True
    assert isinstance(r_exc["is_overdue"], bool)

    # 12. Unauthorized department -> halted
    unauth = _base_state(dept_id="D999")
    r_unauth = run_a05_triage_sla(unauth, now_utc=now)
    assert r_unauth["halted_reason"] == "DEPARTMENT_SCOPE_DENIED"

    # 13. Missing submitted_at -> safe fallback
    s_nodate = _base_state()
    s_nodate["verified_case"]["submitted_at"] = None
    r_nodate = run_a05_triage_sla(s_nodate, now_utc=now)["a05"]
    assert r_nodate["prediction_available"] is False
    assert r_nodate["fallback_used"] is True

    # 14. Operational staff copilot invokes real predict_deadline with cohort end-to-end
    orchestrator = NyaySaathiOrchestrator(
        master_port=_master(),
        llm_client=DisabledLLMClient(),
        checkpointer=MemorySaver(),
    )
    res = orchestrator.start_workflow_with_verified_case(
        thread_id=f"copilot-pred-{uuid.uuid4()}",
        track=WorkflowTrack.OFFICER_COPILOT,
        caller_scope=_staff_scope(routine.responsible_department_id),
        verified_case={
            "grievance_id": str(uuid.uuid4()),
            "category_id": routine.category_id,
            "department_id": routine.responsible_department_id,
            "taluka_name": "Hadgaon",
            "status": "ASSIGNED",
            "priority": "MEDIUM",
            "sla_days": 5,
            "is_sensitive": False,
            "identity_hiding": False,
            "submitted_at": now - timedelta(days=1),
            "sla_due_at": now + timedelta(days=4),
        },
        prediction_cohort=[
            {
                "submitted_at": c["submitted_at"].isoformat(),
                "resolved_at": c["resolved_at"].isoformat(),
                "sla_days": c["sla_days"],
            }
            for c in _healthy_cohort(now, 6)
        ],
    )
    assert res.a05 is not None
    assert res.a05.prediction_available is True
    assert res.a05.historical_sample_size == 6
    assert res.a05.fallback_used is False
    assert real_assess(
        submitted_at=now - timedelta(days=1),
        sla_days=5,
        now=now,
        cohort=tuple(
            CohortCase(
                submitted_at=c["submitted_at"],
                resolved_at=c["resolved_at"],
                sla_days=c["sla_days"],
            )
            for c in _healthy_cohort(now, 6)
        ),
    ).cohort_size == 6
