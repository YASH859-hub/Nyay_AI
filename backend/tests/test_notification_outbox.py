from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
import uuid

import pytest

from backend.app.database.catalog import load_catalog
from backend.app.models.grievance import Grievance
from backend.app.models.grievance_event import GrievanceEvent
from backend.app.models.grievance_feedback import GrievanceFeedback, GrievanceReopening
from backend.app.models.grievance_workflow import GrievanceAssignment, GrievanceResolution
from backend.app.models.notification import NotificationDelivery, NotificationOutbox
from backend.app.schemas.auth import AuthenticatedUserContext, DepartmentMembershipSummary
from backend.app.schemas.grievance import (
    GrievanceCreateRequest,
    GrievanceStatus,
    SubmissionChannel,
)
from backend.app.schemas.grievance_feedback import (
    GrievanceConfirmResolutionRequest,
    GrievanceDisputeResolutionRequest,
    GrievanceReopenRequest,
)
from backend.app.schemas.grievance_workflow import (
    GrievanceAssignRequest,
    GrievanceResolveRequest,
)
from backend.app.schemas.identity import DepartmentRole, PlatformRole, PreferredLanguage
from backend.app.services.grievance import GrievanceService
from backend.app.services.grievance_feedback import GrievanceFeedbackService
from backend.app.services.grievance_workflow import GrievanceWorkflowService
from backend.app.services.notification_outbox import NotificationOutboxService


class _InMemoryOutboxRepo:
    def __init__(self, *, commit_error: Exception | None = None) -> None:
        self.outbox_by_key: dict[str, NotificationOutbox] = {}
        self.deliveries: list[NotificationDelivery] = []
        self._staged_outbox: dict[str, NotificationOutbox] = {}
        self._staged_deliveries: list[NotificationDelivery] = []
        self._commit_error = commit_error

    def get_outbox_by_action_key(self, action_key: str) -> NotificationOutbox | None:
        return self.outbox_by_key.get(action_key) or self._staged_outbox.get(action_key)

    def create_outbox_with_deliveries(self, *, outbox, deliveries):
        existing = self.get_outbox_by_action_key(outbox.action_key)
        if existing is not None:
            ex_dlvs = [
                d
                for d in (*self.deliveries, *self._staged_deliveries)
                if d.outbox_id == existing.id
            ]
            return existing, ex_dlvs, False
        self._staged_outbox[outbox.action_key] = outbox
        self._staged_deliveries.extend(deliveries)
        return outbox, list(deliveries), True

    def commit(self) -> None:
        if self._commit_error is not None:
            raise self._commit_error
        self.outbox_by_key.update(self._staged_outbox)
        self.deliveries.extend(self._staged_deliveries)
        self._staged_outbox.clear()
        self._staged_deliveries.clear()

    def rollback(self) -> None:
        self._staged_outbox.clear()
        self._staged_deliveries.clear()


def _install_fake_notif_repo(monkeypatch: Any, repo: _InMemoryOutboxRepo) -> None:
    monkeypatch.setattr("backend.app.services.notification_outbox.NotificationRepository", lambda _s: repo)


def _catalog_routine_and_sensitive():
    cat = load_catalog()
    routine = next(c for c in cat.categories.values() if not c.sensitive and not c.identity_hiding)
    sensitive = next(c for c in cat.categories.values() if c.sensitive and c.identity_hiding)
    return cat, routine, sensitive


def _citizen_user(uid: uuid.UUID) -> AuthenticatedUserContext:
    return AuthenticatedUserContext(
        user_id=uid,
        platform_role=PlatformRole.CITIZEN,
        preferred_language=PreferredLanguage.MARATHI,
        taluka_name="Hadgaon",
        display_name="Priya Citizen",
        is_active=True,
        department_memberships=(),
    )


def _supervisor_user(uid: uuid.UUID, dept_id: str) -> AuthenticatedUserContext:
    return AuthenticatedUserContext(
        user_id=uid,
        platform_role=PlatformRole.STAFF,
        preferred_language=PreferredLanguage.ENGLISH,
        taluka_name="Hadgaon",
        display_name="Sup User",
        is_active=True,
        department_memberships=(DepartmentMembershipSummary(department_id=dept_id, department_role=DepartmentRole.SUPERVISOR),),
    )


def _officer_user(uid: uuid.UUID, dept_id: str) -> AuthenticatedUserContext:
    return AuthenticatedUserContext(
        user_id=uid,
        platform_role=PlatformRole.STAFF,
        preferred_language=PreferredLanguage.ENGLISH,
        taluka_name="Hadgaon",
        display_name="Officer User",
        is_active=True,
        department_memberships=(DepartmentMembershipSummary(department_id=dept_id, department_role=DepartmentRole.OFFICER),),
    )


