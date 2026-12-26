from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
import uuid

from langgraph.checkpoint.memory import MemorySaver

from backend.app.database.catalog import load_catalog
from backend.app.intelligence.agents import run_a04_incidents
from backend.app.intelligence.llm import DisabledLLMClient
from backend.app.intelligence.orchestration import (
    AgentId,
    CallerScope,
    CatalogPolicyMasterAdapter,
    GrievanceIncidentSearchAdapter,
    NyaySaathiOrchestrator,
    WorkflowTrack,
)
from backend.app.repositories.grievance import GrievanceProjectionRow


def _master() -> CatalogPolicyMasterAdapter:
    return CatalogPolicyMasterAdapter(load_catalog())


def _routine_and_sensitive():
    catalog = load_catalog()
    routine = next(
        c
        for c in catalog.categories.values()
        if not c.sensitive and not c.identity_hiding and c.auto_resolution_allowed
    )
    other_routine = next(
        c
        for c in catalog.categories.values()
        if not c.sensitive and c.responsible_department_id != routine.responsible_department_id
    )
    sensitive = next(
        c for c in catalog.categories.values() if c.sensitive and c.identity_hiding
    )
    return routine, other_routine, sensitive


def _staff_scope(dept_id: str) -> CallerScope:
    return CallerScope(
        caller_id=str(uuid.uuid4()),
        role="SUPERVISOR",
        agent_id=AgentId.A04,
        allowed_departments=(dept_id,),
        department_roles={dept_id: "SUPERVISOR"},
        allowed_talukas=(),
        include_sensitive=False,
        trace_id="trace-inc-meta",
    )


def _row(
    *,
    gid: uuid.UUID | None = None,
    cat: Any,
    taluka_name: str = "Hadgaon",
    title: str = "Water pump station breakdown Ward 4",
    description: str = "Main Ward 4 water pump near ZP school has stopped supplying drinking water.",
    location_description: str | None = "Near ZP School, Ward 4",
    status: str = "SUBMITTED",
    priority: str = "MEDIUM",
    is_sensitive: bool = False,
    identity_hiding: bool = False,
    submitted_at: datetime | None = None,
) -> GrievanceProjectionRow:
    sub = submitted_at or (datetime.now(UTC) - timedelta(days=1))
    return GrievanceProjectionRow(
        id=gid or uuid.uuid4(),
        tracking_number=f"GRV-2026-{uuid.uuid4().hex[:6].upper()}",
        title=title,
        description=description,
        original_language="en",
        category_id=cat.category_id,
        category_name=cat.category,
        subcategory_name=cat.subcategory,
        department_id=cat.responsible_department_id,
        department_name=f"Department {cat.responsible_department_id}",
        taluka_name=taluka_name,
        location_description=location_description,
        status=status,
        priority=priority,
        sla_days=cat.sla_days,
        sla_due_at=sub + timedelta(days=cat.sla_days),
        is_sensitive=is_sensitive,
        identity_hiding=identity_hiding,
        auto_resolution_allowed=not is_sensitive,
        submission_channel="WEB",
        submitted_at=sub,
        updated_at=sub,
        version=1,
        idempotency_key=None,
        request_fingerprint=None,
        current_category_sensitive=is_sensitive,
        current_category_identity_hiding=identity_hiding,
        current_category_auto_resolution_allowed=not is_sensitive,
    )


class _FakeGrievanceRepo:
    def __init__(self, rows: list[GrievanceProjectionRow] | None = None, *, error: Exception | None = None) -> None:
        self._rows = rows or []
        self._error = error

    def list_active_for_incident_matching(self, **kwargs: Any) -> list[GrievanceProjectionRow]:
        if self._error is not None:
            raise self._error
        return list(self._rows)


def _source_meta(cat: Any, *, gid: str | None = None, status: str = "REOPENED", priority: str = "HIGH", taluka: str = "Hadgaon", loc: str | None = "Near ZP School, Ward 4", sensitive: bool = False, identity_hiding: bool = False, submitted_at: datetime | None = None) -> dict[str, Any]:
    return {
        "grievance_id": gid or str(uuid.uuid4()),
        "category_id": cat.category_id,
        "department_id": cat.responsible_department_id,
        "taluka_name": taluka,
        "status": status,
        "priority": priority,
        "title": "Water pump station breakdown Ward 4",
        "description_redacted": "Main Ward 4 water pump near ZP school has stopped supplying drinking water.",
        "location_description_redacted": loc,
        "is_sensitive": sensitive,
        "identity_hiding": identity_hiding,
        "submitted_at": submitted_at or (datetime.now(UTC) - timedelta(hours=12)),
    }


