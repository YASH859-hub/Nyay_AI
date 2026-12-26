from __future__ import annotations

from typing import Any
import uuid

from langgraph.checkpoint.memory import MemorySaver

from backend.app.database.catalog import Category, load_catalog
from backend.app.intelligence.agents import run_a01_intake
from backend.app.intelligence.llm import DisabledLLMClient
from backend.app.intelligence.orchestration import (
    AgentId,
    CallerScope,
    CatalogPolicyMasterAdapter,
    NyaySaathiOrchestrator,
    WorkflowTrack,
)


class _MutableMasterAdapter(CatalogPolicyMasterAdapter):
    def __init__(self, drop_category_id: str | None = None, drop_taluka: str | None = None) -> None:
        super().__init__(load_catalog())
        self._drop_category_id = drop_category_id
        self._drop_taluka = drop_taluka

    def get_category(self, category_id: str) -> Category | None:
        if self._drop_category_id and category_id == self._drop_category_id:
            return None
        return super().get_category(category_id)

    def list_taluka_names(self) -> tuple[str, ...]:
        names = super().list_taluka_names()
        if self._drop_taluka:
            return tuple(n for n in names if n != self._drop_taluka)
        return names


def _master() -> CatalogPolicyMasterAdapter:
    return CatalogPolicyMasterAdapter(load_catalog())


def _two_routine_categories():
    catalog = load_catalog()
    routines = [
        c
        for c in catalog.categories.values()
        if not c.sensitive and not c.identity_hiding and c.auto_resolution_allowed
    ]
    assert len(routines) >= 2
    return routines[0], routines[1]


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
        trace_id="trace-intake-cons",
    )


def test_en_mr_hi_residence_vs_incident_taluka_resolution() -> None:
    master = _master()
    cat1, _ = _two_routine_categories()
    examples = (
        ("en", "I live in Hadgaon, but the broken pipeline is in Nanded."),
        ("mr", "मी हदगाव येथे राहतो पण नांदेड मध्ये पाण्याची पाईपलाईन फुटली आहे."),
        ("hi", "मैं हदगांव में रहता हूँ लेकिन नांदेड़ में नल की पाइपलाइन टूट गई है."),
    )
    for locale, text in examples:
        out = run_a01_intake(
            {
                "trace_id": f"t-{locale}",
                "caller_scope": _citizen_scope().model_dump(mode="json"),
                "raw_text": text,
                "locale": locale,
                "category_id_hint": cat1.category_id,
            },
            master_port=master,
            llm_client=DisabledLLMClient(),
        )
        assert out["a01"]["taluka_name"] == "Nanded", f"Expected Nanded for {locale}: {out['a01']}"


def test_description_taluka_contradiction_pauses_for_clarification_instead_of_stale_taluka() -> None:
    master = _master()
    cat1, _ = _two_routine_categories()
    orchestrator = NyaySaathiOrchestrator(
        master_port=master,
        llm_client=DisabledLLMClient(),
        checkpointer=MemorySaver(),
    )
    tid = f"contradict-{uuid.uuid4()}"
    r1 = orchestrator.start_workflow(
        thread_id=tid,
        track=WorkflowTrack.INTAKE_DRAFT,
        caller_scope=_citizen_scope(),
        raw_text="Water pipe burst in Hadgaon main chowk.",
        locale="en",
        title="Water pipe burst in Hadgaon",
        category_id_hint=cat1.category_id,
        taluka_hint="Hadgaon",
    )
    assert r1.status == "AWAITING_CONFIRMATION"
    assert r1.a01 is not None and r1.a01.taluka_name == "Hadgaon"

    # Update description naming Nanded without changing taluka_name -> must ask clarification
    r2 = orchestrator.resume_confirmation(
        thread_id=tid,
        caller_id=_CITIZEN_ID,
        confirmed=True,
        clarifications={
            "description": "Correction: the broken pipe is actually in Nanded Ward 5.",
        },
    )
    assert r2.status == "CLARIFICATION_REQUIRED"
    assert r2.a01 is not None
    assert "taluka_name" in r2.a01.missing_fields