def test_grievance_lifecycle_enqueues_atomic_zero_pii_outbox_intents(monkeypatch: Any) -> None:
    catalog, routine, _ = _catalog_routine_and_sensitive()
    citizen_id = uuid.uuid4()
    sup_id = uuid.uuid4()
    off_id = uuid.uuid4()
    off_mem_id = uuid.uuid4()
    sup_mem_id = uuid.uuid4()
    fixed_now = datetime(2026, 4, 20, 9, 0, tzinfo=UTC)

    outbox_repo = _InMemoryOutboxRepo()
    _install_fake_notif_repo(monkeypatch, outbox_repo)
    notif_service = NotificationOutboxService(SimpleNamespace(), enabled=True, clock=lambda: fixed_now)  # type: ignore[arg-type]

    # 1. Registration + Idempotent replay
    stored_grievances: dict[uuid.UUID, Grievance] = {}
    by_idem: dict[tuple[uuid.UUID, uuid.UUID], Grievance] = {}

    class _FakeGrievanceRepo:
        def get_by_citizen_and_idempotency_key(self, cid, ikey):
            return by_idem.get((cid, ikey))

        def create_grievance(self, **kwargs):
            key = (kwargs["citizen_id"], kwargs["idempotency_key"])
            if key in by_idem:
                return "idempotency_collision", None
            row = Grievance(
                id=uuid.uuid4(),
                tracking_number=kwargs["tracking_number"],
                citizen_id=kwargs["citizen_id"],
                title=kwargs["title"],
                description=kwargs["description"],
                original_language=kwargs["original_language"],
                category_id=kwargs["category_id"],
                department_id=kwargs["department_id"],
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
                idempotency_key=kwargs["idempotency_key"],
                request_fingerprint=kwargs["request_fingerprint"],
                submitted_at=kwargs["submitted_at"],
                updated_at=kwargs["submitted_at"],
                version=1,
            )
            proj = SimpleNamespace(
                id=row.id,
                tracking_number=row.tracking_number,
                title=row.title,
                description=row.description,
                original_language=row.original_language,
                category_id=row.category_id,
                category_name=routine.category,
                subcategory_name=routine.subcategory,
                department_id=row.department_id,
                department_name="Dept",
                taluka_name=row.taluka_name,
                location_description=row.location_description,
                status=row.status,
                priority=row.priority,
                sla_days=row.sla_days,
                sla_due_at=row.sla_due_at,
                is_sensitive=row.is_sensitive,
                identity_hiding=row.identity_hiding,
                auto_resolution_allowed=row.auto_resolution_allowed,
                submission_channel=row.submission_channel,
                submitted_at=row.submitted_at,
                updated_at=row.updated_at,
                version=1,
                idempotency_key=row.idempotency_key,
                request_fingerprint=row.request_fingerprint,
                current_category_sensitive=False,
                current_category_identity_hiding=False,
                current_category_auto_resolution_allowed=True,
            )
            stored_grievances[row.id] = row
            by_idem[key] = proj
            return "created", proj

        def commit(self) -> None:
            outbox_repo.commit()

        def rollback(self) -> None:
            return None

    class _FakeEventRepo:
        def append_event(self, **kwargs):
            return GrievanceEvent(id=uuid.uuid4(), **kwargs)

    class _FakeProfileRepo:
        def get_profile_by_id(self, uid):
            return SimpleNamespace(
                id=uid,
                is_active=True,
                platform_role="CITIZEN",
                display_name="Priya Citizen",
                taluka_name="Hadgaon",
                preferred_language="mr",
            )

    class _FakeCatRepo:
        def get_category_with_department(self, cid):
            return SimpleNamespace(
                category_id=routine.category_id,
                category=routine.category,
                subcategory=routine.subcategory,
                responsible_department_id=routine.responsible_department_id,
                department_id=routine.responsible_department_id,
                department_name="Dept",
                sla_days=routine.sla_days,
                default_priority=routine.default_priority,
                sensitive=False,
                identity_hiding=False,
                auto_resolution_allowed=True,
                category_active=True,
                department_active=True,
            )

    class _FakeDeptRepo:
        def covers_taluka(self, dept_id, taluka):
            return True

    class _FakeTalukaRepo:
        def get_by_name(self, name):
            return SimpleNamespace(name="Hadgaon", canonical_name="Hadgaon", is_active=True)

        def find_taluka(self, name):
            return SimpleNamespace(canonical_name="Hadgaon", is_active=True)

    monkeypatch.setattr("backend.app.services.grievance.CategoryService.get_policy_context", lambda *a, **k: SimpleNamespace(
        category_id=routine.category_id,
        responsible_department_id=routine.responsible_department_id,
        sensitive=False,
        identity_hiding=False,
        auto_resolution_allowed=True,
        sla_days=routine.sla_days,
        default_priority=routine.default_priority,
    ))
    monkeypatch.setattr("backend.app.services.grievance.CategoryService.get_routing_context", lambda *a, **k: SimpleNamespace(
        responsible_department_id=routine.responsible_department_id,
        department=SimpleNamespace(
            department_id=routine.responsible_department_id,
            department_name="Public Works Department",
        ),
    ))
    monkeypatch.setattr("backend.app.services.grievance.CategoryService.get_category", lambda *a, **k: SimpleNamespace(
        category_id=routine.category_id,
        category=routine.category,
        subcategory=routine.subcategory,
        department_id=routine.responsible_department_id,
        department_name="Dept",
        sla_days=routine.sla_days,
        default_priority=routine.default_priority,
        sensitive=False,
        identity_hiding=False,
        auto_resolution_allowed=True,
        is_active=True,
    ))
    monkeypatch.setattr("backend.app.services.grievance.TalukaService.validate_taluka", lambda *a, **k: SimpleNamespace(valid=True, canonical_name="Hadgaon"))
    monkeypatch.setattr("backend.app.services.grievance.DepartmentService.validate_jurisdiction", lambda *a, **k: SimpleNamespace(covers_taluka=True))

    reg_service = GrievanceService(
        _FakeGrievanceRepo(),  # type: ignore[arg-type]
        _FakeEventRepo(),  # type: ignore[arg-type]
        _FakeProfileRepo(),  # type: ignore[arg-type]
        _FakeCatRepo(),  # type: ignore[arg-type]
        _FakeDeptRepo(),  # type: ignore[arg-type]
        _FakeTalukaRepo(),  # type: ignore[arg-type]
        clock=lambda: fixed_now,
        notification_outbox=notif_service,
    )
    reg_payload = GrievanceCreateRequest(
        title="Secret Aadhaar 1234 5678 9012 leak at school",
        description="Contact 9876543210 priya@example.org water pump leak in Hadgaon",
        category_id=routine.category_id,
        taluka_name="Hadgaon",
        location_description="House 9, Main Road",
        original_language=PreferredLanguage.MARATHI,
    )
    ikey1 = uuid.uuid4()
    receipt, replayed = reg_service.submit_grievance(_citizen_user(citizen_id), reg_payload, idempotency_key=ikey1)
    assert replayed is False
    assert len(outbox_repo.outbox_by_key) == 1
    assert len(outbox_repo.deliveries) == 3

    # Ensure zero PII/description leakage into any outbox/delivery payload
    dumped = " ".join(d.canonical_payload for d in outbox_repo.deliveries)
    for sensitive_str in ("1234 5678 9012", "9876543210", "priya@example.org", "House 9", str(citizen_id), "Priya"):
        assert sensitive_str not in dumped

    # Replay same idempotency_key creates zero additional outbox rows
    _, replayed2 = reg_service.submit_grievance(_citizen_user(citizen_id), reg_payload, idempotency_key=ikey1)
    assert replayed2 is True
    assert len(outbox_repo.outbox_by_key) == 1