def test_incident_matching_same_facility_self_exclusion_reopened_and_location_metadata() -> None:
    routine, _, _ = _routine_and_sensitive()
    source_id = str(uuid.uuid4())
    peer_id = uuid.uuid4()
    self_row = _row(gid=uuid.UUID(source_id), cat=routine, status="REOPENED")
    peer_row = _row(gid=peer_id, cat=routine, status="REOPENED")
    adapter = GrievanceIncidentSearchAdapter(_FakeGrievanceRepo([self_row, peer_row]))

    res = adapter.find_active_candidates(
        query_redacted="Main Ward 4 water pump near ZP school has stopped supplying drinking water.",
        category_id=routine.category_id,
        taluka_name="Hadgaon",
        days_window=14,
        scope=_staff_scope(routine.responsible_department_id),
        department_id=routine.responsible_department_id,
        location_description="Near ZP School, Ward 4",
        source_metadata=_source_meta(routine, gid=source_id, status="REOPENED"),
    )
    assert res.backend_available is True
    assert str(peer_id) in res.member_grievance_refs
    assert source_id not in res.member_grievance_refs
    assert res.preserves_individual_rights is True
    assert res.auto_merged is False


def test_incident_matching_exclusions_for_sensitive_identity_hidden_dept_taluka_window_and_missing_meta() -> None:
    routine, other_routine, sensitive = _routine_and_sensitive()

    # Sensitive source -> abstained fail-closed
    sens_adapter = GrievanceIncidentSearchAdapter(_FakeGrievanceRepo([_row(cat=routine)]))
    r_sens_src = sens_adapter.find_active_candidates(
        query_redacted="Sensitive report near Ward 4.",
        category_id=routine.category_id,
        taluka_name="Hadgaon",
        days_window=14,
        scope=_staff_scope(routine.responsible_department_id),
        source_metadata=_source_meta(routine, sensitive=True),
    )
    assert r_sens_src.abstained is True
    assert r_sens_src.reason == "source_restricted_or_unauthorized"
    assert r_sens_src.member_grievance_refs == ()

    # Identity-hidden source -> abstained fail-closed
    r_idh_src = sens_adapter.find_active_candidates(
        query_redacted="Identity hidden report.",
        category_id=routine.category_id,
        taluka_name="Hadgaon",
        days_window=14,
        scope=_staff_scope(routine.responsible_department_id),
        source_metadata=_source_meta(routine, identity_hiding=True),
    )
    assert r_idh_src.abstained is True
    assert r_idh_src.reason == "source_restricted_or_unauthorized"

    # Sensitive candidate row excluded
    r_sens_cand = GrievanceIncidentSearchAdapter(_FakeGrievanceRepo([_row(cat=routine, is_sensitive=True)])).find_active_candidates(
        query_redacted="Water pump failure.",
        category_id=routine.category_id,
        taluka_name="Hadgaon",
        days_window=14,
        scope=_staff_scope(routine.responsible_department_id),
        source_metadata=_source_meta(routine),
    )
    assert r_sens_cand.member_grievance_refs == ()

    # Different department row excluded
    r_diff_dept = GrievanceIncidentSearchAdapter(_FakeGrievanceRepo([_row(cat=other_routine)])).find_active_candidates(
        query_redacted="Water pump failure.",
        category_id=routine.category_id,
        taluka_name="Hadgaon",
        days_window=14,
        scope=_staff_scope(routine.responsible_department_id),
        source_metadata=_source_meta(routine),
    )
    assert r_diff_dept.member_grievance_refs == ()

    # Different taluka row excluded
    r_diff_taluka = GrievanceIncidentSearchAdapter(_FakeGrievanceRepo([_row(cat=routine, taluka_name="Nanded")])).find_active_candidates(
        query_redacted="Water pump failure.",
        category_id=routine.category_id,
        taluka_name="Hadgaon",
        days_window=14,
        scope=_staff_scope(routine.responsible_department_id),
        source_metadata=_source_meta(routine, taluka="Hadgaon"),
    )
    assert r_diff_taluka.member_grievance_refs == ()

    # Different facility / unrelated location
    r_diff_fac = GrievanceIncidentSearchAdapter(
        _FakeGrievanceRepo(
            [
                _row(
                    cat=routine,
                    title="Bridge railing rust in rural outskirts",
                    description="Bridge railing repainting requested at village border.",
                    location_description="Highway Km 18",
                )
            ]
        )
    ).find_active_candidates(
        query_redacted="Ward 4 primary school handpump completely dry.",
        category_id=routine.category_id,
        taluka_name="Hadgaon",
        days_window=14,
        scope=_staff_scope(routine.responsible_department_id),
        source_metadata=_source_meta(routine),
    )
    assert r_diff_fac.member_grievance_refs == ()

    # Outside time window
    r_old = GrievanceIncidentSearchAdapter(
        _FakeGrievanceRepo([_row(cat=routine, submitted_at=datetime.now(UTC) - timedelta(days=45))])
    ).find_active_candidates(
        query_redacted="Water pump station breakdown Ward 4.",
        category_id=routine.category_id,
        taluka_name="Hadgaon",
        days_window=14,
        scope=_staff_scope(routine.responsible_department_id),
        source_metadata=_source_meta(routine),
    )
    assert r_old.member_grievance_refs == ()

    # Missing verified source metadata fields (must fail closed rather than fabricate SUBMITTED/MEDIUM)
    r_missing = GrievanceIncidentSearchAdapter(_FakeGrievanceRepo([_row(cat=routine)])).find_active_candidates(
        query_redacted="Water pump breakdown.",
        category_id=routine.category_id,
        taluka_name="Hadgaon",
        days_window=14,
        scope=_staff_scope(routine.responsible_department_id),
        source_metadata={"grievance_id": str(uuid.uuid4())},
    )
    assert r_missing.abstained is True
    assert r_missing.reason == "missing_verified_source_metadata"

    # Empty pool & DB error
    r_empty = GrievanceIncidentSearchAdapter(_FakeGrievanceRepo([])).find_active_candidates(
        query_redacted="Water pump breakdown.",
        category_id=routine.category_id,
        taluka_name="Hadgaon",
        days_window=14,
        scope=_staff_scope(routine.responsible_department_id),
        source_metadata=_source_meta(routine),
    )
    assert r_empty.backend_available is True
    assert r_empty.member_grievance_refs == ()

    r_err = GrievanceIncidentSearchAdapter(_FakeGrievanceRepo(error=RuntimeError("db down"))).find_active_candidates(
        query_redacted="Water pump breakdown.",
        category_id=routine.category_id,
        taluka_name="Hadgaon",
        days_window=14,
        scope=_staff_scope(routine.responsible_department_id),
        source_metadata=_source_meta(routine),
    )
    assert r_err.backend_available is False
    assert r_err.reason == "incident_backend_unavailable"


