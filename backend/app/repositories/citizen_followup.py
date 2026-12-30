"""PostgreSQL repository for Extension 05 — Citizen Follow-Ups, Audit Events & Reminder Claims."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
import uuid

from sqlalchemy import and_, asc, desc, func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from ..models.citizen_followup import (
    CitizenFollowup,
    CitizenFollowupEvent,
    CitizenReminderClaim,
)
from ..models.grievance import Grievance
from ..schemas.citizen_followup import ACTIVE_FOLLOWUP_STATUSES


@dataclass(frozen=True)
class FollowupJoinedRow:
    """Authoritative join of app.citizen_followups with app.grievances."""

    followup: CitizenFollowup
    tracking_number: str
    citizen_id: uuid.UUID
    department_id: str
    grievance_status: str
    grievance_priority: str
    preferred_language: str
    grievance_is_sensitive: bool
    grievance_identity_hiding: bool


class CitizenFollowupRepository:
    """PostgreSQL repository with FOR UPDATE SKIP LOCKED worker claims and append-only audit."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get_grievance(self, grievance_id: uuid.UUID) -> Grievance | None:
        return self._session.execute(
            select(Grievance).where(Grievance.id == grievance_id)
        ).scalar_one_or_none()

    def get_active_followup(
        self,
        *,
        grievance_id: uuid.UUID,
        followup_type: str,
    ) -> CitizenFollowup | None:
        return self._session.execute(
            select(CitizenFollowup)
            .where(
                and_(
                    CitizenFollowup.grievance_id == grievance_id,
                    CitizenFollowup.followup_type == followup_type,
                    CitizenFollowup.status.in_(tuple(ACTIVE_FOLLOWUP_STATUSES)),
                )
            )
            .order_by(desc(CitizenFollowup.request_generation))
            .limit(1)
        ).scalar_one_or_none()

    def next_generation(self, *, grievance_id: uuid.UUID, followup_type: str) -> int:
        max_gen = self._session.execute(
            select(func.coalesce(func.max(CitizenFollowup.request_generation), 0)).where(
                and_(
                    CitizenFollowup.grievance_id == grievance_id,
                    CitizenFollowup.followup_type == followup_type,
                )
            )
        ).scalar_one()
        return int(max_gen or 0) + 1

    def add_followup(self, followup: CitizenFollowup) -> CitizenFollowup:
        self._session.add(followup)
        self._session.flush()
        return followup

    def add_event(
        self,
        *,
        followup_id: uuid.UUID,
        grievance_id: uuid.UUID,
        event_type: str,
        actor_role: str,
        summary_redacted: str,
        actor_user_id: uuid.UUID | None = None,
        reason_code: str | None = None,
        policy_revision: str | None = None,
        occurred_at: datetime | None = None,
    ) -> CitizenFollowupEvent:
        evt = CitizenFollowupEvent(
            followup_id=followup_id,
            grievance_id=grievance_id,
            event_type=event_type,
            actor_role=actor_role,
            actor_user_id=actor_user_id,
            reason_code=reason_code,
            summary_redacted=summary_redacted[:400],
            policy_revision=policy_revision,
            occurred_at=occurred_at or datetime.now(timezone.utc),
        )
        self._session.add(evt)
        self._session.flush()
        return evt

    def claim_reminder_idempotent(
        self,
        *,
        idempotency_key: str,
        followup_id: uuid.UUID,
        grievance_id: uuid.UUID,
        request_generation: int,
        reminder_sequence: int,
        claim_kind: str,
        outbox_id: uuid.UUID | None = None,
        claimed_at: datetime | None = None,
    ) -> uuid.UUID | None:
        """Atomically claim a reminder/intervention slot; returns claim ID or None on duplicate."""
        stmt = (
            pg_insert(CitizenReminderClaim)
            .values(
                idempotency_key=idempotency_key,
                followup_id=followup_id,
                grievance_id=grievance_id,
                request_generation=request_generation,
                reminder_sequence=reminder_sequence,
                claim_kind=claim_kind,
                outbox_id=outbox_id,
                claimed_at=claimed_at or datetime.now(timezone.utc),
            )
            .on_conflict_do_nothing()
            .returning(CitizenReminderClaim.id)
        )
        return self._session.execute(stmt).scalar_one_or_none()

    def _to_joined(self, row) -> FollowupJoinedRow:
        return FollowupJoinedRow(
            followup=row[0],
            tracking_number=str(row[1]),
            citizen_id=row[2],
            department_id=str(row[3]),
            grievance_status=str(row[4]),
            grievance_priority=str(row[5]),
            preferred_language=str(row[6] or "mr"),
            grievance_is_sensitive=bool(row[7]),
            grievance_identity_hiding=bool(row[8]),
        )

    def _base_join_select(self):
        return (
            select(
                CitizenFollowup,
                Grievance.tracking_number,
                Grievance.citizen_id,
                Grievance.department_id,
                Grievance.status,
                Grievance.priority,
                Grievance.original_language,
                Grievance.is_sensitive,
                Grievance.identity_hiding,
            )
            .select_from(CitizenFollowup)
            .join(Grievance, CitizenFollowup.grievance_id == Grievance.id)
        )

    def list_for_citizen(
        self,
        *,
        citizen_id: uuid.UUID,
        grievance_id: uuid.UUID | None = None,
        page: int = 1,
        page_size: int = 20,
        active_only: bool = False,
    ) -> tuple[list[FollowupJoinedRow], int, int]:
        conds = [Grievance.citizen_id == citizen_id]
        if grievance_id is not None:
            conds.append(CitizenFollowup.grievance_id == grievance_id)

        action_count = int(
            self._session.execute(
                select(func.count(CitizenFollowup.id))
                .select_from(CitizenFollowup)
                .join(Grievance, CitizenFollowup.grievance_id == Grievance.id)
                .where(and_(*conds))
                .where(CitizenFollowup.status.in_(tuple(ACTIVE_FOLLOWUP_STATUSES)))
            ).scalar_one()
            or 0
        )

        if active_only:
            total_items = action_count
            conds.append(CitizenFollowup.status.in_(tuple(ACTIVE_FOLLOWUP_STATUSES)))
        else:
            total_items = int(
                self._session.execute(
                    select(func.count(CitizenFollowup.id))
                    .select_from(CitizenFollowup)
                    .join(Grievance, CitizenFollowup.grievance_id == Grievance.id)
                    .where(and_(*conds))
                ).scalar_one()
                or 0
            )

        offset = (page - 1) * page_size
        stmt = (
            self._base_join_select()
            .where(and_(*conds))
            .order_by(desc(CitizenFollowup.original_requested_at), desc(CitizenFollowup.id))
            .offset(offset)
            .limit(page_size)
        )
        rows = [self._to_joined(r) for r in self._session.execute(stmt).all()]
        return rows, total_items, action_count

    def list_for_staff(
        self,
        *,
        department_ids: Sequence[str],
        page: int = 1,
        page_size: int = 20,
        awaiting_only: bool = False,
        reminder_overdue: bool = False,
        human_review_only: bool = False,
        critical_only: bool = False,
        followup_type: str | None = None,
        now: datetime | None = None,
    ) -> tuple[list[FollowupJoinedRow], int]:
        if not department_ids:
            return [], 0
        ref_now = now or datetime.now(timezone.utc)
        conds = [Grievance.department_id.in_(tuple(department_ids))]
        if awaiting_only:
            conds.append(CitizenFollowup.status.in_(tuple(ACTIVE_FOLLOWUP_STATUSES)))
        if reminder_overdue:
            conds.append(CitizenFollowup.status.in_(tuple(ACTIVE_FOLLOWUP_STATUSES)))
            conds.append(CitizenFollowup.next_reminder_at.is_not(None))
            conds.append(CitizenFollowup.next_reminder_at <= ref_now)
        if human_review_only:
            conds.append(CitizenFollowup.human_review_required.is_(True))
        if critical_only:
            conds.append(CitizenFollowup.urgency_level == "CRITICAL")
        if followup_type:
            conds.append(CitizenFollowup.followup_type == followup_type)

        total_items = int(
            self._session.execute(
                select(func.count(CitizenFollowup.id))
                .select_from(CitizenFollowup)
                .join(Grievance, CitizenFollowup.grievance_id == Grievance.id)
                .where(and_(*conds))
            ).scalar_one()
            or 0
        )

        offset = (page - 1) * page_size
        stmt = (
            self._base_join_select()
            .where(and_(*conds))
            .order_by(
                desc(CitizenFollowup.human_review_required),
                asc(CitizenFollowup.original_requested_at),
                asc(CitizenFollowup.id),
            )
            .offset(offset)
            .limit(page_size)
        )
        rows = [self._to_joined(r) for r in self._session.execute(stmt).all()]
        return rows, total_items

    def get_joined_for_staff(
        self,
        *,
        followup_id: uuid.UUID,
        department_ids: Sequence[str],
    ) -> FollowupJoinedRow | None:
        if not department_ids:
            return None
        row = self._session.execute(
            self._base_join_select().where(
                and_(
                    CitizenFollowup.id == followup_id,
                    Grievance.department_id.in_(tuple(department_ids)),
                )
            )
        ).one_or_none()
        return self._to_joined(row) if row is not None else None

    def list_events_for_followup(
        self, followup_id: uuid.UUID
    ) -> list[CitizenFollowupEvent]:
        return list(
            self._session.execute(
                select(CitizenFollowupEvent)
                .where(CitizenFollowupEvent.followup_id == followup_id)
                .order_by(asc(CitizenFollowupEvent.occurred_at), asc(CitizenFollowupEvent.id))
            )
            .scalars()
            .all()
        )

    def summarize_for_staff(
        self,
        *,
        department_ids: Sequence[str],
        now: datetime | None = None,
    ) -> tuple[int, int, int, int, int]:
        if not department_ids:
            return 0, 0, 0, 0, 0
        ref_now = now or datetime.now(timezone.utc)
        base = and_(
            Grievance.department_id.in_(tuple(department_ids)),
            CitizenFollowup.status.in_(tuple(ACTIVE_FOLLOWUP_STATUSES)),
        )

        def _cnt(extra=None) -> int:
            stmt = (
                select(func.count(CitizenFollowup.id))
                .select_from(CitizenFollowup)
                .join(Grievance, CitizenFollowup.grievance_id == Grievance.id)
                .where(base if extra is None else and_(base, extra))
            )
            return int(self._session.execute(stmt).scalar_one() or 0)

        awaiting = _cnt()
        overdue = _cnt(
            and_(
                CitizenFollowup.next_reminder_at.is_not(None),
                CitizenFollowup.next_reminder_at <= ref_now,
            )
        )
        human_rev = _cnt(CitizenFollowup.human_review_required.is_(True))
        critical = _cnt(CitizenFollowup.urgency_level == "CRITICAL")
        unack = _cnt(
            and_(
                CitizenFollowup.human_review_required.is_(True),
                CitizenFollowup.human_acknowledged_at.is_(None),
            )
        )
        return awaiting, overdue, human_rev, critical, unack

    def lock_due_followups_batch(
        self,
        *,
        now: datetime,
        human_review_cutoff: datetime,
        limit: int = 50,
    ) -> list[FollowupJoinedRow]:
        """Claim a bounded batch of due follow-ups using FOR UPDATE SKIP LOCKED for multi-worker safety."""
        due_cond = and_(
            CitizenFollowup.status.in_(
                ("AWAITING_RESPONSE", "REMINDER_SCHEDULED", "REMINDER_SENT", "ACTION_REQUIRED")
            ),
            or_(
                and_(
                    CitizenFollowup.next_reminder_at.is_not(None),
                    CitizenFollowup.next_reminder_at <= now,
                    CitizenFollowup.reminder_count < CitizenFollowup.maximum_reminders,
                ),
                and_(
                    CitizenFollowup.human_review_required.is_(False),
                    CitizenFollowup.original_requested_at <= human_review_cutoff,
                ),
                and_(
                    CitizenFollowup.human_review_required.is_(False),
                    CitizenFollowup.urgency_level == "CRITICAL",
                ),
            ),
        )
        locked_ids = list(
            self._session.execute(
                select(CitizenFollowup.id)
                .where(due_cond)
                .order_by(
                    asc(CitizenFollowup.next_reminder_at),
                    asc(CitizenFollowup.original_requested_at),
                    asc(CitizenFollowup.id),
                )
                .limit(max(1, min(limit, 500)))
                .with_for_update(skip_locked=True)
            )
            .scalars()
            .all()
        )
        if not locked_ids:
            return []
        rows = self._session.execute(
            self._base_join_select()
            .where(CitizenFollowup.id.in_(locked_ids))
            .order_by(
                asc(CitizenFollowup.next_reminder_at),
                asc(CitizenFollowup.original_requested_at),
                asc(CitizenFollowup.id),
            )
        ).all()
        return [self._to_joined(r) for r in rows]

    def list_active_for_grievance(self, grievance_id: uuid.UUID) -> list[CitizenFollowup]:
        return list(
            self._session.execute(
                select(CitizenFollowup)
                .where(
                    and_(
                        CitizenFollowup.grievance_id == grievance_id,
                        CitizenFollowup.status.in_(tuple(ACTIVE_FOLLOWUP_STATUSES)),
                    )
                )
                .order_by(asc(CitizenFollowup.original_requested_at), asc(CitizenFollowup.id))
            )
            .scalars()
            .all()
        )

    def commit(self) -> None:
        self._session.commit()