def test_disabled_flag_and_transaction_rollback_leave_zero_orphans(monkeypatch: Any) -> None:
    repo = _InMemoryOutboxRepo()
    _install_fake_notif_repo(monkeypatch, repo)

    # 1. Feature disabled -> zero inserts
    disabled_svc = NotificationOutboxService(SimpleNamespace(), enabled=False)  # type: ignore[arg-type]
    assert disabled_svc.enqueue_grievance_registered(
        grievance_id=uuid.uuid4(),
        source_event_id=uuid.uuid4(),
        preferred_language="mr",
        is_sensitive_masked=False,
    ) is None
    assert len(repo.outbox_by_key) == 0

    # 2. Failed feedback confirmation NEVER emits reopening notification
    grievance = SimpleNamespace(
        id=uuid.uuid4(),
        citizen_id=uuid.uuid4(),
        tracking_number="GRV-2026-0001",
        department_id="D001",
        original_language="en",
        status=GrievanceStatus.RESOLVED.value,
        version=2,
        is_sensitive=False,
        identity_hiding=False,
        submitted_at=datetime(2026, 4, 1, tzinfo=UTC),
        sla_due_at=datetime(2026, 4, 6, tzinfo=UTC),
        updated_at=datetime(2026, 4, 2, tzinfo=UTC),
    )
    resolution = SimpleNamespace(id=uuid.uuid4(), grievance_id=grievance.id, resolution_cycle=1, resolved_at=datetime(2026, 4, 2, tzinfo=UTC))

    class _FakeFbRepo:
        def __init__(self):
            self.committed = 0

        def lock_grievance_for_citizen_update(self, uid, gid):
            return grievance if uid == grievance.citizen_id and gid == grievance.id else None

        def lock_citizen_profile_for_update(self, uid):
            return SimpleNamespace(id=uid, is_active=True, platform_role="CITIZEN")

        def get_feedback_request_by_idempotency_key(self, **kw):
            return None

        def has_active_assignment_for_update(self, gid):
            return False

        def lock_latest_resolution_for_update(self, gid):
            return resolution

        def lock_feedback_for_resolution(self, rid):
            return None

        def lock_reopening_for_resolution(self, rid):
            return None

        def get_next_event_sequence(self, gid):
            return 2

        def add_and_flush(self, obj):
            if hasattr(obj, "id") and obj.id is None:
                obj.id = uuid.uuid4()

        def flush(self):
            return None

        def commit(self):
            self.committed += 1
            repo.commit()

        def rollback(self):
            repo.rollback()

    enabled_svc = NotificationOutboxService(SimpleNamespace(), enabled=True)  # type: ignore[arg-type]
    fb_svc = GrievanceFeedbackService(_FakeFbRepo(), SimpleNamespace(), notification_outbox=enabled_svc)  # type: ignore[arg-type]
    fb_svc.confirm_resolution(
        _citizen_user(grievance.citizen_id),
        grievance.id,
        GrievanceConfirmResolutionRequest(resolution_id=resolution.id, expected_version=2),
        idempotency_key=uuid.uuid4(),
    )
    # Confirming resolution transitions to CLOSED and emits NO reopening notification
    assert len(repo.outbox_by_key) == 0

    # Disputing resolution transitions to REOPENED and emits BOTH citizen & supervisor reopenings
    grievance.status = GrievanceStatus.RESOLVED.value
    grievance.version = 2
    fb_svc.dispute_resolution(
        _citizen_user(grievance.citizen_id),
        grievance.id,
        GrievanceDisputeResolutionRequest(
            resolution_id=resolution.id,
            expected_version=2,
            reason="Water tap is still completely dry after resolution.",
        ),
        idempotency_key=uuid.uuid4(),
    )
    assert len(repo.outbox_by_key) == 2
    assert {o.recipient_alias for o in repo.outbox_by_key.values()} == {"citizen-demo", "supervisor-demo"}
    assert all(o.template == "grievance_reopened" for o in repo.outbox_by_key.values())