def test_duplicate_retry_missing_location_and_verified_case_precedence_in_a04() -> None:
    routine, _, _ = _routine_and_sensitive()
    source_id = str(uuid.uuid4())
    exact_dup = _row(
        cat=routine,
        title="Water pump station breakdown Ward 4",
        description="Main Ward 4 water pump near ZP school has stopped supplying drinking water.",
        location_description=None,
        submitted_at=datetime.now(UTC) - timedelta(hours=2),
    )
    adapter = GrievanceIncidentSearchAdapter(_FakeGrievanceRepo([exact_dup]))

    res = adapter.find_active_candidates(
        query_redacted="Main Ward 4 water pump near ZP school has stopped supplying drinking water.",
        category_id=routine.category_id,
        taluka_name="Hadgaon",
        days_window=14,
        scope=_staff_scope(routine.responsible_department_id),
        location_description=None,
        source_metadata=_source_meta(routine, gid=source_id, loc=None),
    )
    assert res.backend_available is True
    assert "different_or_unknown_facility" in res.differences
    assert res.review_recommendation == "NONE"
    assert res.auto_merged is False

    # Verify run_a04_incidents forwards authoritative verified_case rather than spoofed raw hints
    captured: dict[str, Any] = {}

    class _SpyPort:
        def find_active_candidates(self, **kwargs: Any):
            captured.update(kwargs)
            return adapter.find_active_candidates(**kwargs)

    orchestrator = NyaySaathiOrchestrator(
        master_port=_master(),
        llm_client=DisabledLLMClient(),
        incident_port=_SpyPort(),
        checkpointer=MemorySaver(),
    )
    orchestrator.start_workflow_with_verified_case(
        thread_id=f"inc-spy-{uuid.uuid4()}",
        track=WorkflowTrack.OFFICER_COPILOT,
        caller_scope=_staff_scope(routine.responsible_department_id),
        verified_case=_source_meta(routine, gid=source_id, status="REOPENED", taluka="Hadgaon"),
        taluka_hint="Nanded",  # spoofed hint must NOT override verified_case
    )
    assert captured["source_metadata"]["status"] == "REOPENED"
    assert captured["taluka_name"] == "Hadgaon"
