"""Extension 05 offline regression tests — Silent Citizens and Poor Connectivity."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql

from backend.app.api.auth_dependencies import require_active_user
from backend.app.api.v1.followups import (
    get_followup_read_service,
    get_followup_write_service,
)
from backend.app.automation.events import DeliveryEvent, render_message
from backend.app.automation.recipients import Channel
from backend.app.main import app
from backend.app.policies.live.contracts import GrievancePolicyChangedEvent
from backend.app.repositories.citizen_followup import CitizenFollowupRepository
from backend.app.schemas.auth import (
    AuthenticatedUserContext,
    DepartmentMembershipSummary,
)
from backend.app.schemas.citizen_followup import (
    CitizenFollowupListResponse,
    StaffFollowupListResponse,
    StaffFollowupSummaryResponse,
)
from backend.app.schemas.identity import (
    DepartmentRole,
    PlatformRole,
    PreferredLanguage,
)
from backend.app.services.citizen_followup import (
    CompositePolicyReconciliationHook,
    E05FollowupReconciliationHook,
)
from backend.app.services.followup_policy import (
    ReminderScheduleConfig,
    classify_followup_urgency,
    compute_human_review_threshold_at,
    compute_next_reminder_at,
    render_localized_followup_message,
    resolve_citizen_action_code,
)
from backend.app.services.policy_reconciliation import (
    RAJ_E05_E07_CONSUMER,
    PolicyReconciliationRegistry,
)


def _citizen(uid: UUID | None = None) -> AuthenticatedUserContext:
    return AuthenticatedUserContext(
        user_id=uid or uuid4(),
        platform_role=PlatformRole.CITIZEN,
        preferred_language=PreferredLanguage.MARATHI,
        is_active=True,
        department_memberships=(),
    )


def _staff(
    *,
    departments: tuple[str, ...] = ("D002",),
    role: DepartmentRole = DepartmentRole.OFFICER,
) -> AuthenticatedUserContext:
    return AuthenticatedUserContext(
        user_id=uuid4(),
        platform_role=PlatformRole.STAFF,
        preferred_language=PreferredLanguage.ENGLISH,
        is_active=True,
        department_memberships=tuple(
            DepartmentMembershipSummary(department_id=d, department_role=role)
            for d in departments
        ),
    )


def test_e05_reminder_schedule_cadence_and_max_limit():
    origin = datetime(2026, 12, 30, 8, 0, tzinfo=timezone.utc)
    cfg = ReminderScheduleConfig(
        first_reminder_hours=24,
        second_reminder_hours=48,
        final_reminder_hours=72,
        human_review_after_hours=96,
        max_reminders=3,
    )
    assert compute_next_reminder_at(
        original_requested_at=origin, reminder_count=0, maximum_reminders=3, schedule=cfg
    ) == origin + timedelta(hours=24)
    assert compute_next_reminder_at(
        original_requested_at=origin, reminder_count=1, maximum_reminders=3, schedule=cfg
    ) == origin + timedelta(hours=48)
    assert compute_next_reminder_at(
        original_requested_at=origin, reminder_count=2, maximum_reminders=3, schedule=cfg
    ) == origin + timedelta(hours=72)
    # Exhausted max reminders -> None
    assert (
        compute_next_reminder_at(
            original_requested_at=origin, reminder_count=3, maximum_reminders=3, schedule=cfg
        )
        is None
    )
    assert compute_human_review_threshold_at(
        original_requested_at=origin, schedule=cfg
    ) == origin + timedelta(hours=96)


def test_e05_urgency_preserves_distinction_between_critical_and_protected():
    # Critical priority -> immediate human intervention
    urg, imm, reason = classify_followup_urgency(grievance_priority="CRITICAL")
    assert urg == "CRITICAL" and imm is True and reason == "CRITICAL_PRIORITY_UNANSWERED"

    # Survival risk -> immediate human intervention even on MEDIUM priority
    urg2, imm2, reason2 = classify_followup_urgency(
        grievance_priority="MEDIUM", survival_risk=True
    )
    assert urg2 == "CRITICAL" and imm2 is True and reason2 == "SURVIVAL_RISK_UNANSWERED"

    # Sensitive/protected non-critical -> ELEVATED (protected, not auto-critical emergency)
    urg3, imm3, reason3 = classify_followup_urgency(
        grievance_priority="MEDIUM", is_sensitive_or_protected=True
    )
    assert urg3 == "ELEVATED" and imm3 is False and reason3 is None

    # Ordinary case -> ORDINARY
    urg4, imm4, reason4 = classify_followup_urgency(grievance_priority="LOW")
    assert urg4 == "ORDINARY" and imm4 is False and reason4 is None


def test_e05_multilingual_messages_action_codes_and_n8n_templates():
    for lang in (PreferredLanguage.ENGLISH, PreferredLanguage.MARATHI, PreferredLanguage.HINDI):
        msg = render_localized_followup_message(
            followup_type="MISSING_INFORMATION",
            status="AWAITING_RESPONSE",
            requested_fields=("landmark",),
            language=lang,
        )
        assert len(msg) > 10
        res_msg = render_localized_followup_message(
            followup_type="RESOLUTION_CONFIRMATION",
            status="AWAITING_RESPONSE",
            requested_fields=(),
            language=lang,
        )
        assert len(res_msg) > 10

    assert resolve_citizen_action_code("MISSING_INFORMATION", "AWAITING_RESPONSE") == "PROVIDE_INFORMATION"
    assert resolve_citizen_action_code("ADDITIONAL_EVIDENCE", "REMINDER_SENT") == "UPLOAD_EVIDENCE"
    assert resolve_citizen_action_code("RESOLUTION_CONFIRMATION", "AWAITING_RESPONSE") == "CONFIRM_RESOLUTION"
    assert resolve_citizen_action_code("MISSING_INFORMATION", "COMPLETED") == "VIEW_STATUS"

    # All 5 new E05 templates render cleanly in en/hi/mr via existing DeliveryEvent simulator
    for tmpl in (
        "citizen_information_requested",
        "citizen_reminder",
        "resolution_confirmation_reminder",
        "citizen_response_received",
        "human_intervention_required",
    ):
        for loc in ("en", "hi", "mr"):
            ev = DeliveryEvent(
                event_id="ev-e05-1",
                action_key="ak-e05-1",
                delivery_id="del-e05-1",
                trace_id="trc-e05-1",
                alias="citizen-demo",
                locale=loc,  # type: ignore[arg-type]
                template=tmpl,  # type: ignore[arg-type]
                channel=Channel.EMAIL,
            )
            rendered = render_message(ev)
            assert isinstance(rendered, str) and len(rendered) > 5


def test_e05_composite_reconciliation_hook_preserves_raj_e05_e07_consumer_compatibility():
    seen: list[str] = []

    class _StubE05Service:
        def handle_policy_changed_event(self, event: GrievancePolicyChangedEvent) -> None:
            seen.append(f"e05:{event.event_id}")

    class _StubE07Hook:
        def on_grievance_policy_changed(self, event: GrievancePolicyChangedEvent) -> None:
            seen.append(f"e07:{event.event_id}")

    composite = CompositePolicyReconciliationHook(
        [E05FollowupReconciliationHook(lambda: _StubE05Service())]  # type: ignore[arg-type]
    )
    composite.add_hook(_StubE07Hook())

    registry = PolicyReconciliationRegistry()
    registry.register(RAJ_E05_E07_CONSUMER, composite)
    assert registry.get(RAJ_E05_E07_CONSUMER) is composite

    ev_id = uuid4()
    event = GrievancePolicyChangedEvent(
        event_id=ev_id,
        grievance_id=uuid4(),
        previous_policy_version="V1",
        policy_version="V2",
        previous_policy_revision="rev-v1",
        policy_revision="rev-v2",
        previous_department_id="D001",
        effective_department_id="D021",
        effective_deadline=datetime.now(timezone.utc) + timedelta(days=3),
        routing_changed=True,
        deadline_changed=True,
        review_changed=False,
        follow_up_required=True,
        occurred_at=datetime.now(timezone.utc),
    )
    composite.on_grievance_policy_changed(event)
    assert seen == [f"e05:{ev_id}", f"e07:{ev_id}"]


def test_e05_api_auth_and_role_guards():
    client = TestClient(app)
    gid = uuid4()
    fid = uuid4()

    # 401 when unauthenticated
    assert client.get("/api/v1/followups/me").status_code == 401
    assert client.get(f"/api/v1/grievances/{gid}/followups").status_code == 401
    assert client.get("/api/v1/staff/followups").status_code == 401
    assert client.get("/api/v1/staff/followups/summary").status_code == 401
    assert client.get(f"/api/v1/staff/followups/{fid}").status_code == 401
    assert client.post(f"/api/v1/staff/grievances/{gid}/followups", json={"followup_type": "MISSING_INFORMATION"}).status_code == 401
    assert client.post(f"/api/v1/staff/followups/{fid}/acknowledge").status_code == 401

    stub_svc = SimpleNamespace(
        list_citizen_followups=lambda *a, **kw: CitizenFollowupListResponse(
            items=(), page=1, page_size=20, total_items=0, total_pages=0, has_next=False, has_previous=False, action_required_count=0
        ),
        list_staff_followups=lambda *a, **kw: StaffFollowupListResponse(
            items=(), page=1, page_size=20, total_items=0, total_pages=0, has_next=False, has_previous=False
        ),
        get_staff_followup_summary=lambda *a, **kw: StaffFollowupSummaryResponse(
            awaiting_response_count=0, reminder_overdue_count=0, human_review_required_count=0, critical_active_count=0, unacknowledged_intervention_count=0
        ),
    )

    try:
        app.dependency_overrides[get_followup_read_service] = lambda: stub_svc
        app.dependency_overrides[get_followup_write_service] = lambda: stub_svc

        # Citizen allowed on /followups/me, denied on /staff/followups*
        app.dependency_overrides[require_active_user] = _citizen
        assert client.get("/api/v1/followups/me").status_code == 200
        assert client.get("/api/v1/staff/followups").status_code == 403
        assert client.get("/api/v1/staff/followups/summary").status_code == 403

        # Staff allowed on /staff/followups*, denied on /followups/me
        app.dependency_overrides[require_active_user] = lambda: _staff(departments=("D002",))
        assert client.get("/api/v1/staff/followups").status_code == 200
        assert client.get("/api/v1/staff/followups/summary").status_code == 200
        assert client.get("/api/v1/followups/me").status_code == 403
    finally:
        app.dependency_overrides.clear()


def test_e05_repository_postgresql_sql_compilation_and_migration_016_invariants():
    class _RecordingSession:
        def __init__(self) -> None:
            self.sqls: list[str] = []

        def execute(self, stmt):
            self.sqls.append(str(stmt.compile(dialect=postgresql.dialect())))

            class _R:
                def scalar_one(self):
                    return 0

                def scalar_one_or_none(self):
                    return uuid4()

                def all(self):
                    return []

                def scalars(self):
                    class _S:
                        def all(self):
                            return []

                    return _S()

            return _R()

    sess = _RecordingSession()
    repo = CitizenFollowupRepository(sess)  # type: ignore[arg-type]
    now = datetime.now(timezone.utc)
    repo.claim_reminder_idempotent(
        idempotency_key="e05:rem:test:1",
        followup_id=uuid4(),
        grievance_id=uuid4(),
        request_generation=1,
        reminder_sequence=1,
        claim_kind="REMINDER",
    )
    repo.lock_due_followups_batch(
        now=now, human_review_cutoff=now - timedelta(hours=96), limit=20
    )
    assert any("ON CONFLICT DO NOTHING RETURNING" in q for q in sess.sqls)
    assert any("FOR UPDATE SKIP LOCKED" in q for q in sess.sqls)

    # Migration 016, rollback, and verification SQL static safety checks
    mig = Path("scripts/sql/migrations/016_citizen_followups.sql").read_text(encoding="utf-8")
    rb = Path("scripts/sql/rollback/016_citizen_followups.sql").read_text(encoding="utf-8")
    ver = Path("scripts/sql/verification/extension_05_followups.sql").read_text(encoding="utf-8")
    for text_val in (mig, rb, ver):
        low = text_val.casefold()
        assert "pg_catalog.coalesce" not in low
        assert "pg_catalog.current_user" not in low
        assert "auth.uid()" not in low

    assert "CREATE TABLE IF NOT EXISTS app.citizen_followups" in mig
    assert "CREATE TABLE IF NOT EXISTS app.citizen_followup_events" in mig
    assert "CREATE TABLE IF NOT EXISTS app.citizen_reminder_claims" in mig
    assert "ENABLE ROW LEVEL SECURITY" in mig
    assert "SECURITY INVOKER" in mig
    assert "YES_DROP_E05_FOLLOWUPS" in rb


def test_e05_openapi_artifact_includes_all_followup_routes():
    artifact = json.loads(Path("artifacts/openapi.json").read_text(encoding="utf-8"))
    live = app.openapi()
    expected = {
        "/api/v1/followups/me",
        "/api/v1/grievances/{grievance_id}/followups",
        "/api/v1/staff/followups",
        "/api/v1/staff/followups/summary",
        "/api/v1/staff/followups/{followup_id}",
        "/api/v1/staff/grievances/{grievance_id}/followups",
        "/api/v1/staff/followups/{followup_id}/acknowledge",
    }
    assert expected.issubset(set(live["paths"].keys()))
    assert expected.issubset(set(artifact["paths"].keys()))