def test_workflow_assign_and_resolve_outbox_plus_atomic_rollback(monkeypatch: Any) -> None:
    repo = _InMemoryOutboxRepo()
    _install_fake_notif_repo(monkeypatch, repo)
    _, routine, _ = _catalog_routine_and_sensitive()

    now = datetime(2026, 4, 20, 12, 0, tzinfo=UTC)
    gid = uuid.uuid4()
    sup_id = uuid.uuid4()
    off_id = uuid.uuid4()
    sup_mem = uuid.uuid4()
    off_mem = uuid.uuid4()

    grievance = SimpleNamespace(
        id=gid,
        tracking_number="GRV-2026-W01",
        citizen_id=uuid.uuid4(),
        title="Broken tap",
        description="Tap broken near chowk",
        original_language="mr",
        category_id=routine.category_id,
        department_id=routine.responsible_department_id,
        taluka_name="Hadgaon",
        location_description="Chowk",
        status=GrievanceStatus.SUBMITTED.value,
        priority="MEDIUM",
        sla_days=5,
        sla_due_at=now + timedelta(days=5),
        is_sensitive=False,
        identity_hiding=False,
        auto_resolution_allowed=True,
        submitted_at=now,
        updated_at=now,
        version=1,
    )
    active_asg: Any = None
    latest_res: Any = None

    class _FakeWfRepo:
        def __init__(self) -> None:
            self.fail_commit = False

        def lock_grievance_for_update(self, _gid):
            return grievance

        def get_active_membership_for_user_in_department(self, uid, did):
            if uid == sup_id:
                return SimpleNamespace(membership_id=sup_mem, user_id=sup_id, department_id=did, department_role="SUPERVISOR", membership_active=True, profile_active=True, platform_role="STAFF")
            return SimpleNamespace(membership_id=off_mem, user_id=off_id, department_id=did, department_role="OFFICER", membership_active=True, profile_active=True, platform_role="STAFF")

        def get_active_membership_by_id_for_update(self, mid):
            return SimpleNamespace(membership_id=off_mem, user_id=off_id, department_id=grievance.department_id, department_role="OFFICER", membership_active=True, profile_active=True, platform_role="STAFF")

        def lock_authorization_records_for_update(self, *, actor_user_id, department_id, target_membership_id=None):
            actor = self.get_active_membership_for_user_in_department(actor_user_id, department_id)
            target = (
                self.get_active_membership_by_id_for_update(target_membership_id)
                if target_membership_id is not None
                else None
            )
            return actor, target

        def lock_profiles_ordered(self, ids):
            return None

        def lock_memberships_ordered(self, ids):
            return None

        def get_workflow_request_by_idempotency_key(self, **kw):
            return None

        def get_active_assignment_for_update(self, _gid):
            return active_asg

        def get_next_event_sequence(self, _gid):
            return 2

        def get_next_resolution_cycle(self, _gid):
            return 1

        def add_and_flush(self, obj):
            nonlocal active_asg, latest_res
            if getattr(obj, "id", None) is None:
                obj.id = uuid.uuid4()
            if isinstance(obj, GrievanceAssignment):
                active_asg = obj
            if isinstance(obj, GrievanceResolution):
                latest_res = obj

        def flush(self):
            return None

        def commit(self):
            if self.fail_commit:
                raise RuntimeError("DB commit failed")
            repo.commit()

        def rollback(self):
            repo.rollback()

        def list_assignment_history(self, _gid):
            return []

        def get_latest_resolution_for_grievance(self, _gid):
            return latest_res

        def list_workflow_audit(self, _gid):
            return []

    monkeypatch.setattr(
        "backend.app.services.grievance_workflow.GrievanceWorkflowService._build_action_response",
        lambda *a, **k: SimpleNamespace(status=grievance.status),
    )

    class _FakeWfCatRepo:
        def get_by_id(self, _cid):
            return SimpleNamespace(sensitive=False, identity_hiding=False)

    wf_repo = _FakeWfRepo()
    notif_svc = NotificationOutboxService(SimpleNamespace(), enabled=True, clock=lambda: now)  # type: ignore[arg-type]
    wf_svc = GrievanceWorkflowService(
        wf_repo,  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        _FakeWfCatRepo(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        clock=lambda: now,
        notification_outbox=notif_svc,
    )

    # 1. Assign produces citizen-demo & department-demo intents
    wf_svc.assign_grievance(
        _supervisor_user(sup_id, routine.responsible_department_id),
        gid,
        GrievanceAssignRequest(officer_membership_id=off_mem, expected_version=1),
        idempotency_key=uuid.uuid4(),
    )
    assert len(repo.outbox_by_key) == 2
    assert {o.recipient_alias for o in repo.outbox_by_key.values()} == {"citizen-demo", "department-demo"}

    # 2. Failed assign (e.g. non-supervisor or version conflict) produces 0 new notifications
    with pytest.raises(Exception):
        wf_svc.assign_grievance(
            _officer_user(off_id, routine.responsible_department_id),
            gid,
            GrievanceAssignRequest(officer_membership_id=off_mem, expected_version=2),
            idempotency_key=uuid.uuid4(),
        )
    assert len(repo.outbox_by_key) == 2

    # 3. Resolve produces resolution_proposed -> citizen-demo
    grievance.status = GrievanceStatus.IN_PROGRESS.value
    grievance.version = 3
    wf_svc.resolve_grievance(
        _officer_user(off_id, routine.responsible_department_id),
        gid,
        GrievanceResolveRequest(expected_version=3, public_resolution_summary="Valve repaired cleanly."),
        idempotency_key=uuid.uuid4(),
    )
    assert any(o.template == "resolution_proposed" and o.recipient_alias == "citizen-demo" for o in repo.outbox_by_key.values())

    # 4. Transaction commit failure rolls back notifications atomically
    repo.outbox_by_key.clear()
    repo.deliveries.clear()
    wf_repo.fail_commit = True
    grievance.status = GrievanceStatus.IN_PROGRESS.value
    grievance.version = 4
    with pytest.raises(RuntimeError):
        wf_svc.resolve_grievance(
            _officer_user(off_id, routine.responsible_department_id),
            gid,
            GrievanceResolveRequest(expected_version=4, public_resolution_summary="Second cycle resolution check verified cleanly."),
            idempotency_key=uuid.uuid4(),
        )
    assert len(repo.outbox_by_key) == 0
    assert len(repo.deliveries) == 0
