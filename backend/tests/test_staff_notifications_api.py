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
