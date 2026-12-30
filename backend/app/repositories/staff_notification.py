"""Repository for department-scoped Officer / Staff Notification Inbox queries and read receipts."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
import uuid

from sqlalchemy import String, and_, cast, desc, exists, func, inspect, literal, or_, select, text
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
    action_key: str | None = None


class StaffNotificationRepository:
    """PostgreSQL repository for authenticated officer notification inbox operations."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def _e03_tables_present(self) -> bool:
        """Preserve staff inbox compatibility before Migration 014 is applied."""
        get_bind = getattr(self._session, "get_bind", None)
        bind = get_bind() if callable(get_bind) else None
        if bind is None:
            return False
        if bind.dialect.name == "postgresql":
            reg = self._session.execute(
                text("SELECT pg_catalog.to_regclass('app.grievance_department_tasks')")
            ).scalar()
            return reg is not None
        return inspect(bind).has_table("grievance_department_tasks", schema="app")

    def _staff_visibility_filter(
        self,
        department_ids: Sequence[str],
        *,
        user_id: uuid.UUID | None = None,
        supervisor_department_ids: Sequence[str] = (),
    ):
        depts = tuple(department_ids)
        sup_depts = tuple(supervisor_department_ids)
        non_loop_dept_match = and_(
            Grievance.department_id.in_(depts),
            ~NotificationOutbox.action_key.like("e03:loop:%"),
        )
        # Restrict e03:loop: notifications strictly to authorized escalation supervisors
        # when Migration 014 tables exist; never break staff inbox when Migration 014 is absent.
        if sup_depts and self._e03_tables_present():
            owner_match = (
                or_(
                    GrievanceDepartmentTask.responsible_owner_user_id == user_id,
                    GrievanceDepartmentTask.responsible_owner_user_id.is_(None),
                )
                if user_id is not None
                else GrievanceDepartmentTask.responsible_owner_user_id.is_(None)
            )
            normalized_task_hex = func.lower(
                func.replace(cast(GrievanceDepartmentTask.id, String), "-", "")
            )
            expected_action_key = (
                literal("e03:loop:")
                .concat(normalized_task_hex)
                .concat(literal(":leg"))
                .concat(cast(GrievanceDepartmentTask.transfer_leg_sequence, String))
            )
            escalation_subquery = exists(
                select(GrievanceDepartmentTask.id).where(
                    and_(
                        GrievanceDepartmentTask.grievance_id == NotificationOutbox.grievance_id,
                        NotificationOutbox.action_key == expected_action_key,
                        GrievanceDepartmentTask.status == "ESCALATED_LOOP_BLOCKED",
                        GrievanceDepartmentTask.transfers_locked.is_(True),
                        GrievanceDepartmentTask.responsible_department_id.in_(sup_depts),
                        owner_match,
                    )
                )
            )
            dept_match = or_(
                non_loop_dept_match,
                and_(
                    NotificationOutbox.recipient_alias == "supervisor-demo",
                    NotificationOutbox.action_key.like("e03:loop:%"),
                    escalation_subquery,
                ),
            )
        else:
            dept_match = non_loop_dept_match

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
        supervisor_department_ids: Sequence[str] = (),
    ) -> tuple[list[StaffNotificationRow], int, int]:
        """Return ``(rows, total_matching_items, total_unread_count)`` for authorized departments."""
        if not department_ids:
            return [], 0, 0

        vis = self._staff_visibility_filter(
            department_ids,
            user_id=user_id,
            supervisor_department_ids=supervisor_department_ids,
        )
        read_join_cond = and_(
            StaffNotificationRead.notification_id == NotificationOutbox.id,
            StaffNotificationRead.user_id == user_id,
        )

        unread_count = self.count_unread(
            user_id=user_id,
            department_ids=department_ids,
            supervisor_department_ids=supervisor_department_ids,
        )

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
                NotificationOutbox.action_key,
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
                    action_key=str(r.action_key) if r.action_key else None,
                )
            )
        return results, total_items, unread_count

    def count_unread(
        self,
        *,
        user_id: uuid.UUID,
        department_ids: Sequence[str],
        supervisor_department_ids: Sequence[str] = (),
    ) -> int:
        if not department_ids:
            return 0
        vis = self._staff_visibility_filter(
            department_ids,
            user_id=user_id,
            supervisor_department_ids=supervisor_department_ids,
        )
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
        supervisor_department_ids: Sequence[str] = (),
    ) -> datetime | None:
        """Mark an authorized notification as read; returns ``read_at`` or ``None`` if not visible."""
        if not department_ids:
            return None

        vis = self._staff_visibility_filter(
            department_ids,
            user_id=user_id,
            supervisor_department_ids=supervisor_department_ids,
        )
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
        supervisor_department_ids: Sequence[str] = (),
    ) -> int:
        """Mark all currently unread authorized notifications as read for ``user_id``."""
        if not department_ids:
            return 0

        vis = self._staff_visibility_filter(
            department_ids,
            user_id=user_id,
            supervisor_department_ids=supervisor_department_ids,
        )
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