def test_mr_hi_aliases_and_ambiguous_or_invalid_taluka_handling() -> None:
    master = _master()
    cat1, _ = _two_routine_categories()

    for alias, expected in (
        ("नांदेड", "Nanded"),
        ("नांदेड़", "Nanded"),
        ("हदगाव", "Hadgaon"),
        ("हदगांव", "Hadgaon"),
        ("भोकर", "Bhokar"),
    ):
        out = run_a01_intake(
            {
                "trace_id": f"t-alias-{expected}",
                "caller_scope": _citizen_scope().model_dump(mode="json"),
                "raw_text": f"पाणी समस्या {alias} भागात आहे.",
                "locale": "mr",
                "category_id_hint": cat1.category_id,
            },
            master_port=master,
            llm_client=DisabledLLMClient(),
        )
        assert out["a01"]["taluka_name"] == expected

    # Ambiguous two talukas without residence contrast
    amb = run_a01_intake(
        {
            "trace_id": "t-ambig",
            "caller_scope": _citizen_scope().model_dump(mode="json"),
            "raw_text": "Pipeline affects both Hadgaon and Bhokar road.",
            "locale": "en",
            "category_id_hint": cat1.category_id,
        },
        master_port=master,
        llm_client=DisabledLLMClient(),
    )
    assert amb["a01"]["taluka_name"] is None
    assert "taluka_name" in amb["a01"]["missing_fields"]

    # Invalid taluka hint rejected
    inv = run_a01_intake(
        {
            "trace_id": "t-inv-taluka",
            "caller_scope": _citizen_scope().model_dump(mode="json"),
            "raw_text": "Broken pump complaint.",
            "locale": "en",
            "category_id_hint": cat1.category_id,
            "taluka_hint": "GothamCity",
            "taluka_hint_invalid": True,
        },
        master_port=master,
        llm_client=DisabledLLMClient(),
    )
    assert inv["a01"]["taluka_name"] is None
    assert "taluka_name" in inv["a01"]["missing_fields"]


