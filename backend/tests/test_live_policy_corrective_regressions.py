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
    assert "vector_dims" in wf_text and "vector_norm" in wf_text
    assert "OPERATOR(extensions.<=>)" in wf_text
    assert "Rollback blocked: set app.allow_live_policy_rollback" in wf_text
    assert "scripts.ci.verify_extension_01_postgres check-junit" in wf_text
    assert "scripts.ci.verify_extension_01_postgres capture-fingerprint" in wf_text
    assert "scripts.ci.verify_extension_01_postgres compare-fingerprint" in wf_text
    assert "scripts.ci.verify_extension_01_postgres write-summary" in wf_text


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


# ---------------------------------------------------------------------------
# FIX-01 / FIX-02 / FIX-03 (Round 2): SQL special expressions, pgvector operator,
# disposable DSN safety & secret redaction
# ---------------------------------------------------------------------------


def test_r2_fix01_fix02_fix03_no_invalid_pg_catalog_current_user_and_valid_pgvector_operator():
    import yaml

    wf_path = REPO_ROOT / ".github" / "workflows" / "extension-01-live-policy-postgres.yml"
    wf_text = wf_path.read_text(encoding="utf-8")
    parsed_wf = yaml.safe_load(wf_text)
    assert isinstance(parsed_wf, dict) and "jobs" in parsed_wf

    files_to_audit = (
        wf_path,
        REPO_ROOT / "backend" / "tests" / "test_live_policy_postgres_integration.py",
        REPO_ROOT / "scripts" / "ci" / "verify_extension_01_postgres.py",
        REPO_ROOT / "scripts" / "sql" / "migrations" / "013_live_policy_schema.sql",
        REPO_ROOT / "scripts" / "sql" / "rollback" / "013_live_policy_schema.sql",
        REPO_ROOT / "scripts" / "sql" / "verification" / "extension_01_live_policy.sql",
    )
    for path in files_to_audit:
        content = path.read_text(encoding="utf-8")
        assert "pg_catalog.current_user" not in content.lower(), (
            f"Invalid pg_catalog.current_user found in {path.name}"
        )
        assert "pg_catalog.coalesce(" not in content.lower(), (
            f"Invalid pg_catalog.coalesce found in {path.name}"
        )

    assert "IF CURRENT_USER <> 'nyay_grievance_test'" in wf_text
    assert "OPERATOR(extensions.<=>)" in wf_text
    assert "cos_ortho" in wf_text and "cos_same" in wf_text
    assert "IS NULL" in wf_text
    assert "t.typname = 'vector'" in wf_text


def test_r2_fix02_disposable_database_url_validation_and_secret_redaction():
    from scripts.ci.verify_extension_01_postgres import validate_disposable_database_url

    secret_pw = "SUPER_SECRET_CANARY_PW_9911"
    valid_url = (
        f"postgresql+psycopg://nyay_grievance_test:{secret_pw}@127.0.0.1:54331/nyay_grievance_test"
    )
    assert validate_disposable_database_url(valid_url) == valid_url

    unsafe_urls = (
        "",
        f"postgresql+psycopg://nyay_grievance_test:{secret_pw}@db.example.supabase.co:54331/nyay_grievance_test",
        f"postgresql+psycopg://nyay_grievance_test:{secret_pw}@127.0.0.1:5432/nyay_grievance_test",
        f"postgresql+psycopg://nyay_grievance_test:{secret_pw}@127.0.0.1:54331/postgres",
        f"postgresql+psycopg://postgres:{secret_pw}@127.0.0.1:54331/nyay_grievance_test",
        f"postgresql+psycopg://nyay_grievance_test:{secret_pw}@127.0.0.1,evil.example.com:54331/nyay_grievance_test",
        f"postgresql+psycopg://nyay_grievance_test:{secret_pw}@127.0.0.1:54331/nyay_grievance_test?host=evil.example.com",
        f"postgresql+psycopg://nyay_grievance_test:{secret_pw}@127.0.0.1:54331/nyay_grievance_test?service=hosted_prod",
        f"postgresql+psycopg://nyay_grievance_test:{secret_pw}@127.0.0.1:54331/nyay_grievance_test?options=-c+search_path=public",
        f"postgresql+psycopg://nyay_grievance_test:{secret_pw}@127.0.0.1:54331/nyay_grievance_test?target_session_attrs=read-write",
    )
    for bad in unsafe_urls:
        with pytest.raises(RuntimeError) as exc_info:
            validate_disposable_database_url(bad)
        assert secret_pw not in str(exc_info.value)


