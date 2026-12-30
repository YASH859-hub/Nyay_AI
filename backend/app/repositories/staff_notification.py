"""Repository for department-scoped Officer / Staff Notification Inbox queries and read receipts."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
import uuid

from sqlalchemy import and_, desc, exists, func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from ..models.department_coordination import GrievanceDepartmentTask
from ..models.grievance import Grievance
from ..models.notification import NotificationOutbox
from ..models.staff_notification_read import StaffNotificationRead

# Staff-relevant notification selection:
# - Department/supervisor targeted intents (GRIEVANCE_ASSIGNED, SLA_WARNING, GRIEVANCE_REOPENED)
# - Newly registered grievances (1 row per grievance, no duplicate with citizen copy)
_STAFF_RECIPIENT_ALIASES: tuple[str, ...] = ("department-demo", "supervisor-demo")


@dataclass(frozen=True)
class StaffNotificationRow:
    """Projection row joining app.notification_outbox, app.grievances, and per-user read receipts."""

    id: uuid.UUID
    event_type: str
    grievance_id: uuid.UUID | None
    grievance_reference: str | None
    department_id: str | None
    taluka_name: str | None
    priority: str | None
    is_sensitive_masked: bool
    created_at: datetime
    read_at: datetime | None


class StaffNotificationRepository:
    """PostgreSQL repository for authenticated officer notification inbox operations."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def _staff_visibility_filter(self, department_ids: Sequence[str]):
        depts = tuple(department_ids)
        # FIX-05: Allow designated coordination supervisors to see cross-department loop escalation
        # alerts (recipient_alias='supervisor-demo') for tasks escalated to their department.
        escalation_subquery = exists(
            select(GrievanceDepartmentTask.id).where(
                and_(
                    GrievanceDepartmentTask.grievance_id == NotificationOutbox.grievance_id,
                    GrievanceDepartmentTask.status == "ESCALATED_LOOP_BLOCKED",
                    GrievanceDepartmentTask.responsible_department_id.in_(depts),
                )
            )
        )
        dept_match = or_(
            Grievance.department_id.in_(depts),
            and_(
                NotificationOutbox.recipient_alias == "supervisor-demo",
                NotificationOutbox.action_key.like("e03:loop:%"),
                escalation_subquery,
            ),
        )
        return and_(
            dept_match,
            or_(
                NotificationOutbox.recipient_alias.in_(_STAFF_RECIPIENT_ALIASES),
                NotificationOutbox.event_type == "GRIEVANCE_REGISTERED",
            ),
        )

    def list_notifications(
        self,
        *,
        user_id: uuid.UUID,
        department_ids: Sequence[str],
        page: int,
        page_size: int,
        unread_only: bool = False,
    ) -> tuple[list[StaffNotificationRow], int, int]:
        """Return ``(rows, total_matching_items, total_unread_count)`` for authorized departments."""
        if not department_ids:
            return [], 0, 0

        vis = self._staff_visibility_filter(department_ids)
        read_join_cond = and_(
            StaffNotificationRead.notification_id == NotificationOutbox.id,
            StaffNotificationRead.user_id == user_id,
        )

        unread_count = self.count_unread(user_id=user_id, department_ids=department_ids)

        if unread_only:
            total_items = unread_count
        else:
            count_stmt = (
                select(func.count(NotificationOutbox.id))
                .select_from(NotificationOutbox)
                .join(Grievance, NotificationOutbox.grievance_id == Grievance.id)
                .where(vis)
            )
            total_items = int(self._session.execute(count_stmt).scalar_one() or 0)

        offset = (page - 1) * page_size
        rows_stmt = (
            select(
                NotificationOutbox.id,
                NotificationOutbox.event_type,
                NotificationOutbox.grievance_id,
                Grievance.tracking_number,
                Grievance.department_id,
                Grievance.taluka_name,
                Grievance.priority,
                NotificationOutbox.is_sensitive_masked,
                Grievance.is_sensitive,
                Grievance.identity_hiding,
                NotificationOutbox.created_at,
                StaffNotificationRead.read_at,
            )
            .select_from(NotificationOutbox)
            .join(Grievance, NotificationOutbox.grievance_id == Grievance.id)
            .outerjoin(StaffNotificationRead, read_join_cond)
            .where(vis)
        )
        if unread_only:
            rows_stmt = rows_stmt.where(StaffNotificationRead.read_at.is_(None))
        rows_stmt = (
            rows_stmt.order_by(
                desc(NotificationOutbox.created_at),
                desc(NotificationOutbox.id),
            )
            .offset(offset)
            .limit(page_size)
        )

        results: list[StaffNotificationRow] = []
        for r in self._session.execute(rows_stmt).all():
            results.append(
                StaffNotificationRow(
                    id=r.id,
                    event_type=str(r.event_type),
                    grievance_id=r.grievance_id,
                    grievance_reference=str(r.tracking_number) if r.tracking_number else None,
                    department_id=str(r.department_id) if r.department_id else None,
                    taluka_name=str(r.taluka_name) if r.taluka_name else None,
                    priority=str(r.priority) if r.priority else None,
                    is_sensitive_masked=bool(
                        r.is_sensitive_masked or r.is_sensitive or r.identity_hiding
                    ),
                    created_at=r.created_at,
                    read_at=r.read_at,
                )
            )
        return results, total_items, unread_count

    def count_unread(
        self,
        *,
        user_id: uuid.UUID,
        department_ids: Sequence[str],
    ) -> int:
        if not department_ids:
            return 0
        vis = self._staff_visibility_filter(department_ids)
        read_join_cond = and_(
            StaffNotificationRead.notification_id == NotificationOutbox.id,
            StaffNotificationRead.user_id == user_id,
        )
        stmt = (
            select(func.count(NotificationOutbox.id))
            .select_from(NotificationOutbox)
            .join(Grievance, NotificationOutbox.grievance_id == Grievance.id)
            .outerjoin(StaffNotificationRead, read_join_cond)
            .where(vis)
            .where(StaffNotificationRead.read_at.is_(None))
        )
        return int(self._session.execute(stmt).scalar_one() or 0)

    def mark_read(
        self,
        *,
        notification_id: uuid.UUID,
        user_id: uuid.UUID,
        department_ids: Sequence[str],
    ) -> datetime | None:
        """Mark an authorized notification as read; returns ``read_at`` or ``None`` if not visible."""
        if not department_ids:
            return None

        vis = self._staff_visibility_filter(department_ids)
        exists_stmt = (
            select(NotificationOutbox.id)
            .select_from(NotificationOutbox)
            .join(Grievance, NotificationOutbox.grievance_id == Grievance.id)
            .where(NotificationOutbox.id == notification_id)
            .where(vis)
        )
        found = self._session.execute(exists_stmt).scalar_one_or_none()
        if found is None:
            return None

        now = datetime.now(timezone.utc)
        insert_stmt = (
            pg_insert(StaffNotificationRead)
            .values(
                notification_id=notification_id,
                user_id=user_id,
                read_at=now,
            )
            .on_conflict_do_nothing(index_elements=["notification_id", "user_id"])
        )
        self._session.execute(insert_stmt)
        self._session.commit()

        read_at = self._session.execute(
            select(StaffNotificationRead.read_at).where(
                and_(
                    StaffNotificationRead.notification_id == notification_id,
                    StaffNotificationRead.user_id == user_id,
                )
            )
        ).scalar_one()
        return read_at

    def mark_all_read(
        self,
        *,
        user_id: uuid.UUID,
        department_ids: Sequence[str],
    ) -> int:
        """Mark all currently unread authorized notifications as read for ``user_id``."""
        if not department_ids:
            return 0

        vis = self._staff_visibility_filter(department_ids)
        read_join_cond = and_(
            StaffNotificationRead.notification_id == NotificationOutbox.id,
            StaffNotificationRead.user_id == user_id,
        )
        unread_ids = list(
            self._session.execute(
                select(NotificationOutbox.id)
                .select_from(NotificationOutbox)
                .join(Grievance, NotificationOutbox.grievance_id == Grievance.id)
                .outerjoin(StaffNotificationRead, read_join_cond)
                .where(vis)
                .where(StaffNotificationRead.read_at.is_(None))
            ).scalars().all()
        )
        if not unread_ids:
            return 0

        now = datetime.now(timezone.utc)
        insert_stmt = (
            pg_insert(StaffNotificationRead)
            .values(
                [
                    {
                        "notification_id": nid,
                        "user_id": user_id,
                        "read_at": now,
                    }
                    for nid in unread_ids
                ]
            )
            .on_conflict_do_nothing(index_elements=["notification_id", "user_id"])
            .returning(StaffNotificationRead.notification_id)
        )
        inserted = list(self._session.execute(insert_stmt).scalars().all())
        self._session.commit()
        return len(inserted)
