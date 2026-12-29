"""Offline corrective regression tests for Extension 01 FIX-01 through FIX-06.

Every test here targets a concrete defect that would fail against commit 4e5f372.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from backend.app.policies.live import (
    ActivePolicySummary,
    EvidenceMode,
    GrievancePolicyChangedEvent,
    compute_policy_change_event_id,
)
from backend.app.policies.live.loader import load_policy_snapshot_from_zip
from backend.app.repositories.grievance import GrievanceProjectionRow
from backend.app.schemas.auth import AuthenticatedUserContext
from backend.app.schemas.grievance import GrievanceCreateRequest
from backend.app.schemas.identity import PlatformRole, PreferredLanguage
from backend.app.services.exceptions import (
    IdempotencyConflictError,
    PolicyConflictError,
    PolicyValidationError,
)
from backend.app.services.grievance import GrievanceService
from backend.app.services.grievance_policy import compute_request_fingerprint
from backend.app.services.policy_reconciliation import (
    DEVEN_E03_CONSUMER,
    RAJ_E05_E07_CONSUMER,
    PolicyReconciliationRegistry,
    build_reconciliation_intents,
)
from scripts.verify_live_policy import _make_synthetic_zip, _synthetic_v2_v4_csvs

REPO_ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------
# FIX-01 & FIX-02: CI workflow bootstrap, pgvector, rollback guard & zero-skip gate
# ---------------------------------------------------------------------------


def test_fix01_fix02_ci_workflow_avoids_identity_collision_and_verifies_pgvector():
    wf_text = (
        REPO_ROOT / ".github" / "workflows" / "extension-01-live-policy-postgres.yml"
    ).read_text(encoding="utf-8")

    active_lines = [
        line for line in wf_text.splitlines() if not line.strip().startswith("#")
    ]
    assert not any("init_identity_test.sql" in line for line in active_lines)
    assert "scripts/sql/test/init_grievance_test.sql" in wf_text
    assert "scripts/sql/test/init_phase_6_test.sql" in wf_text
    assert "psql -X -v ON_ERROR_STOP=1" in wf_text
    assert "app.test_environment_marker" in wf_text
    assert "nyay_grievance_test_v1" in wf_text
    assert "vector_dims" in wf_text and "vector_norm" in wf_text and "<=>" in wf_text
    assert "Rollback blocked: set app.allow_live_policy_rollback" in wf_text
    assert "PostgreSQL integration tests were skipped" in wf_text


# ---------------------------------------------------------------------------
# Helpers for exercising real GrievanceService.submit_grievance offline
# ---------------------------------------------------------------------------


def _build_local_rule_packs():
    packs = _synthetic_v2_v4_csvs()
    packs["V3"]["local_rules.csv"] = (
        "category_id,taluka,department_id,sla_days,require_review\n"
        "C001,Ardhapur,D001,1,False\n"
    )
    packs["V4"]["local_rules.csv"] = (
        "category_id,taluka,department_id,sla_days,require_review\n"
        "C001,Mudkhed,D001,2,True\n"
    )
    return packs


class _FakeLivePolicyRepo:
    def __init__(self, snapshot, active_version_id: UUID):
        self.snapshot = snapshot
        self.active_version_id = active_version_id
        self.revision = f"{snapshot.policy_version.lower()}-{snapshot.snapshot_fingerprint[:12]}"
        self.events_log: list[str] = []
        self.saved_effective = None
        self.saved_answers = None

    def tables_present(self) -> bool:
        return True

    def acquire_shared_policy_lock(self) -> None:
        self.events_log.append("shared_lock")

    def load_active_snapshot(self):
        self.events_log.append("load_snapshot")
        summary = ActivePolicySummary(
            policy_version=self.snapshot.policy_version,
            policy_revision=self.revision,
            activated_at=datetime(2026, 12, 29, 0, 0, tzinfo=UTC),
            category_count=len(self.snapshot.categories),
            department_count=len(self.snapshot.departments),
            field_count=len(self.snapshot.fields),
            local_rule_count=len(self.snapshot.local_rules),
            snapshot_fingerprint=self.snapshot.snapshot_fingerprint,
        )
        return self.snapshot, summary, self.active_version_id

    def upsert_effective_policy(self, *, grievance_id, policy_version_id, effective):
        self.saved_effective = effective

    def upsert_grievance_answers(self, **kwargs):
        self.saved_answers = kwargs


def _make_wired_grievance_service(snapshot, *, now: datetime, existing_by_key=None):
    call_order: list[str] = []
    live_repo = _FakeLivePolicyRepo(snapshot, uuid4())
    live_repo.events_log = call_order
    stored_rows: dict[tuple[UUID, UUID], GrievanceProjectionRow] = dict(existing_by_key or {})
    created_payloads: list[dict] = []
    appended_events: list[dict] = []

    class _GrievanceRepo:
        def get_by_citizen_and_idempotency_key(self, cid, ikey):
            return stored_rows.get((cid, ikey))

        def create_grievance(self, **kwargs):
            created_payloads.append(kwargs)
            gid = uuid4()
            cat = snapshot.categories[kwargs["category_id"]]
            dept = snapshot.departments[kwargs["department_id"]]
            eff_row = GrievanceProjectionRow(
                id=gid,
                tracking_number=kwargs["tracking_number"],
                title=kwargs["title"],
                description=kwargs["description"],
                original_language=kwargs["original_language"],
                category_id=kwargs["category_id"],
                category_name=cat.category,
                subcategory_name=cat.subcategory,
                department_id=kwargs["department_id"],
                department_name=dept.department_name,
                taluka_name=kwargs["taluka_name"],
                location_description=kwargs["location_description"],
                status=kwargs["status"],
                priority=kwargs["priority"],
                sla_days=kwargs["sla_days"],
                sla_due_at=kwargs["sla_due_at"],
                is_sensitive=kwargs["is_sensitive"],
                identity_hiding=kwargs["identity_hiding"],
                auto_resolution_allowed=kwargs["auto_resolution_allowed"],
                submission_channel=kwargs["submission_channel"],
                submitted_at=kwargs["submitted_at"],
                updated_at=kwargs["submitted_at"],
                version=1,
                idempotency_key=kwargs["idempotency_key"],
                request_fingerprint=kwargs["request_fingerprint"],
                current_category_sensitive=cat.sensitive,
                current_category_identity_hiding=cat.identity_hiding,
                current_category_auto_resolution_allowed=cat.auto_resolution_allowed,
                effective_sla_days=kwargs["sla_days"],
                effective_sla_due_at=kwargs["sla_due_at"],
                effective_policy_version=snapshot.policy_version,
                effective_auto_resolution_eligible=kwargs["auto_resolution_allowed"],
            )
            stored_rows[(kwargs["citizen_id"], kwargs["idempotency_key"])] = eff_row
            return "created", eff_row

        def commit(self):
            return None

        def rollback(self):
            return None

    class _EventRepo:
        def append_event(self, **kwargs):
            appended_events.append(kwargs)
            return SimpleNamespace(id=uuid4())

    class _ProfileRepo:
        def get_profile_by_id(self, cid):
            return SimpleNamespace(
                id=cid,
                is_active=True,
                platform_role=PlatformRole.CITIZEN.value,
                display_name="Test Citizen",
                preferred_language="en",
                taluka_name="Nanded",
            )

    class _CatRepo:
        def get_by_id(self, cid):
            call_order.append("read_category")
            c = snapshot.categories.get(cid)
            if c is None:
                return None
            return SimpleNamespace(
                category_id=c.category_id,
                category=c.category,
                subcategory=c.subcategory,
                responsible_department_id=c.responsible_department_id,
                responsible_department=c.responsible_department,
                default_assignee=c.default_assignee,
                sla_days=c.sla_days,
                sensitive=c.sensitive,
                identity_hiding=c.identity_hiding,
                default_priority=c.default_priority,
                auto_resolution_allowed=c.auto_resolution_allowed,
                policy_note=c.policy_note,
            )

        def get_with_department(self, cid):
            cat = self.get_by_id(cid)
            if cat is None:
                return None
            d = snapshot.departments.get(cat.responsible_department_id)
            if d is None:
                return None
            dept_ns = SimpleNamespace(
                department_id=d.department_id,
                department_name=d.department_name,
                service_scope=d.service_scope,
                jurisdiction_type="District-wide",
                jurisdiction_mapping="All 16 sample talukas: Nanded; Ardhapur; Hadgaon; Mudkhed",
                is_real_contact=False,
            )
            cat.department = dept_ns
            return cat

    class _DeptRepo:
        def get_by_id(self, did):
            d = snapshot.departments.get(did)
            if d is None:
                return None
            return SimpleNamespace(
                department_id=d.department_id,
                department_name=d.department_name,
                service_scope=d.service_scope,
                jurisdiction_type="District-wide",
                jurisdiction_mapping="All 16 sample talukas: Nanded; Ardhapur; Hadgaon; Mudkhed",
                is_real_contact=False,
            )

        def department_covers_taluka(self, did, taluka):
            return did in snapshot.departments and taluka in {"Nanded", "Hadgaon", "Ardhapur", "Mudkhed"}

    class _TalukaRepo:
        def get_by_name(self, name):
            if name in {"Nanded", "Hadgaon", "Ardhapur", "Mudkhed"}:
                return SimpleNamespace(name=name)
            return None

        def list_all(self):
            return [SimpleNamespace(name=n) for n in ("Ardhapur", "Hadgaon", "Mudkhed", "Nanded")]

    svc = GrievanceService(
        _GrievanceRepo(),  # type: ignore[arg-type]
        _EventRepo(),  # type: ignore[arg-type]
        _ProfileRepo(),  # type: ignore[arg-type]
        _CatRepo(),  # type: ignore[arg-type]
        _DeptRepo(),  # type: ignore[arg-type]
        _TalukaRepo(),  # type: ignore[arg-type]
        clock=lambda: now,
        live_policy_repository=live_repo,  # type: ignore[arg-type]
    )
    return svc, live_repo, created_payloads, appended_events, stored_rows


# ---------------------------------------------------------------------------
# FIX-03: Grievance receipt MUST match effective policy on local rules (A, B, C, D)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("version", "taluka", "answers", "exp_dept", "exp_dept_name", "exp_sla", "exp_auto"),
    [
        ("V2", "Hadgaon", {"landmark": "Main road"}, "D001", "Public Works Department", 3, False),
        ("V3", "Ardhapur", {"landmark": "Bus stand", "access_blocked": False}, "D001", "Public Works Department", 1, True),
        ("V4", "Mudkhed", {"landmark": "Market", "access_blocked": True, "days_seen": 4}, "D001", "Public Works Department", 2, False),
        ("V4", "Nanded", {"landmark": "Station", "access_blocked": False, "days_seen": 3}, "D021", "Road Inspection Cell", 3, True),
    ],
)
def test_fix03_submit_grievance_receipt_matches_effective_local_policy(
    version: str,
    taluka: str,
    answers: dict,
    exp_dept: str,
    exp_dept_name: str,
    exp_sla: int,
    exp_auto: bool,
):
    packs = _build_local_rule_packs()
    snap = load_policy_snapshot_from_zip(
        _make_synthetic_zip(version, packs[version]), requested_version=version
    ).snapshot
    assert snap is not None
    now = datetime(2026, 12, 29, 6, 0, tzinfo=UTC)
    svc, live_repo, created, events, _ = _make_wired_grievance_service(snap, now=now)

    citizen = AuthenticatedUserContext(
        user_id=uuid4(),
        platform_role=PlatformRole.CITIZEN,
        is_active=True,
        taluka_name="Nanded",
        preferred_language=PreferredLanguage.ENGLISH,
        department_memberships=(),
    )
    req = GrievanceCreateRequest(
        title="Pothole near main square",
        description="Severe pothole causing hazards for commuters near square.",
        category_id="C001",
        taluka_name=taluka,
        original_language=PreferredLanguage.ENGLISH,
        policy_revision=live_repo.revision,
        answers=answers,
    )
    ikey = uuid4()
    receipt, replayed = svc.submit_grievance(citizen, req, idempotency_key=ikey)

    assert replayed is False
    # Would FAIL on commit 4e5f372 where receipt returned master D021 / 4d / auto=True!
    assert receipt.department_id == exp_dept
    assert receipt.department_name == exp_dept_name
    assert receipt.sla_days == exp_sla
    assert receipt.sla_due_at == now + timedelta(days=exp_sla)
    assert receipt.auto_resolution_allowed is exp_auto
    # Persisted grievance, event metadata, and idempotent replay all agree 100%
    assert created[0]["department_id"] == exp_dept
    assert created[0]["sla_days"] == exp_sla
    assert created[0]["auto_resolution_allowed"] is exp_auto
    assert events[0]["metadata"]["department_id"] == exp_dept
    assert events[0]["metadata"]["sla_days"] == exp_sla
    assert live_repo.saved_effective.original_deadline == now + timedelta(days=exp_sla)

    replay_receipt, was_replayed = svc.submit_grievance(citizen, req, idempotency_key=ikey)
    assert was_replayed is True
    assert replay_receipt == receipt


# ---------------------------------------------------------------------------
# FIX-04: Stale policy revision, lock ordering, unknown keys, urgent bypass & replay
# ---------------------------------------------------------------------------


def test_fix04_stale_revision_lock_order_unknown_keys_urgent_and_replay_after_upgrade():
    packs = _build_local_rule_packs()
    v2_snap = load_policy_snapshot_from_zip(_make_synthetic_zip("V2", packs["V2"]), requested_version="V2").snapshot
    v3_snap = load_policy_snapshot_from_zip(_make_synthetic_zip("V3", packs["V3"]), requested_version="V3").snapshot
    assert v2_snap and v3_snap
    now = datetime(2026, 12, 29, 6, 0, tzinfo=UTC)
    citizen = AuthenticatedUserContext(
        user_id=uuid4(),
        platform_role=PlatformRole.CITIZEN,
        is_active=True,
        taluka_name="Nanded",
        preferred_language=PreferredLanguage.ENGLISH,
        department_memberships=(),
    )

    # 1. Commit under V2
    svc_v2, repo_v2, created_v2, _, stored_rows = _make_wired_grievance_service(v2_snap, now=now)
    req_v2 = GrievanceCreateRequest(
        title="Pothole near bus stand",
        description="Deep pothole near bus stand causing daily traffic jams.",
        category_id="C001",
        taluka_name="Nanded",
        original_language=PreferredLanguage.ENGLISH,
        policy_revision=repo_v2.revision,
        answers={"landmark": "Bus Stand"},
    )
    ikey_v2 = uuid4()
    r_v2, replayed = svc_v2.submit_grievance(citizen, req_v2, idempotency_key=ikey_v2)
    assert replayed is False
    # Lock MUST be acquired BEFORE reading category master!
    assert repo_v2.events_log.index("shared_lock") < repo_v2.events_log.index("read_category")

    # 2. V3 activates -> retrying SAME committed V2 key MUST replay cleanly (NOT 409 stale!)
    svc_v3, repo_v3, created_v3, _, _ = _make_wired_grievance_service(
        v3_snap, now=now, existing_by_key=stored_rows
    )
    replay_after_v3, was_replayed = svc_v3.submit_grievance(citizen, req_v2, idempotency_key=ikey_v2)
    assert was_replayed is True
    assert replay_after_v3.grievance_id == r_v2.grievance_id
    assert len(created_v3) == 0

    # 3. Same key with DIFFERENT payload -> 409 IdempotencyConflictError
    altered_req = req_v2.model_copy(update={"title": "Different grievance title"})
    with pytest.raises(IdempotencyConflictError):
        svc_v3.submit_grievance(citizen, altered_req, idempotency_key=ikey_v2)

    # 4. BRAND NEW key with stale V2 policy_revision -> 409 POLICY_REVISION_STALE & key NOT consumed
    fresh_key = uuid4()
    with pytest.raises(PolicyConflictError) as exc_stale:
        svc_v3.submit_grievance(citizen, req_v2, idempotency_key=fresh_key)
    assert exc_stale.value.error_code == "POLICY_REVISION_STALE"
    assert len(created_v3) == 0

    # Retrying fresh_key with current V3 revision & valid answers (including boolean False) succeeds!
    req_v3_ok = GrievanceCreateRequest(
        title="Pothole near bus stand",
        description="Deep pothole near bus stand causing daily traffic jams.",
        category_id="C001",
        taluka_name="Nanded",
        original_language=PreferredLanguage.ENGLISH,
        policy_revision=repo_v3.revision,
        answers={"landmark": "Bus Stand", "access_blocked": False},
    )
    r_v3, _ = svc_v3.submit_grievance(citizen, req_v3_ok, idempotency_key=fresh_key)
    assert r_v3.sla_days == 2

    # 5. Unknown dynamic answer key -> 422 INVALID_DYNAMIC_ANSWERS (even when revision omitted!)
    req_unknown = GrievanceCreateRequest(
        title="Pothole near bus stand",
        description="Deep pothole near bus stand causing daily traffic jams.",
        category_id="C001",
        taluka_name="Nanded",
        original_language=PreferredLanguage.ENGLISH,
        answers={"landmark": "Bus Stand", "access_blocked": False, "rogue_key": "injected"},
    )
    with pytest.raises(PolicyValidationError) as exc_unk:
        svc_v3.submit_grievance(citizen, req_unknown, idempotency_key=uuid4())
    assert exc_unk.value.error_code == "INVALID_DYNAMIC_ANSWERS"

    # 6. Ordinary missing required answers -> 422 DYNAMIC_ANSWERS_INCOMPLETE
    req_incomplete = GrievanceCreateRequest(
        title="Pothole near bus stand",
        description="Deep pothole near bus stand causing daily traffic jams.",
        category_id="C001",
        taluka_name="Nanded",
        original_language=PreferredLanguage.ENGLISH,
        answers={"landmark": "Bus Stand"},
    )
    with pytest.raises(PolicyValidationError) as exc_inc:
        svc_v3.submit_grievance(citizen, req_incomplete, idempotency_key=uuid4())
    assert exc_inc.value.error_code == "DYNAMIC_ANSWERS_INCOMPLETE"

    # 7. Urgent / Protected C017 with missing answers -> NEVER delayed; records immediately!
    req_c017 = GrievanceCreateRequest(
        title="Urgent safety report",
        description="Immediate women safety concern requiring urgent human review.",
        category_id="C017",
        taluka_name="Nanded",
        original_language=PreferredLanguage.ENGLISH,
        policy_revision=repo_v3.revision,
        answers={},
    )
    r_c017, _ = svc_v3.submit_grievance(citizen, req_c017, idempotency_key=uuid4())
    assert r_c017.is_sensitive is True
    assert r_c017.auto_resolution_allowed is False
    assert repo_v3.saved_effective.requires_follow_up is True


# ---------------------------------------------------------------------------
# FIX-05: Effective SLA & policy propagation on GrievanceProjectionRow
# ---------------------------------------------------------------------------


def test_fix05_projection_row_and_service_use_effective_deadline_and_preserve_original():
    sub = datetime(2026, 12, 29, 0, 0, tzinfo=UTC)
    orig_due = sub + timedelta(days=5)  # 2027-01-03 (V1)
    eff_due = sub + timedelta(days=2)  # 2026-12-31 (V3)
    clock_now = datetime(2027, 1, 1, 0, 0, tzinfo=UTC)  # Overdue under V3, NOT under V1!

    row = GrievanceProjectionRow(
        id=uuid4(),
        tracking_number="NYAY-2026-FIX05TEST001",
        title="Pothole near bus stand",
        description="Pothole causing hazards.",
        original_language="en",
        category_id="C001",
        category_name="Roads and Infrastructure",
        subcategory_name="Potholes / damaged roads",
        department_id="D021",
        department_name="Road Inspection Cell",
        taluka_name="Nanded",
        location_description=None,
        status="SUBMITTED",
        priority="HIGH",
        sla_days=5,
        sla_due_at=orig_due,
        is_sensitive=False,
        identity_hiding=False,
        auto_resolution_allowed=True,
        submission_channel="WEB",
        submitted_at=sub,
        updated_at=sub,
        version=2,
        idempotency_key=None,
        request_fingerprint=None,
        current_category_sensitive=False,
        current_category_identity_hiding=False,
        current_category_auto_resolution_allowed=True,
        effective_sla_days=2,
        effective_sla_due_at=eff_due,
        effective_policy_version="V3",
        effective_human_review_required=True,
        effective_identity_protected=False,
        effective_auto_resolution_eligible=False,
    )
    assert row.sla_due_at == orig_due  # Original preserved
    assert row.resolved_sla_days == 2
    assert row.resolved_sla_due_at == eff_due

    svc = GrievanceService(None, None, None, None, None, None)  # type: ignore[arg-type]
    receipt = svc._build_receipt(row, now=clock_now)
    summary = svc._build_citizen_summary(row, now=clock_now)
    detail = svc._build_citizen_detail(row, now=clock_now)
    staff_q = svc._build_staff_queue_item(row, now=clock_now)
    staff_d = svc._build_staff_detail(row, now=clock_now)

    for view in (receipt, summary, detail, staff_q, staff_d):
        assert view.sla_days == 2
        assert view.sla_due_at == eff_due
        assert view.is_overdue is True
        assert view.remaining_seconds == 0
    assert receipt.auto_resolution_allowed is False
    assert detail.auto_resolution_allowed is False
    assert staff_d.auto_resolution_allowed is False


# ---------------------------------------------------------------------------
# FIX-06: Reconciliation consumer intent filtering & registry safety
# ---------------------------------------------------------------------------


def test_fix06_reconciliation_intents_filter_unchanged_routing_and_keep_payloads_pii_free():
    gid = uuid4()
    now = datetime(2026, 12, 29, 12, 0, tzinfo=UTC)

    # Deadline-only change (routing_changed=False) -> Raj only, ZERO Deven E03 work orders!
    ev_deadline_only = GrievancePolicyChangedEvent(
        event_id=compute_policy_change_event_id(
            grievance_id=gid, previous_policy_revision="v2-a", policy_revision="v3-b"
        ),
        grievance_id=gid,
        previous_policy_version="V2",
        policy_version="V3",
        previous_policy_revision="v2-a",
        policy_revision="v3-b",
        previous_department_id="D021",
        effective_department_id="D021",
        effective_deadline=now + timedelta(days=2),
        routing_changed=False,
        deadline_changed=True,
        review_changed=False,
        follow_up_required=False,
        evidence_mode=EvidenceMode.BEFORE_AFTER,
        occurred_at=now,
    )
    intents_dl = build_reconciliation_intents(ev_deadline_only)
    assert [c for c, _ in intents_dl] == [RAJ_E05_E07_CONSUMER]

    # Routing + deadline change -> both Deven and Raj with distinct deterministic keys
    ev_both = ev_deadline_only.model_copy(
        update={"previous_department_id": "D001", "routing_changed": True}
    )
    intents_both = build_reconciliation_intents(ev_both)
    assert [c for c, _ in intents_both] == [DEVEN_E03_CONSUMER, RAJ_E05_E07_CONSUMER]
    assert len({k for _, k in intents_both}) == 2

    # Unchanged event -> zero intents
    ev_noop = ev_deadline_only.model_copy(update={"deadline_changed": False})
    assert build_reconciliation_intents(ev_noop) == []

    # Payload strictly PII-free
    dumped = ev_both.model_dump(mode="json")
    for forbidden in ("title", "description", "citizen_id", "email", "phone", "answers"):
        assert forbidden not in dumped

    # Registry register / unregister
    reg = PolicyReconciliationRegistry()
    received: list[GrievancePolicyChangedEvent] = []

    class _MockConsumer:
        def on_grievance_policy_changed(self, event: GrievancePolicyChangedEvent) -> None:
            received.append(event)

    reg.register(DEVEN_E03_CONSUMER, _MockConsumer())
    assert DEVEN_E03_CONSUMER in reg.registered_names()
    reg.get(DEVEN_E03_CONSUMER).on_grievance_policy_changed(ev_both)  # type: ignore[union-attr]
    assert len(received) == 1
    reg.unregister(DEVEN_E03_CONSUMER)
    assert reg.get(DEVEN_E03_CONSUMER) is None
