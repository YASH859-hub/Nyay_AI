"""Offline regression tests for the authenticated Officer / Staff Notification Inbox API."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from backend.app.api.auth_dependencies import require_active_user
from backend.app.api.v1.staff_notifications import (
    get_staff_notification_read_service,
    get_staff_notification_write_service,
)
from backend.app.main import app
from backend.app.repositories.staff_notification import StaffNotificationRow
from backend.app.schemas.auth import (
    AuthenticatedUserContext,
    DepartmentMembershipSummary,
)
from backend.app.schemas.common import PaginationParams
from backend.app.schemas.identity import (
    DepartmentRole,
    PlatformRole,
    PreferredLanguage,
)
from backend.app.services.staff_notification import StaffNotificationService


class _InMemoryStaffNotificationRepo:
    """Deterministic in-memory repository implementing StaffNotificationRepositoryProtocol."""

    def __init__(self, rows: list[StaffNotificationRow]) -> None:
        self._rows = list(rows)
        self._reads: dict[tuple[UUID, UUID], datetime] = {}

    def _visible(self, department_ids: Sequence[str]) -> list[StaffNotificationRow]:
        allowed = set(department_ids)
        return sorted(
            [r for r in self._rows if r.department_id in allowed],
            key=lambda r: (r.created_at, r.id),
            reverse=True,
        )

    def list_notifications(
        self,
        *,
        user_id: UUID,
        department_ids: Sequence[str],
        page: int,
        page_size: int,
        unread_only: bool = False,
    ) -> tuple[list[StaffNotificationRow], int, int]:
        vis = self._visible(department_ids)
        enriched = [
            StaffNotificationRow(
                id=r.id,
                event_type=r.event_type,
                grievance_id=r.grievance_id,
                grievance_reference=r.grievance_reference,
                department_id=r.department_id,
                taluka_name=r.taluka_name,
                priority=r.priority,
                is_sensitive_masked=r.is_sensitive_masked,
                created_at=r.created_at,
                read_at=self._reads.get((r.id, user_id)),
                manual_assignment_required=r.manual_assignment_required,
            )
            for r in vis
        ]
        unread_count = sum(1 for r in enriched if r.read_at is None)
        filtered = [r for r in enriched if (not unread_only or r.read_at is None)]
        offset = (page - 1) * page_size
        return filtered[offset : offset + page_size], len(filtered), unread_count

    def count_unread(
        self,
        *,
        user_id: UUID,
        department_ids: Sequence[str],
    ) -> int:
        vis = self._visible(department_ids)
        return sum(1 for r in vis if (r.id, user_id) not in self._reads)

    def mark_read(
        self,
        *,
        notification_id: UUID,
        user_id: UUID,
        department_ids: Sequence[str],
    ) -> datetime | None:
        vis_ids = {r.id for r in self._visible(department_ids)}
        if notification_id not in vis_ids:
            return None
        key = (notification_id, user_id)
        if key not in self._reads:
            self._reads[key] = datetime.now(timezone.utc)
        return self._reads[key]

    def mark_all_read(
        self,
        *,
        user_id: UUID,
        department_ids: Sequence[str],
    ) -> int:
        now = datetime.now(timezone.utc)
        marked = 0
        for r in self._visible(department_ids):
            key = (r.id, user_id)
            if key not in self._reads:
                self._reads[key] = now
                marked += 1
        return marked


def _officer_ctx(
    user_id: UUID | None = None,
    *,
    departments: tuple[str, ...] = ("D002",),
    role: DepartmentRole = DepartmentRole.OFFICER,
) -> AuthenticatedUserContext:
    return AuthenticatedUserContext(
        user_id=user_id or uuid4(),
        platform_role=PlatformRole.STAFF,
        preferred_language=PreferredLanguage.ENGLISH,
        is_active=True,
        department_memberships=tuple(
            DepartmentMembershipSummary(department_id=d, department_role=role)
            for d in departments
        ),
    )


def _citizen_ctx() -> AuthenticatedUserContext:
    return AuthenticatedUserContext(
        user_id=uuid4(),
        platform_role=PlatformRole.CITIZEN,
        preferred_language=PreferredLanguage.ENGLISH,
        is_active=True,
        department_memberships=(),
    )


def _sample_rows() -> tuple[StaffNotificationRow, StaffNotificationRow, StaffNotificationRow, StaffNotificationRow]:
    base = datetime(2026, 12, 30, 3, 0, tzinfo=timezone.utc)
    r1 = StaffNotificationRow(
        id=uuid4(),
        event_type="GRIEVANCE_ASSIGNED",
        grievance_id=uuid4(),
        grievance_reference="NS-2026-000101",
        department_id="D002",
        taluka_name="Nanded",
        priority="HIGH",
        is_sensitive_masked=False,
        created_at=base + timedelta(minutes=3),
        read_at=None,
    )
    r2 = StaffNotificationRow(
        id=uuid4(),
        event_type="SLA_WARNING",
        grievance_id=uuid4(),
        grievance_reference="NS-2026-000102",
        department_id="D002",
        taluka_name="Kinwat",
        priority="CRITICAL",
        is_sensitive_masked=True,
        created_at=base + timedelta(minutes=2),
        read_at=None,
    )
    r3 = StaffNotificationRow(
        id=uuid4(),
        event_type="GRIEVANCE_REOPENED",
        grievance_id=uuid4(),
        grievance_reference="NS-2026-000103",
        department_id="D002",
        taluka_name="Loha",
        priority="MEDIUM",
        is_sensitive_masked=False,
        created_at=base + timedelta(minutes=1),
        read_at=None,
    )
    other_dept = StaffNotificationRow(
        id=uuid4(),
        event_type="GRIEVANCE_ASSIGNED",
        grievance_id=uuid4(),
        grievance_reference="NS-2026-000999",
        department_id="D001",
        taluka_name="Hadgaon",
        priority="MEDIUM",
        is_sensitive_masked=False,
        created_at=base + timedelta(minutes=4),
        read_at=None,
    )
    return r1, r2, r3, other_dept


def test_staff_notifications_require_authentication():
    client = TestClient(app)
    assert client.get("/api/v1/staff/notifications").status_code == 401
    assert client.get("/api/v1/staff/notifications/unread-count").status_code == 401
    assert client.patch(f"/api/v1/staff/notifications/{uuid4()}/read").status_code == 401
    assert client.post("/api/v1/staff/notifications/read-all").status_code == 401


def test_manual_escalation_copy_requests_assignment_without_case_details():
    row = StaffNotificationRow(
        id=uuid4(),
        event_type="ESCALATION",
        grievance_id=uuid4(),
        grievance_reference="NS-2026-000104",
        department_id="D002",
        taluka_name=None,
        priority="HIGH",
        is_sensitive_masked=True,
        created_at=datetime.now(timezone.utc),
        read_at=None,
        manual_assignment_required=True,
    )
    response = StaffNotificationService(
        _InMemoryStaffNotificationRepo([row])
    ).list_notifications(
        _officer_ctx(),
        pagination=PaginationParams(page=1, page_size=10),
    )

    assert response.items[0].event_type == "ESCALATION"
    assert "manual assignment" in response.items[0].message
    assert "human review" in response.items[0].message
    assert "citizen" not in response.items[0].message.casefold()


def test_staff_notifications_reject_citizens_and_unassigned_staff():
    repo = _InMemoryStaffNotificationRepo(list(_sample_rows()))
    svc = StaffNotificationService(repo)
    client = TestClient(app)

    try:
        app.dependency_overrides[get_staff_notification_read_service] = lambda: svc
        app.dependency_overrides[get_staff_notification_write_service] = lambda: svc
        app.dependency_overrides[require_active_user] = _citizen_ctx

        assert client.get("/api/v1/staff/notifications").status_code == 403
        assert client.get("/api/v1/staff/notifications/unread-count").status_code == 403
        assert client.patch(f"/api/v1/staff/notifications/{uuid4()}/read").status_code == 403
        assert client.post("/api/v1/staff/notifications/read-all").status_code == 403

        # Staff without any department membership must also be rejected
        app.dependency_overrides[require_active_user] = lambda: _officer_ctx(departments=())
        assert client.get("/api/v1/staff/notifications").status_code == 403
    finally:
        app.dependency_overrides.clear()


def test_staff_notifications_pagination_scoping_masking_and_read_lifecycle():
    r1, r2, r3, other_dept = _sample_rows()
    repo = _InMemoryStaffNotificationRepo([r1, r2, r3, other_dept])
    svc = StaffNotificationService(repo)
    officer_a = _officer_ctx(departments=("D002",))
    officer_b = _officer_ctx(departments=("D002",))
    client = TestClient(app)

    try:
        app.dependency_overrides[get_staff_notification_read_service] = lambda: svc
        app.dependency_overrides[get_staff_notification_write_service] = lambda: svc
        app.dependency_overrides[require_active_user] = lambda: officer_a

        # 1. Paginated list (page 1, page_size 2) excludes other department (D001)
        resp_p1 = client.get("/api/v1/staff/notifications?page=1&page_size=2")
        assert resp_p1.status_code == 200
        body_p1 = resp_p1.json()
        assert body_p1["total_items"] == 3
        assert body_p1["total_pages"] == 2
        assert body_p1["has_next"] is True
        assert body_p1["has_previous"] is False
        assert body_p1["unread_count"] == 3
        assert len(body_p1["items"]) == 2
        assert body_p1["items"][0]["grievance_reference"] == "NS-2026-000101"
        assert body_p1["items"][0]["event_type"] == "GRIEVANCE_ASSIGNED"
        assert body_p1["items"][0]["is_read"] is False
        # Sensitive notification (r2) must NOT leak taluka ("Kinwat") in message
        assert body_p1["items"][1]["grievance_reference"] == "NS-2026-000102"
        assert "Kinwat" not in body_p1["items"][1]["message"]
        assert "Protected grievance" in body_p1["items"][1]["message"]

        # Cross-department query filter rejected with 403
        assert client.get("/api/v1/staff/notifications?department_id=D001").status_code == 403

        # 2. Unread count endpoint
        resp_cnt = client.get("/api/v1/staff/notifications/unread-count")
        assert resp_cnt.status_code == 200
        assert resp_cnt.json() == {"unread_count": 3}

        # 3. Mark single notification as read (idempotent)
        resp_read = client.patch(f"/api/v1/staff/notifications/{r1.id}/read")
        assert resp_read.status_code == 200
        read_body = resp_read.json()
        assert read_body["id"] == str(r1.id)
        assert read_body["is_read"] is True
        assert read_body["read_at"] is not None

        # Repeat call is idempotent and keeps original read_at
        resp_read_again = client.patch(f"/api/v1/staff/notifications/{r1.id}/read")
        assert resp_read_again.status_code == 200
        assert resp_read_again.json()["read_at"] == read_body["read_at"]

        # Unread count decremented to 2 and unread_only=true returns 2 items
        assert client.get("/api/v1/staff/notifications/unread-count").json() == {"unread_count": 2}
        resp_unread = client.get("/api/v1/staff/notifications?unread_only=true")
        assert resp_unread.status_code == 200
        assert resp_unread.json()["total_items"] == 2
        assert all(not item["is_read"] for item in resp_unread.json()["items"])

        # Cross-department or unknown notification ID returns 404 (never leaks existence)
        assert client.patch(f"/api/v1/staff/notifications/{other_dept.id}/read").status_code == 404
        assert client.patch(f"/api/v1/staff/notifications/{uuid4()}/read").status_code == 404

        # 4. Mark all read for officer_a
        resp_all = client.post("/api/v1/staff/notifications/read-all")
        assert resp_all.status_code == 200
        assert resp_all.json() == {"marked_count": 2}
        assert client.get("/api/v1/staff/notifications/unread-count").json() == {"unread_count": 0}
        assert client.post("/api/v1/staff/notifications/read-all").json() == {"marked_count": 0}

        # 5. Per-officer isolation: officer_b in same department still has 3 unread
        app.dependency_overrides[require_active_user] = lambda: officer_b
        assert client.get("/api/v1/staff/notifications/unread-count").json() == {"unread_count": 3}
    finally:
        app.dependency_overrides.clear()


def test_migration_018_staff_notification_inbox_sql_is_idempotent_and_rls_protected():
    sql_path = Path("scripts/sql/migrations/018_staff_notification_inbox.sql")
    assert sql_path.exists()
    sql = sql_path.read_text(encoding="utf-8")
    lower = sql.casefold()
    assert "CREATE TABLE IF NOT EXISTS app.staff_notification_reads" in sql
    assert "ENABLE ROW LEVEL SECURITY" in sql
    assert "REVOKE ALL ON TABLE app.staff_notification_reads FROM PUBLIC" in sql
    assert "REVOKE ALL ON TABLE app.staff_notification_reads FROM anon" in sql
    assert "REVOKE ALL ON TABLE app.staff_notification_reads FROM authenticated" in sql
    assert "grant select" not in lower
    assert "auth.uid()" not in lower
    assert "pg_catalog.coalesce" not in lower
    assert "ALTER TABLE app.notification_outbox" not in sql


def test_staff_notification_repository_postgresql_sql_compilation():
    """Verify StaffNotificationRepository compiles valid PostgreSQL SQL and avoids duplicate counts."""
    from sqlalchemy.dialects import postgresql
    from backend.app.repositories.staff_notification import StaffNotificationRepository

    class _RecordingSession:
        def __init__(self) -> None:
            self.sqls: list[str] = []
            self.commits = 0

        def execute(self, stmt):
            self.sqls.append(str(stmt.compile(dialect=postgresql.dialect())))

            class _Result:
                def scalar_one(self):
                    return 2

                def scalar_one_or_none(self):
                    return uuid4()

                def all(self):
                    return []

                def scalars(self):
                    class _S:
                        def all(self):
                            return [uuid4()]

                    return _S()

            return _Result()

        def commit(self) -> None:
            self.commits += 1

    sess = _RecordingSession()
    repo = StaffNotificationRepository(sess)  # type: ignore[arg-type]
    uid = uuid4()
    nid = uuid4()

    # unread_only=True should run only 2 queries (unread count + rows), reusing unread_count as total_items
    rows, total, unread = repo.list_notifications(
        user_id=uid, department_ids=("D002",), page=1, page_size=20, unread_only=True
    )
    assert rows == [] and total == 2 and unread == 2
    assert len(sess.sqls) == 2
    assert "LEFT OUTER JOIN app.staff_notification_reads" in sess.sqls[0]
    assert "LEFT OUTER JOIN app.staff_notification_reads" in sess.sqls[1]

    # mark_read compiles ON CONFLICT DO NOTHING and commits once
    repo.mark_read(notification_id=nid, user_id=uid, department_ids=("D002",))
    assert any("ON CONFLICT (notification_id, user_id) DO NOTHING" in q for q in sess.sqls)
    assert sess.commits == 1

    # mark_all_read compiles bulk INSERT ... ON CONFLICT DO NOTHING RETURNING and commits
    marked = repo.mark_all_read(user_id=uid, department_ids=("D002",))
    assert marked == 1
    assert any("RETURNING app.staff_notification_reads.notification_id" in q for q in sess.sqls)
    assert sess.commits == 2


def test_openapi_artifact_includes_staff_notification_routes():
    import json

    artifact = json.loads(Path("artifacts/openapi.json").read_text(encoding="utf-8"))
    live = app.openapi()
    expected_paths = {
        "/api/v1/staff/notifications",
        "/api/v1/staff/notifications/unread-count",
        "/api/v1/staff/notifications/{notification_id}/read",
        "/api/v1/staff/notifications/read-all",
    }
    assert expected_paths.issubset(set(live["paths"].keys()))
    assert expected_paths.issubset(set(artifact["paths"].keys()))


def test_e03_loop_escalation_copy_and_pre_014_and_supervisor_sql_scoping():
    """Verify loop alerts use accurate escalation copy, pre-014 inbox stays safe, and supervisor scoping compiles."""
    from sqlalchemy.dialects import postgresql
    from backend.app.repositories.staff_notification import StaffNotificationRepository
    from backend.app.services.staff_notification import _build_safe_copy

    # 1. Accurate wording for e03:loop: alerts (both standard and sensitive-masked)
    now = datetime.now(timezone.utc)
    std_row = StaffNotificationRow(
        id=uuid4(),
        event_type="SLA_WARNING",
        grievance_id=uuid4(),
        grievance_reference="NS-2026-000888",
        department_id="D002",
        taluka_name="Nanded",
        priority="HIGH",
        is_sensitive_masked=False,
        created_at=now,
        read_at=None,
        action_key="e03:loop:task-1:1",
    )
    title, msg = _build_safe_copy(std_row)
    assert title == "Hand-off loop escalation — supervisor intervention required"
    assert "transfer-locked" in msg.lower()
    assert "supervisor intervention" in msg.lower()
    assert "SLA" not in title

    sens_row = StaffNotificationRow(
        id=uuid4(),
        event_type="SLA_WARNING",
        grievance_id=uuid4(),
        grievance_reference="NS-2026-000889",
        department_id="D002",
        taluka_name="Kinwat",
        priority="HIGH",
        is_sensitive_masked=True,
        created_at=now,
        read_at=None,
        action_key="e03:loop:task-2:1",
    )
    s_title, s_msg = _build_safe_copy(sens_row)
    assert s_title == "Hand-off loop escalation — supervisor intervention required"
    assert "Kinwat" not in s_msg
    assert "Protected grievance" in s_msg

    # 2. Pre-Migration-014 safety & post-Migration-014 supervisor-only EXISTS filter
    class _RecSession:
        def __init__(self) -> None:
            self.sqls: list[str] = []

        def execute(self, stmt):
            self.sqls.append(str(stmt.compile(dialect=postgresql.dialect())))

            class _Res:
                def scalar_one(self):
                    return 0

                def all(self):
                    return []

            return _Res()

    uid = uuid4()
    # Pre-014: _e03_tables_present() returns False -> SQL must NOT reference grievance_department_tasks
    sess_pre = _RecSession()
    repo_pre = StaffNotificationRepository(sess_pre)  # type: ignore[arg-type]
    repo_pre.list_notifications(
        user_id=uid,
        department_ids=("D002",),
        supervisor_department_ids=("D020",),
        page=1,
        page_size=20,
    )
    assert all("grievance_department_tasks" not in q for q in sess_pre.sqls)

    # Post-014: non-supervisor excludes e03:loop: without EXISTS; supervisor includes EXISTS with owner check
    sess_off = _RecSession()
    repo_off = StaffNotificationRepository(sess_off)  # type: ignore[arg-type]
    repo_off._e03_tables_present = lambda: True  # type: ignore[method-assign]
    repo_off.list_notifications(
        user_id=uid,
        department_ids=("D002",),
        supervisor_department_ids=(),
        page=1,
        page_size=20,
    )
    assert any("action_key" in q for q in sess_off.sqls)
    assert all("grievance_department_tasks" not in q for q in sess_off.sqls)

    sess_sup = _RecSession()
    repo_sup = StaffNotificationRepository(sess_sup)  # type: ignore[arg-type]
    repo_sup._e03_tables_present = lambda: True  # type: ignore[method-assign]
    repo_sup.list_notifications(
        user_id=uid,
        department_ids=("D020",),
        supervisor_department_ids=("D020",),
        page=1,
        page_size=20,
    )
    assert any(
        "grievance_department_tasks" in q
        and "responsible_owner_user_id" in q
        and "transfers_locked" in q
        and "transfer_leg_sequence" in q
        and "replace(" in q.lower()
        for q in sess_sup.sqls
    )


def test_e07_pre_migration_and_post_migration_sql_scoping_preserves_e03():
    """Verify _e07_tables_present() guards E07 SQL pre-migration while preserving E03 loop scoping."""
    from sqlalchemy.dialects import postgresql
    from backend.app.repositories.staff_notification import StaffNotificationRepository

    class _RecSession:
        def __init__(self) -> None:
            self.sqls: list[str] = []
            self.commits = 0

        def execute(self, stmt):
            self.sqls.append(str(stmt.compile(dialect=postgresql.dialect())))

            class _Res:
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

            return _Res()

        def commit(self) -> None:
            self.commits += 1

    uid = uuid4()
    nid = uuid4()

    # 1. Pre-E07 + pre-E03: neither optional table referenced; e03:loop: still excluded
    sess_pre_both = _RecSession()
    repo_pre_both = StaffNotificationRepository(sess_pre_both)  # type: ignore[arg-type]
    repo_pre_both._e07_tables_present = lambda: False  # type: ignore[method-assign]
    repo_pre_both._e03_tables_present = lambda: False  # type: ignore[method-assign]
    repo_pre_both.list_notifications(
        user_id=uid,
        department_ids=("D002",),
        supervisor_department_ids=("D020",),
        page=1,
        page_size=20,
    )
    repo_pre_both.mark_read(
        notification_id=nid,
        user_id=uid,
        department_ids=("D002",),
        supervisor_department_ids=("D020",),
    )
    repo_pre_both.mark_all_read(
        user_id=uid,
        department_ids=("D002",),
        supervisor_department_ids=("D020",),
    )
    assert sess_pre_both.sqls
    assert all("grievance_escalation_history" not in q for q in sess_pre_both.sqls)
    assert all("grievance_department_tasks" not in q for q in sess_pre_both.sqls)
    assert all(
        "action_key" in q
        for q in sess_pre_both.sqls
        if q.lstrip().startswith("SELECT") and "app.notification_outbox" in q
    )

    # 2. Pre-E07 + post-E03: E07 omitted, E03 supervisor EXISTS preserved
    sess_pre_e07_post_e03 = _RecSession()
    repo_pre_e07_post_e03 = StaffNotificationRepository(sess_pre_e07_post_e03)  # type: ignore[arg-type]
    repo_pre_e07_post_e03._e07_tables_present = lambda: False  # type: ignore[method-assign]
    repo_pre_e07_post_e03._e03_tables_present = lambda: True  # type: ignore[method-assign]
    repo_pre_e07_post_e03.list_notifications(
        user_id=uid,
        department_ids=("D020",),
        supervisor_department_ids=("D020",),
        page=1,
        page_size=20,
    )
    assert all("grievance_escalation_history" not in q for q in sess_pre_e07_post_e03.sqls)
    assert any(
        "grievance_department_tasks" in q
        and "ESCALATED_LOOP_BLOCKED" not in q
        and "transfers_locked" in q
        for q in sess_pre_e07_post_e03.sqls
    )

    # 3. Post-E07 + post-E03: both E07 history scoping and E03 loop scoping present
    sess_post_both = _RecSession()
    repo_post_both = StaffNotificationRepository(sess_post_both)  # type: ignore[arg-type]
    repo_post_both._e07_tables_present = lambda: True  # type: ignore[method-assign]
    repo_post_both._e03_tables_present = lambda: True  # type: ignore[method-assign]
    repo_post_both.list_notifications(
        user_id=uid,
        department_ids=("D020",),
        supervisor_department_ids=("D020",),
        page=1,
        page_size=20,
    )
    assert any(
        "grievance_escalation_history" in q
        and "manual_assignment_required" in q
        and "target_user_id" in q
        for q in sess_post_both.sqls
    )
    assert any(
        "grievance_department_tasks" in q and "transfers_locked" in q
        for q in sess_post_both.sqls
    )
    # E07-reserved action_key prefix must be excluded from generic visibility in both modes
    assert any(
        "action_key NOT LIKE" in q
        for q in sess_pre_both.sqls
        if q.lstrip().startswith("SELECT") and "app.notification_outbox" in q
    )


def test_settings_preserve_e03_e05_and_e07_defaults_and_validation():
    """FIX-03 regression test: E03, E05, and E07 settings coexist without duplicate declarations."""
    import pytest
    from pydantic import ValidationError
    from backend.app.core.config import Settings

    s = Settings(_env_file=None)
    # E03
    assert s.e03_escalation_department_id == "D020"
    # E05
    assert s.e05_followup_enabled is True
    assert s.e05_reminders_enabled is True
    assert s.e05_first_reminder_hours == 24
    assert s.e05_second_reminder_hours == 48
    assert s.e05_final_reminder_hours == 72
    assert s.e05_max_reminders == 3
    assert s.e05_monitor_batch_size == 50
    assert s.e05_human_review_after_hours == 96
    # E07 (safe default: disabled)
    assert s.escalation_monitor_enabled is False
    assert s.escalation_monitor_batch_size == 50
    assert s.escalation_monitor_poll_interval_seconds == 60.0
    # Feature flags remain independent
    s_e07 = Settings(_env_file=None, escalation_monitor_enabled=True)
    assert s_e07.escalation_monitor_enabled is True
    assert s_e07.notifications_enabled is False
    assert s_e07.notification_dispatcher_enabled is False
    assert s_e07.sla_monitor_enabled is False
    # Validation bounds enforced
    with pytest.raises(ValidationError):
        Settings(_env_file=None, escalation_monitor_batch_size=0)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, escalation_monitor_poll_interval_seconds=0.5)