def test_r2_fix04_fix05_pg_integration_profile_completeness_and_independence_contract():
    import backend.tests.test_live_policy_postgres_integration as pg_mod
    from scripts.ci.verify_extension_01_postgres import REQUIRED_POSTGRES_INTEGRATION_TESTS

    src = (
        REPO_ROOT / "backend" / "tests" / "test_live_policy_postgres_integration.py"
    ).read_text(encoding="utf-8")
    # FIX-04: complete profile upsert + completeness validation
    assert "display_name = EXCLUDED.display_name" in src
    assert "preferred_language = EXCLUDED.preferred_language" in src
    assert "taluka_name = EXCLUDED.taluka_name" in src
    assert "_ensure_complete_citizen_profile" in src

    # FIX-05: every mandatory test exists as an independent callable using isolated scratch DBs
    assert len(REQUIRED_POSTGRES_INTEGRATION_TESTS) == 10
    for fn_name in REQUIRED_POSTGRES_INTEGRATION_TESTS:
        fn = getattr(pg_mod, fn_name, None)
        assert callable(fn), f"Missing mandatory PG17 integration test {fn_name}"
    assert src.count("with _isolated_disposable_db()") >= len(REQUIRED_POSTGRES_INTEGRATION_TESTS)


def test_r2_fix06_strict_junit_accounting_multi_suite_identities_and_early_failure_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from scripts.ci.verify_extension_01_postgres import (
        MIN_OFFLINE_TESTS,
        REQUIRED_POSTGRES_INTEGRATION_TESTS,
        compare_baseline_fingerprints,
        compute_rows_sha256,
        evaluate_e01_junit_reports,
        main as ci_main,
    )

    def _make_xml(names: list[str], *, skipped: set[str] | None = None, failed: set[str] | None = None, multi: bool = False) -> str:
        skipped = skipped or set()
        failed = failed or set()

        def _tc_xml(n: str) -> str:
            if n in skipped:
                return f'<testcase name="{n}"><skipped message="skipped"/></testcase>'
            if n in failed:
                return f'<testcase name="{n}"><failure message="boom"/></testcase>'
            return f'<testcase name="{n}"/>'

        if not multi:
            body = "".join(_tc_xml(n) for n in names)
            return (
                f'<testsuite name="pytest" tests="{len(names)}" '
                f'failures="{len(failed)}" errors="0" skipped="{len(skipped)}">{body}</testsuite>'
            )
        half = max(1, len(names) // 2)
        p1, p2 = names[:half], names[half:]
        s1 = (
            f'<testsuite name="s1" tests="{len(p1)}" failures="0" errors="0" skipped="0">'
            + "".join(_tc_xml(n) for n in p1)
            + "</testsuite>"
        )
        s2 = (
            f'<testsuite name="s2" tests="{len(p2)}" failures="0" errors="0" skipped="0">'
            + "".join(_tc_xml(n) for n in p2)
            + "</testsuite>"
        )
        return f"<testsuites>{s1}{s2}</testsuites>"

    off_names = [f"test_offline_{i}" for i in range(MIN_OFFLINE_TESTS + 2)]
    pg_names = list(REQUIRED_POSTGRES_INTEGRATION_TESTS)

    off_xml = tmp_path / "offline.xml"
    pg_xml = tmp_path / "pg.xml"
    off_xml.write_text(_make_xml(off_names), encoding="utf-8")
    pg_xml.write_text(_make_xml(pg_names, multi=True), encoding="utf-8")

    # 1. Valid single + multi-suite XML passes
    ok, results, probs = evaluate_e01_junit_reports(offline_xml=off_xml, postgres_xml=pg_xml)
    assert ok is True and probs == []
    assert results["postgres_integration"].tests == 10

    # 2. Missing mandatory test identity fails even if total count == 7
    renamed_pg = pg_names[:-1] + ["test_pg_other_scenario"]
    pg_xml.write_text(_make_xml(renamed_pg), encoding="utf-8")
    ok, _, probs = evaluate_e01_junit_reports(offline_xml=off_xml, postgres_xml=pg_xml)
    assert ok is False and any("missing mandatory test scenarios" in p for p in probs)

    # 3. Skipped PG test fails
    pg_xml.write_text(_make_xml(pg_names, skipped={pg_names[0]}), encoding="utf-8")
    ok, _, probs = evaluate_e01_junit_reports(offline_xml=off_xml, postgres_xml=pg_xml)
    assert ok is False and any("skipped" in p for p in probs)

    # 4. Failed PG test fails
    pg_xml.write_text(_make_xml(pg_names, failed={pg_names[1]}), encoding="utf-8")
    ok, _, probs = evaluate_e01_junit_reports(offline_xml=off_xml, postgres_xml=pg_xml)
    assert ok is False and any("failures=1" in p for p in probs)

    # 5. Malformed / empty XML fails
    pg_xml.write_text("<testsuite broken", encoding="utf-8")
    ok, _, probs = evaluate_e01_junit_reports(offline_xml=off_xml, postgres_xml=pg_xml)
    assert ok is False and any("malformed" in p for p in probs)

    # 6. Early failure write-summary handles missing files cleanly and NEVER reports PASS
    summary_out = tmp_path / "step_summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_out))
    rc = ci_main(
        [
            "write-summary",
            "--offline",
            str(tmp_path / "missing_off.xml"),
            "--postgres",
            str(tmp_path / "missing_pg.xml"),
            "--stage",
            "Preflight PG17=failure",
        ]
    )
    assert rc == 0
    md = summary_out.read_text(encoding="utf-8")
    assert "`FAIL`" in md and "`PASS`" not in md

    # 7. Deterministic fingerprint detects content drift even when row counts stay 16 and 800
    t_rows = [(f"Taluka-{i}",) for i in range(16)]
    h_rows_1 = [(f"G{i:04d}", "orig text") for i in range(800)]
    h_rows_2 = list(h_rows_1)
    h_rows_2[42] = ("G0042", "mutated text")
    _, t_sha = compute_rows_sha256("app.talukas", ("name",), t_rows)
    _, h_sha1 = compute_rows_sha256("app.mock_grievance_history", ("grievance_id", "complaint_text"), h_rows_1)
    _, h_sha2 = compute_rows_sha256("app.mock_grievance_history", ("grievance_id", "complaint_text"), h_rows_2)
    fp1 = {"talukas": {"count": 16, "sha256": t_sha}, "mock_grievance_history": {"count": 800, "sha256": h_sha1}}
    fp2 = {"talukas": {"count": 16, "sha256": t_sha}, "mock_grievance_history": {"count": 800, "sha256": h_sha2}}
    assert compare_baseline_fingerprints(fp1, fp1) == (True, [])
    ok_cmp, cmp_probs = compare_baseline_fingerprints(fp1, fp2)
    assert ok_cmp is False and any("content digest drifted" in p for p in cmp_probs)


def test_r3_fix01_fix02_explicit_returning_and_zero_personal_paths():
    """Verify explicit PostgreSQL RETURNING for ON CONFLICT DO NOTHING and zero hardcoded user paths."""
    from sqlalchemy.dialects import postgresql

    from backend.app.repositories.live_policy import LivePolicyRepository

    repo_src = (
        REPO_ROOT / "backend" / "app" / "repositories" / "live_policy.py"
    ).read_text(encoding="utf-8")
    assert ".returning(GrievancePolicyHistory.event_id)" in repo_src
    assert ".returning(PolicyReconciliationDelivery.id)" in repo_src
    assert "res.rowcount" not in repo_src

    # Verify compiled SQL statements carry ON CONFLICT DO NOTHING RETURNING and handle inserted vs conflict
    executed_sqls: list[str] = []

    class _FakeExecResult:
        def __init__(self, val):
            self._val = val

        def scalar_one_or_none(self):
            return self._val

    class _FakeSession:
        def __init__(self, return_values: list[object]):
            self._vals = list(return_values)

        def execute(self, stmt):
            compiled = str(stmt.compile(dialect=postgresql.dialect()))
            executed_sqls.append(compiled)
            return _FakeExecResult(self._vals.pop(0))

        def flush(self):
            return None

    gid = uuid4()
    ev_id = uuid4()
    now = datetime(2026, 12, 29, 12, 0, tzinfo=UTC)
    event = GrievancePolicyChangedEvent(
        event_id=ev_id,
        grievance_id=gid,
        previous_policy_version="V1",
        policy_version="V2",
        previous_policy_revision="v1-aaa",
        policy_revision="v2-bbb",
        previous_department_id="D001",
        effective_department_id="D021",
        effective_deadline=now + timedelta(days=4),
        routing_changed=True,
        deadline_changed=True,
        review_changed=False,
        follow_up_required=True,
        evidence_mode=EvidenceMode.ORIGINAL,
        occurred_at=now,
    )

    # First insert returns event_id -> True; duplicate conflict returns None -> False
    repo = LivePolicyRepository(_FakeSession([ev_id, None, uuid4(), None]))  # type: ignore[arg-type]
    assert repo.record_policy_history_event(event=event, previous_deadline=now + timedelta(days=5)) is True
    assert repo.record_policy_history_event(event=event, previous_deadline=now + timedelta(days=5)) is False
    assert "ON CONFLICT (event_id) DO NOTHING RETURNING" in executed_sqls[0]

    # Enqueue deliveries: first returns UUID (counted), second conflicts -> None (not counted)
    inserted_cnt = repo.enqueue_reconciliation_deliveries(
        event=event,
        intents=[(DEVEN_E03_CONSUMER, "k1"), (RAJ_E05_E07_CONSUMER, "k2")],
    )
    assert inserted_cnt == 1
    assert "ON CONFLICT (idempotency_key) DO NOTHING RETURNING" in executed_sqls[2]

    # No hardcoded personal Windows paths in any E01 test file
    for test_file in (
        "test_live_policy_contracts.py",
        "test_live_policy_unit_and_demo.py",
        "test_live_policy_corrective_regressions.py",
        "test_live_policy_postgres_integration.py",
    ):
        txt = (REPO_ROOT / "backend" / "tests" / test_file).read_text(encoding="utf-8")
        assert "C:\\Users\\" not in txt, f"Hardcoded personal path found in {test_file}"


# ---------------------------------------------------------------------------
# Round 4: FIX-01 (Strict Version Columns & Completeness), FIX-02 (Ordered
# Activation), FIX-03 (Closed Grievance Historical Policy Preservation)
# ---------------------------------------------------------------------------


def test_r4_fix01_version_specific_required_columns_and_completeness_contract():
    from backend.app.policies.live.loader import (
        load_policy_snapshot_from_csv_texts,
        validate_snapshot_completeness,
    )
    from scripts.verify_live_policy import _synthetic_complete_v2_v4_csvs

    complete = _synthetic_complete_v2_v4_csvs()

    # 1. Valid complete V2, V3, V4 accepted with enforce_completeness=True
    for ver in ("V2", "V3", "V4"):
        res = load_policy_snapshot_from_csv_texts(
            policy_version=ver, csv_texts=complete[ver], enforce_completeness=True
        )
        assert res.valid is True and res.snapshot is not None, f"{ver} failed: {res.errors}"
        assert validate_snapshot_completeness(res.snapshot) == ()

    # 2. V3 missing evidence_mode column rejected
    v3_no_ev = dict(complete["V3"])
    v3_no_ev["grievance_category_master.csv"] = (
        "\n".join(line.rsplit(",", 1)[0] for line in v3_no_ev["grievance_category_master.csv"].splitlines())
        + "\n"
    )
    r_v3_no_ev = load_policy_snapshot_from_csv_texts(
        policy_version="V3", csv_texts=v3_no_ev, enforce_completeness=True
    )
    assert r_v3_no_ev.valid is False
    assert any(
        e.code == "MISSING_REQUIRED_COLUMN" and "evidence_mode" in e.message
        for e in r_v3_no_ev.errors
    )

    # 3. V4 missing escalation_hours column rejected
    v4_no_esc = dict(complete["V4"])
    v4_no_esc["grievance_category_master.csv"] = (
        "\n".join(line.rsplit(",", 1)[0] for line in v4_no_esc["grievance_category_master.csv"].splitlines())
        + "\n"
    )
    r_v4_no_esc = load_policy_snapshot_from_csv_texts(
        policy_version="V4", csv_texts=v4_no_esc, enforce_completeness=True
    )
    assert r_v4_no_esc.valid is False
    assert any(
        e.code == "MISSING_REQUIRED_COLUMN" and "escalation_hours" in e.message
        for e in r_v4_no_esc.errors
    )

    # 4. V4 missing evidence_mode column rejected
    v4_no_ev = dict(complete["V4"])
    v4_no_ev["grievance_category_master.csv"] = v4_no_ev["grievance_category_master.csv"].replace(
        ",evidence_mode,", ",", 1
    )
    r_v4_no_ev = load_policy_snapshot_from_csv_texts(
        policy_version="V4", csv_texts=v4_no_ev, enforce_completeness=True
    )
    assert r_v4_no_ev.valid is False
    assert any(
        e.code == "MISSING_REQUIRED_COLUMN" and "evidence_mode" in e.message
        for e in r_v4_no_ev.errors
    )

    # 5. V4 invalid escalation_hours (zero / negative / malformed) rejected
    for bad_esc in ("0|6", "-2|6", "12", "12|6|3", "abc|6"):
        v4_bad_esc = dict(complete["V4"])
        v4_bad_esc["grievance_category_master.csv"] = v4_bad_esc[
            "grievance_category_master.csv"
        ].replace(",12|6", f",{bad_esc}", 1)
        r_bad = load_policy_snapshot_from_csv_texts(
            policy_version="V4", csv_texts=v4_bad_esc, enforce_completeness=True
        )
        assert r_bad.valid is False
        assert any(e.code == "INVALID_ESCALATION_HOURS" for e in r_bad.errors)

    # 6. Incomplete V3 missing C001 and its local rules rejected
    v3_no_c001 = dict(complete["V3"])
    v3_no_c001["grievance_category_master.csv"] = (
        "\n".join(
            l
            for l in v3_no_c001["grievance_category_master.csv"].splitlines()
            if not l.startswith("C001,")
        )
        + "\n"
    )
    v3_no_c001["local_rules.csv"] = (
        "\n".join(
            l
            for l in v3_no_c001["local_rules.csv"].splitlines()
            if not l.startswith("C001,")
        )
        + "\n"
    )
    r_no_c001 = load_policy_snapshot_from_csv_texts(
        policy_version="V3", csv_texts=v3_no_c001, enforce_completeness=True
    )
    assert r_no_c001.valid is False
    codes = {e.code for e in r_no_c001.errors}
    assert "MISSING_REQUIRED_CATEGORY" in codes
    assert "INCOMPLETE_CATEGORY_SET" in codes
    assert "INCOMPLETE_LOCAL_RULES" in codes

    # 7. Missing required department rejected
    small_v2 = _synthetic_v2_v4_csvs()["V2"]
    r_small = load_policy_snapshot_from_csv_texts(
        policy_version="V2", csv_texts=small_v2, enforce_completeness=True
    )
    assert r_small.valid is False
    assert any(e.code == "MISSING_REQUIRED_DEPARTMENT" for e in r_small.errors)


def test_r4_fix02_ordered_policy_activation_sequence_helper_and_service_guards():
    from backend.app.services.live_policy import (
        LivePolicyAdminService,
        expected_next_policy_version,
    )
    from scripts.verify_live_policy import _synthetic_complete_v2_v4_csvs

    assert expected_next_policy_version("V1") == "V2"
    assert expected_next_policy_version("V2") == "V3"
    assert expected_next_policy_version("V3") == "V4"
    assert expected_next_policy_version("V4") == "V5"

    complete = _synthetic_complete_v2_v4_csvs()
    v2_load = load_policy_snapshot_from_zip(
        _make_synthetic_zip("V2", complete["V2"]), requested_version="V2", enforce_completeness=True
    )
    v3_load = load_policy_snapshot_from_zip(
        _make_synthetic_zip("V3", complete["V3"]), requested_version="V3", enforce_completeness=True
    )
    v4_load = load_policy_snapshot_from_zip(
        _make_synthetic_zip("V4", complete["V4"]), requested_version="V4", enforce_completeness=True
    )
    assert v2_load.snapshot and v3_load.snapshot and v4_load.snapshot

    class _StubRepo:
        def __init__(self, active_ver: str, active_snap):
            self.active_ver = active_ver
            self.active_snap = active_snap
            self.active_rev = f"{active_ver.lower()}-{active_snap.snapshot_fingerprint[:12]}"
            self.open_grievances: list[object] = []

        def tables_present(self):
            return True

        def acquire_exclusive_policy_lock(self):
            return None

        def load_active_snapshot(self):
            return (
                self.active_snap,
                ActivePolicySummary(
                    policy_version=self.active_ver,
                    policy_revision=self.active_rev,
                    activated_at=datetime(2026, 12, 29, 0, 0, tzinfo=UTC),
                    category_count=len(self.active_snap.categories),
                    department_count=len(self.active_snap.departments),
                    field_count=len(self.active_snap.fields),
                    local_rule_count=len(self.active_snap.local_rules),
                    snapshot_fingerprint=self.active_snap.snapshot_fingerprint,
                ),
                uuid4(),
            )

        def get_version_row_by_name(self, name):
            return None

        def list_open_grievances(self):
            return self.open_grievances

    # Reject V1 -> V3, V1 -> V4, V2 -> V4, V3 -> V2, V4 -> V2, V4 -> V3
    for active_ver, active_snap, bad_load, exp_next in (
        ("V1", v2_load.snapshot, v3_load, "V2"),
        ("V1", v2_load.snapshot, v4_load, "V2"),
        ("V2", v2_load.snapshot, v4_load, "V3"),
        ("V3", v3_load.snapshot, v2_load, "V4"),
        ("V4", v4_load.snapshot, v2_load, "V5"),
        ("V4", v4_load.snapshot, v3_load, "V5"),
    ):
        repo = _StubRepo(active_ver, active_snap)
        svc = LivePolicyAdminService(None)  # type: ignore[arg-type]
        svc._repo = repo  # type: ignore[assignment]
        with pytest.raises(PolicyConflictError) as exc_info:
            svc.activate_snapshot(
                load_result=bad_load,
                actor_user_id=uuid4(),
                expected_policy_revision=repo.active_rev,
                expected_snapshot_fingerprint=bad_load.snapshot.snapshot_fingerprint,  # type: ignore[union-attr]
            )
        assert exc_info.value.error_code == "INVALID_POLICY_VERSION_TRANSITION"
        assert exc_info.value.fields[0]["active_version"] == active_ver
        assert exc_info.value.fields[0]["requested_version"] == bad_load.snapshot.policy_version  # type: ignore[union-attr]
        assert exc_info.value.fields[0]["expected_next_version"] == exp_next

    # Open grievance referencing a removed category -> rejected cleanly!
    repo_open = _StubRepo("V2", v2_load.snapshot)
    repo_open.open_grievances = [
        SimpleNamespace(id=uuid4(), category_id="C999", taluka_name="Nanded")
    ]
    svc_open = LivePolicyAdminService(None)  # type: ignore[arg-type]
    svc_open._repo = repo_open  # type: ignore[assignment]
    with pytest.raises(PolicyValidationError) as exc_cov:
        svc_open.activate_snapshot(
            load_result=v3_load,
            actor_user_id=uuid4(),
            expected_policy_revision=repo_open.active_rev,
            expected_snapshot_fingerprint=v3_load.snapshot.snapshot_fingerprint,
        )
    assert any(f.get("code") == "OPEN_GRIEVANCE_CATEGORY_REMOVED" for f in exc_cov.value.fields)


def test_r4_fix03_closed_grievance_historical_policy_scenario_a_b_and_staff_redaction():
    from backend.app.services.live_policy import (
        DatabaseLivePolicyResolver,
        GrievancePolicyService,
    )
    from scripts.verify_live_policy import _synthetic_complete_v2_v4_csvs

    complete = _synthetic_complete_v2_v4_csvs()
    v2_snap = load_policy_snapshot_from_zip(
        _make_synthetic_zip("V2", complete["V2"]), requested_version="V2", enforce_completeness=True
    ).snapshot
    v4_snap = load_policy_snapshot_from_zip(
        _make_synthetic_zip("V4", complete["V4"]), requested_version="V4", enforce_completeness=True
    ).snapshot
    assert v2_snap and v4_snap

    sub_dt = datetime(2026, 12, 29, 0, 0, tzinfo=UTC)
    citizen_id = uuid4()
    legacy_gid = uuid4()
    v2_closed_gid = uuid4()
    v2_ver_id = uuid4()

    legacy_g = SimpleNamespace(
        id=legacy_gid,
        citizen_id=citizen_id,
        category_id="C001",
        department_id="D001",
        taluka_name="Nanded",
        status="CLOSED",
        priority="HIGH",
        sla_days=5,
        sla_due_at=sub_dt + timedelta(days=5),
        submitted_at=sub_dt,
        updated_at=sub_dt + timedelta(days=2),
        is_sensitive=False,
        identity_hiding=False,
        auto_resolution_allowed=True,
        version=2,
    )
    v2_closed_g = SimpleNamespace(
        id=v2_closed_gid,
        citizen_id=citizen_id,
        category_id="C017",
        department_id="D017",
        taluka_name="Nanded",
        status="CLOSED",
        priority="CRITICAL",
        sla_days=1,
        sla_due_at=sub_dt + timedelta(days=1),
        submitted_at=sub_dt,
        updated_at=sub_dt + timedelta(hours=6),
        is_sensitive=True,
        identity_hiding=True,
        auto_resolution_allowed=False,
        version=3,
    )
    v2_eff_row = SimpleNamespace(
        grievance_id=v2_closed_gid,
        policy_version_id=v2_ver_id,
        policy_version="V2",
        policy_revision=f"v2-{v2_snap.snapshot_fingerprint[:12]}",
        effective_department_id="D017",
        effective_department_name="District Women Support Cell",
        effective_assignee="District Women Support Cell - Duty Officer (Demo)",
        mock_webhook_id="MOCK-WEBHOOK-D017",
        effective_sla_days=1,
        original_submitted_at=sub_dt,
        original_deadline=sub_dt + timedelta(days=1),
        effective_deadline=sub_dt + timedelta(days=1),
        local_rule_applied=False,
        sensitive=True,
        identity_hiding=True,
        identity_protected=True,
        master_auto_resolution_allowed=False,
        human_review_required=True,
        auto_resolution_eligible=False,
        review_reasons=["SENSITIVE_CATEGORY", "IDENTITY_HIDING_CATEGORY"],
        missing_fields=[],
        invalid_fields=[],
        requires_follow_up=False,
        evidence_mode="ORIGINAL",
        supervisor_hours=24,
        senior_officer_hours=12,
        resolved_at=sub_dt,
    )

    class _ClosedStubRepo:
        def get_grievance_by_id(self, gid):
            return {legacy_gid: legacy_g, v2_closed_gid: v2_closed_g}.get(gid)

        def load_active_snapshot(self):
            return (
                v4_snap,
                ActivePolicySummary(
                    policy_version="V4",
                    policy_revision=f"v4-{v4_snap.snapshot_fingerprint[:12]}",
                    activated_at=sub_dt,
                    category_count=len(v4_snap.categories),
                    department_count=len(v4_snap.departments),
                    field_count=len(v4_snap.fields),
                    local_rule_count=len(v4_snap.local_rules),
                    snapshot_fingerprint=v4_snap.snapshot_fingerprint,
                ),
                uuid4(),
            )

        def get_answers_for_grievance(self, gid):
            if gid == v2_closed_gid:
                return {"recurring": True, "private_note": "Sensitive citizen detail"}
            return {}

        def get_effective_policy_row(self, gid):
            return v2_eff_row if gid == v2_closed_gid else None

        def load_snapshot_by_version_id(self, vid):
            return v2_snap if vid == v2_ver_id else None

        def get_version_row_by_name(self, name):
            return None

        def get_category_by_id(self, cid):
            return SimpleNamespace(category="Roads and Infrastructure", subcategory="Potholes / damaged roads")

        def get_department_by_id(self, did):
            return SimpleNamespace(department_name="Public Works Department", mock_webhook_id="MOCK-WEBHOOK-D001")

    stub = _ClosedStubRepo()
    resolver = DatabaseLivePolicyResolver(None)  # type: ignore[arg-type]
    resolver._repo = stub  # type: ignore[assignment]

    # Scenario B: Legacy CLOSED grievance does NOT adopt V4 D021 / 3d / missing_fields!
    eff_leg = resolver.get_effective_policy_for_grievance(grievance_id=legacy_gid)
    assert eff_leg.policy_version == "V1"
    assert eff_leg.effective_department_id == "D001"
    assert eff_leg.effective_sla_days == 5
    assert eff_leg.effective_deadline == sub_dt + timedelta(days=5)
    assert eff_leg.requires_follow_up is False
    assert eff_leg.missing_fields == ()
    assert eff_leg.required_fields == ()

    # Scenario A: V2-closed protected grievance uses V2 fields only & redacts free-text answers for staff!
    eff_v2 = resolver.get_effective_policy_for_grievance(grievance_id=v2_closed_gid)
    assert eff_v2.policy_version == "V2"
    assert eff_v2.identity_protected is True
    assert eff_v2.human_review_required is True
    assert eff_v2.auto_resolution_eligible is False
    assert eff_v2.requires_follow_up is False
    assert [f.field_id for f in eff_v2.required_fields] == ["recurring"]

    pol_svc = GrievancePolicyService(None)  # type: ignore[arg-type]
    pol_svc._repo = stub  # type: ignore[assignment]
    pol_svc._resolver = resolver

    from backend.app.schemas.auth import DepartmentMembershipSummary
    from backend.app.schemas.identity import DepartmentRole

    staff_ctx = AuthenticatedUserContext(
        user_id=uuid4(),
        platform_role=PlatformRole.STAFF,
        is_active=True,
        taluka_name="Nanded",
        preferred_language=PreferredLanguage.ENGLISH,
        department_memberships=(
            DepartmentMembershipSummary(department_id="D017", department_role=DepartmentRole.OFFICER),
        ),
    )
    staff_resp = pol_svc.get_grievance_policy(staff_ctx, v2_closed_gid)
    assert staff_resp.submitted_answers["private_note"] == "[REDACTED]"
    assert staff_resp.submitted_answers["recurring"] is True

    citizen_ctx = AuthenticatedUserContext(
        user_id=citizen_id,
        platform_role=PlatformRole.CITIZEN,
        is_active=True,
        taluka_name="Nanded",
        preferred_language=PreferredLanguage.ENGLISH,
        department_memberships=(),
    )
    cit_resp = pol_svc.get_grievance_policy(citizen_ctx, v2_closed_gid)
    assert cit_resp.submitted_answers["private_note"] == "Sensitive citizen detail"
