"""Disposable PostgreSQL 17 integration tests for Extension 05 — Silent Citizens & Poor Connectivity.

Run in GitHub Actions (.github/workflows/extension-05-followups-postgres.yml) or against an
isolated disposable PostgreSQL 17 database with RUN_DB_INTEGRATION_TESTS=true and
TEST_DISPOSABLE_MUTATION=true. Never runs against hosted Supabase.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import DBAPIError, ProgrammingError
from sqlalchemy.orm import sessionmaker

from backend.app.automation.followup_monitor import FollowupMonitor
from backend.app.core.config import get_settings
from backend.app.models.citizen_followup import (
    CitizenFollowup,
    CitizenFollowupEvent,
    CitizenReminderClaim,
)
from backend.app.models.grievance import Grievance
from backend.app.models.notification import NotificationOutbox
from backend.app.policies.live.contracts import GrievancePolicyChangedEvent
from backend.app.repositories.citizen_followup import CitizenFollowupRepository
from backend.app.repositories.staff_notification import StaffNotificationRepository
from backend.app.schemas.auth import (
    AuthenticatedUserContext,
    DepartmentMembershipSummary,
)
from backend.app.schemas.citizen_followup import (
    StaffFollowupAcknowledgeRequest,
    StaffFollowupCreateRequest,
)
from backend.app.schemas.common import PaginationParams
from backend.app.schemas.identity import (
    DepartmentRole,
    PlatformRole,
    PreferredLanguage,
)
from backend.app.services.citizen_followup import CitizenFollowupService
from backend.app.services.exceptions import InvalidStatusTransitionError, ResourceNotFoundError
from backend.tests.grievance_db_support import validate_disposable_grievance_bootstrap

pytestmark = pytest.mark.integration

_RUN_INTEGRATION = os.getenv("RUN_DB_INTEGRATION_TESTS", "").strip().lower() == "true"


@pytest.fixture(scope="module")
def pg_session_factory():
    if not _RUN_INTEGRATION:
        pytest.skip("RUN_DB_INTEGRATION_TESTS is not enabled.")
    url = os.getenv("TEST_DATABASE_URL", "").strip()
    if not url:
        pytest.skip("TEST_DATABASE_URL is not set.")
    boot = validate_disposable_grievance_bootstrap()
    engine = create_engine(boot.url, future=True)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
    try:
        yield factory
    finally:
        engine.dispose()


def _seed_citizen_and_grievance(
    session,
    *,
    department_id: str = "D001",
    category_id: str = "C001",
    priority: str = "MEDIUM",
    status: str = "IN_PROGRESS",
    is_sensitive: bool = False,
    identity_hiding: bool = False,
    submitted_at: datetime | None = None,
) -> tuple[UUID, Grievance]:
    uid = uuid4()
    now = submitted_at or datetime(2026, 12, 30, 8, 0, tzinfo=timezone.utc)
    # Seed auth.users (Migration 004 trigger auto-provisions app.profiles as CITIZEN)
    session.execute(
        text("INSERT INTO auth.users (id, email) VALUES (:uid, :email) ON CONFLICT (id) DO NOTHING"),
        {"uid": uid, "email": f"e05-{uid.hex[:10]}@example.test"},
    )
    res = session.execute(
        text(
            "UPDATE app.profiles "
            "SET display_name = :name, preferred_language = 'mr', taluka_name = 'Nanded', "
            "platform_role = 'CITIZEN', is_active = TRUE "
            "WHERE id = :uid"
        ),
        {"uid": uid, "name": f"Citizen {uid.hex[:6]}"},
    )
    assert res.rowcount == 1
    gid = uuid4()
    tracking = f"NYAY-2026-{gid.hex[:12].upper()}"
    g = Grievance(
        id=gid,
        tracking_number=tracking,
        citizen_id=uid,
        category_id=category_id,
        department_id=department_id,
        taluka_name="Nanded",
        title="Road pothole near bus stand",
        description="Large pothole causing waterlogging near bus stand in Nanded.",
        original_language="mr",
        status=status,
        priority=priority,
        sla_days=5,
        submitted_at=now,
        sla_due_at=now + timedelta(days=5),
        is_sensitive=is_sensitive,
        identity_hiding=identity_hiding,
        auto_resolution_allowed=not (is_sensitive or identity_hiding),
        submission_channel="WEB",
        idempotency_key=uuid4(),
        request_fingerprint=f"{gid.hex}{uid.hex}",
        version=1,
    )
    session.add(g)
    session.commit()
    return uid, g


def test_pg_e05_01_migration_016_immutability_trigger_rls_and_rollback_guard(pg_session_factory):
    """Verify append-only trigger on app.citizen_followup_events and unauthorized rollback refusal."""
    t_isolated = datetime(2030, 1, 1, 0, 0, tzinfo=timezone.utc)
    with pg_session_factory() as s:
        _, g = _seed_citizen_and_grievance(s, submitted_at=t_isolated)
        svc = CitizenFollowupService(s, clock=lambda: t_isolated)
        fu = svc.ensure_followup(
            grievance=g,
            followup_type="MISSING_INFORMATION",
            requested_fields=("landmark",),
            actor_role="SYSTEM",
            reason_code="PG_TEST_TRIGGER",
        )
        s.commit()

        evt = s.execute(
            select(CitizenFollowupEvent).where(CitizenFollowupEvent.followup_id == fu.id).limit(1)
        ).scalar_one()

        # UPDATE blocked with SQLSTATE P0001
        with pytest.raises(DBAPIError) as upd_exc:
            s.execute(
                text("UPDATE app.citizen_followup_events SET summary_redacted = 'tampered' WHERE id = :id"),
                {"id": evt.id},
            )
        assert getattr(upd_exc.value.orig, "sqlstate", None) == "P0001"
        s.rollback()

        # DELETE blocked with SQLSTATE P0001
        with pytest.raises(DBAPIError) as del_exc:
            s.execute(
                text("DELETE FROM app.citizen_followup_events WHERE id = :id"),
                {"id": evt.id},
            )
        assert getattr(del_exc.value.orig, "sqlstate", None) == "P0001"
        s.rollback()

        # Unauthorized rollback refused
        rb_sql = Path("scripts/sql/rollback/016_citizen_followups.sql").read_text(encoding="utf-8")
        with pytest.raises(DBAPIError) as rb_exc:
            s.execute(text(rb_sql))
        assert getattr(rb_exc.value.orig, "sqlstate", None) == "P0001"
        s.rollback()


def test_pg_e05_02_reminder_cadence_24_48_72_96_concurrency_and_no_auto_close(pg_session_factory):
    """Verify 24h/48h/72h reminders, 96h human review, concurrent worker safety, and SLA preservation."""
    t0 = datetime(2026, 12, 30, 8, 0, tzinfo=timezone.utc)
    with pg_session_factory() as s:
        _, g = _seed_citizen_and_grievance(s, submitted_at=t0)
        orig_sla = g.sla_due_at
        svc = CitizenFollowupService(s, clock=lambda: t0)
        fu = svc.ensure_followup(
            grievance=g,
            followup_type="MISSING_INFORMATION",
            requested_fields=("landmark",),
        )
        s.commit()
        fu_id = fu.id
        gid = g.id

    # Before 24h (+12h): 0 reminders
    m12 = FollowupMonitor(pg_session_factory, clock=lambda: t0 + timedelta(hours=12), enabled=True)
    res12 = m12.run_once()
    assert res12.reminders_sent == 0

    # At +24h: run 2 concurrent workers -> exactly 1 reminder emitted!
    def _run_at(hours: int):
        mon = FollowupMonitor(
            pg_session_factory, clock=lambda: t0 + timedelta(hours=hours), enabled=True
        )
        return mon.run_once()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futs = [pool.submit(_run_at, 24) for _ in range(2)]
        summaries = [f.result() for f in futs]
    assert sum(r.reminders_sent for r in summaries) == 1

    # At +48h and +72h -> 2nd and 3rd reminders; repeat at +73h -> 0
    assert _run_at(48).reminders_sent == 1
    assert _run_at(72).reminders_sent == 1
    assert _run_at(73).reminders_sent == 0

    # At +96h -> flagged for human review, NEVER auto-closed, SLA unchanged!
    res96 = _run_at(96)
    assert res96.interventions_flagged == 1
    assert _run_at(97).interventions_flagged == 0

    with pg_session_factory() as s:
        fu_db = s.get(CitizenFollowup, fu_id)
        g_db = s.get(Grievance, gid)
        assert fu_db is not None and g_db is not None
        assert fu_db.reminder_count == 3
        assert fu_db.human_review_required is True
        assert fu_db.status == "HUMAN_REVIEW_REQUIRED"
        assert g_db.status == "IN_PROGRESS"  # Silence NEVER closes a grievance!
        assert g_db.sla_due_at == orig_sla   # SLA NEVER extended or reset!
        claims = s.execute(
            select(CitizenReminderClaim).where(CitizenReminderClaim.followup_id == fu_id)
        ).scalars().all()
        rem_claims = [c for c in claims if c.claim_kind == "REMINDER"]
        human_claims = [c for c in claims if c.claim_kind == "HUMAN_INTERVENTION"]
        assert len(rem_claims) == 3
        assert len(human_claims) == 1


def test_pg_e05_03_critical_urgent_intervention_staff_inbox_ack_and_isolation(pg_session_factory):
    """Verify CRITICAL grievance gets immediate intervention, appears in staff inbox, and isolates citizens/depts."""
    t0 = datetime(2026, 12, 30, 9, 0, tzinfo=timezone.utc)
    with pg_session_factory() as s:
        cit_a_id, g_crit = _seed_citizen_and_grievance(
            s,
            department_id="D002",
            category_id="C003",
            priority="CRITICAL",
            is_sensitive=True,
            submitted_at=t0,
        )
        cit_b_id, g_closed = _seed_citizen_and_grievance(
            s,
            department_id="D001",
            category_id="C001",
            priority="LOW",
            status="CLOSED",
            submitted_at=t0,
        )
        svc = CitizenFollowupService(s, clock=lambda: t0)

        # Closed grievance cannot receive new follow-up
        with pytest.raises(InvalidStatusTransitionError):
            svc.ensure_followup(grievance=g_closed, followup_type="MISSING_INFORMATION")

        # Critical grievance gets IMMEDIATE human intervention without waiting 24h/96h
        fu = svc.ensure_followup(
            grievance=g_crit,
            followup_type="MISSING_INFORMATION",
            requested_fields=("landmark",),
        )
        s.commit()

        assert fu.urgency_level == "CRITICAL"
        assert fu.human_review_required is True
        assert fu.status == "HUMAN_REVIEW_REQUIRED"
        assert fu.is_sensitive_masked is True

        # Visible in Officer Notification Inbox (Migration 018 integration)
        inbox_rows, _, _ = StaffNotificationRepository(s).list_notifications(
            user_id=uuid4(), department_ids=("D002",), page=1, page_size=20
        )
        assert any(
            r.grievance_id == g_crit.id and r.event_type == "HUMAN_INTERVENTION_REQUIRED"
            for r in inbox_rows
        )

        # Citizen A sees own follow-up; Citizen B gets 404
        cit_a = AuthenticatedUserContext(
            user_id=cit_a_id, platform_role=PlatformRole.CITIZEN, preferred_language=PreferredLanguage.MARATHI,
            is_active=True, department_memberships=(),
        )
        cit_b = AuthenticatedUserContext(
            user_id=cit_b_id, platform_role=PlatformRole.CITIZEN, preferred_language=PreferredLanguage.ENGLISH,
            is_active=True, department_memberships=(),
        )
        assert svc.list_citizen_followups(cit_a, pagination=PaginationParams(page=1, page_size=10)).total_items == 1
        assert svc.list_citizen_followups(cit_b, pagination=PaginationParams(page=1, page_size=10)).total_items == 0

        # D001 officer cannot view D002 follow-up (404)
        staff_d001 = AuthenticatedUserContext(
            user_id=uuid4(), platform_role=PlatformRole.STAFF, preferred_language=PreferredLanguage.ENGLISH,
            is_active=True, department_memberships=(DepartmentMembershipSummary(department_id="D001", department_role=DepartmentRole.OFFICER),),
        )
        with pytest.raises(ResourceNotFoundError):
            svc.get_staff_followup_detail(staff_d001, followup_id=fu.id)

        # D002 supervisor acknowledges -> records HUMAN_ACKNOWLEDGED, grievance NOT auto-closed
        sup_id = uuid4()
        s.execute(
            text("INSERT INTO auth.users (id, email) VALUES (:uid, :email) ON CONFLICT (id) DO NOTHING"),
            {"uid": sup_id, "email": f"sup-{sup_id.hex[:8]}@example.test"},
        )
        upd_sup = s.execute(
            text(
                "UPDATE app.profiles "
                "SET display_name = 'Supervisor D002', preferred_language = 'en', taluka_name = 'Nanded', "
                "platform_role = 'STAFF', is_active = TRUE "
                "WHERE id = :uid"
            ),
            {"uid": sup_id},
        )
        assert upd_sup.rowcount == 1
        s.execute(
            text(
                "INSERT INTO app.department_memberships (user_id, department_id, department_role, is_active) "
                "VALUES (:uid, 'D002', 'SUPERVISOR', TRUE)"
            ),
            {"uid": sup_id},
        )
        s.commit()

        staff_d002 = AuthenticatedUserContext(
            user_id=sup_id, platform_role=PlatformRole.STAFF, preferred_language=PreferredLanguage.ENGLISH,
            is_active=True, department_memberships=(DepartmentMembershipSummary(department_id="D002", department_role=DepartmentRole.SUPERVISOR),),
        )
        ack = svc.acknowledge_followup_for_staff(
            staff_d002,
            followup_id=fu.id,
            payload=StaffFollowupAcknowledgeRequest(note="Calling citizen 9876543210 for urgent dispatch"),
        )
        assert ack.grievance_auto_closed is False
        assert ack.human_acknowledged_at is not None
        detail = svc.get_staff_followup_detail(staff_d002, followup_id=fu.id)
        ack_ev = next(e for e in detail.events if e.event_type == "HUMAN_ACKNOWLEDGED")
        assert "9876543210" not in ack_ev.summary_redacted