def test_material_preview_change_requires_reconfirmation_while_minor_edit_completes() -> None:
    master = _master()
    cat1, cat2 = _two_routine_categories()
    orchestrator = NyaySaathiOrchestrator(
        master_port=master,
        llm_client=DisabledLLMClient(),
        checkpointer=MemorySaver(),
    )

    # Material change (category changed on previously ready draft) -> re-pauses for confirmation
    tid_mat = f"mat-change-{uuid.uuid4()}"
    r1 = orchestrator.start_workflow(
        thread_id=tid_mat,
        track=WorkflowTrack.INTAKE_DRAFT,
        caller_scope=_citizen_scope(),
        raw_text="Water leakage near bus stand Hadgaon.",
        locale="en",
        title="Water leakage in Hadgaon",
        category_id_hint=cat1.category_id,
        taluka_hint="Hadgaon",
    )
    assert r1.status == "AWAITING_CONFIRMATION"
    r2 = orchestrator.resume_confirmation(
        thread_id=tid_mat,
        caller_id=_CITIZEN_ID,
        confirmed=True,
        clarifications={"category_id": cat2.category_id},
    )
    assert r2.status == "AWAITING_CONFIRMATION"
    assert r2.a02 is not None and r2.a02.category_id == cat2.category_id
    r3 = orchestrator.resume_confirmation(thread_id=tid_mat, caller_id=_CITIZEN_ID, confirmed=True)
    assert r3.status == "COMPLETED"

    # Unrelated title / location_description tweak -> completes directly on confirmed=True
    tid_minor = f"minor-edit-{uuid.uuid4()}"
    m1 = orchestrator.start_workflow(
        thread_id=tid_minor,
        track=WorkflowTrack.INTAKE_DRAFT,
        caller_scope=_citizen_scope(),
        raw_text="Streetlight outage in Hadgaon.",
        locale="en",
        title="Streetlight outage in Hadgaon",
        category_id_hint=cat1.category_id,
        taluka_hint="Hadgaon",
    )
    assert m1.status == "AWAITING_CONFIRMATION"
    m2 = orchestrator.resume_confirmation(
        thread_id=tid_minor,
        caller_id=_CITIZEN_ID,
        confirmed=True,
        clarifications={
            "title": "Streetlight outage near Ward 3 temple",
            "location_description": "Opposite post office",
        },
    )
    assert m2.status == "COMPLETED"

    # Repeated clarifications eventually complete when resolved
    tid_rep = f"rep-{uuid.uuid4()}"
    rep1 = orchestrator.start_workflow(
        thread_id=tid_rep,
        track=WorkflowTrack.INTAKE_DRAFT,
        caller_scope=_citizen_scope(),
        raw_text="Road damaged badly.",
        locale="en",
        title="Road damaged near market",
    )
    assert rep1.status == "CLARIFICATION_REQUIRED"
    rep2 = orchestrator.resume_confirmation(
        thread_id=tid_rep,
        caller_id=_CITIZEN_ID,
        confirmed=True,
        clarifications={"category_id": cat1.category_id},
    )
    assert rep2.status == "CLARIFICATION_REQUIRED"
    rep3 = orchestrator.resume_confirmation(
        thread_id=tid_rep,
        caller_id=_CITIZEN_ID,
        confirmed=True,
        clarifications={"taluka_name": "Hadgaon"},
    )
    assert rep3.status == "COMPLETED"
    assert rep3.submission_ready is True
    # Subsequent resume on completed thread rejects duplicate completion cleanly
    import pytest
    from backend.app.services.exceptions import ServiceValidationError
    with pytest.raises(ServiceValidationError):
        orchestrator.resume_confirmation(thread_id=tid_rep, caller_id=_CITIZEN_ID, confirmed=True)


def test_removed_master_category_or_taluka_and_decline() -> None:
    cat1, _ = _two_routine_categories()
    dropped_master = _MutableMasterAdapter(drop_category_id=cat1.category_id, drop_taluka="Hadgaon")
    orchestrator = NyaySaathiOrchestrator(
        master_port=dropped_master,
        llm_client=DisabledLLMClient(),
        checkpointer=MemorySaver(),
    )
    res = orchestrator.start_workflow(
        thread_id=f"dropped-{uuid.uuid4()}",
        track=WorkflowTrack.INTAKE_DRAFT,
        caller_scope=_citizen_scope(),
        raw_text="Water leakage in Hadgaon.",
        locale="en",
        category_id_hint=cat1.category_id,
        taluka_hint="Hadgaon",
    )
    assert res.status == "CLARIFICATION_REQUIRED"
    assert res.a01 is not None
    assert "category_id" in res.a01.missing_fields
    assert "taluka_name" in res.a01.missing_fields

    # Citizen explicit decline stops workflow as DECLINED
    norm_orch = NyaySaathiOrchestrator(
        master_port=_master(),
        llm_client=DisabledLLMClient(),
        checkpointer=MemorySaver(),
    )
    tid_dec = f"decl-{uuid.uuid4()}"
    d1 = norm_orch.start_workflow(
        thread_id=tid_dec,
        track=WorkflowTrack.INTAKE_DRAFT,
        caller_scope=_citizen_scope(),
        raw_text="Broken drain in Hadgaon.",
        locale="en",
        title="Broken drain in Hadgaon",
        category_id_hint=cat1.category_id,
        taluka_hint="Hadgaon",
    )
    assert d1.status == "AWAITING_CONFIRMATION"
    d2 = norm_orch.resume_confirmation(thread_id=tid_dec, caller_id=_CITIZEN_ID, confirmed=False)
    assert d2.status == "DECLINED"
    assert d2.submission_ready is False
