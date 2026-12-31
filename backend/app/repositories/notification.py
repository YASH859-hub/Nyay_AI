"""PostgreSQL repository layer for notification outbox, deliveries, callbacks & SLA claims."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import datetime
import uuid

from sqlalchemy import and_, case, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from ..models.grievance import Grievance
from ..models.live_policy import GrievanceEffectivePolicy
from ..models.notification import (
    NotificationCallbackReceipt,
    NotificationDelivery,
    NotificationDeliveryAttempt,
    NotificationOutbox,
    SlaAlertClaim,
)


@dataclass(frozen=True, slots=True)
class ClaimedDelivery:
    """Short-lived claimed delivery work item handed off for HTTP dispatch outside DB locks."""

    delivery_id: str
    outbox_id: uuid.UUID
    attempt_number: int
    channel: str
    recipient_alias: str
    preferred_language: str
    template: str
    canonical_payload: str
    payload_hash: str
    max_attempts: int


@dataclass(frozen=True, slots=True)
class ActiveSlaGrievanceCandidate:
    """Minimal authoritative operational fields evaluated by the scheduled SLA monitor."""

    grievance_id: uuid.UUID
    department_id: str
    submitted_at: datetime.datetime
    sla_days: int
    sla_due_at: datetime.datetime
    status: str
    is_sensitive: bool
    identity_hiding: bool


class NotificationRepository:
    """SQLAlchemy 2.0 repository operating strictly inside caller-managed transactions."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get_outbox_by_action_key(self, action_key: str) -> NotificationOutbox | None:
        stmt = select(NotificationOutbox).where(NotificationOutbox.action_key == action_key)
        return self._session.scalars(stmt).first()

    def create_outbox_with_deliveries(
        self,
        *,
        outbox: NotificationOutbox,
        deliveries: Sequence[NotificationDelivery],
    ) -> tuple[NotificationOutbox, list[NotificationDelivery], bool]:
        """Idempotently insert outbox + per-channel deliveries inside caller's transaction.

        Uses SAVEPOINT so duplicate ``action_key`` cleanly preserves prior rows without
        aborting or prematurely committing the parent grievance transaction.
        """
        existing = self.get_outbox_by_action_key(outbox.action_key)
        if existing is not None:
            existing_dlvs = list(
                self._session.scalars(
                    select(NotificationDelivery).where(
                        NotificationDelivery.outbox_id == existing.id
                    )
                ).all()
            )
            return existing, existing_dlvs, False

        nested = self._session.begin_nested()
        try:
            self._session.add(outbox)
            self._session.flush()
            for dlv in deliveries:
                self._session.add(dlv)
            self._session.flush()
            nested.commit()
            return outbox, list(deliveries), True
        except IntegrityError:
            nested.rollback()
            winner = self.get_outbox_by_action_key(outbox.action_key)
            if winner is None:
                raise
            winner_dlvs = list(
                self._session.scalars(
                    select(NotificationDelivery).where(
                        NotificationDelivery.outbox_id == winner.id
                    )
                ).all()
            )
            return winner, winner_dlvs, False

    def lock_delivery_by_delivery_id(self, delivery_id: str) -> NotificationDelivery | None:
        stmt = (
            select(NotificationDelivery)
            .where(NotificationDelivery.delivery_id == delivery_id)
            .with_for_update()
        )
        return self._session.scalars(stmt).first()

    def get_delivery_by_delivery_id(self, delivery_id: str) -> NotificationDelivery | None:
        stmt = select(NotificationDelivery).where(
            NotificationDelivery.delivery_id == delivery_id
        )
        return self._session.scalars(stmt).first()

    def get_latest_attempt(self, delivery_id: str) -> NotificationDeliveryAttempt | None:
        stmt = (
            select(NotificationDeliveryAttempt)
            .where(NotificationDeliveryAttempt.delivery_id == delivery_id)
            .order_by(NotificationDeliveryAttempt.attempt_number.desc())
            .limit(1)
        )
        return self._session.scalars(stmt).first()

    def get_attempt_by_number(
        self, delivery_id: str, attempt_number: int
    ) -> NotificationDeliveryAttempt | None:
        stmt = select(NotificationDeliveryAttempt).where(
            and_(
                NotificationDeliveryAttempt.delivery_id == delivery_id,
                NotificationDeliveryAttempt.attempt_number == attempt_number,
            )
        )
        return self._session.scalars(stmt).first()

    def get_receipt_by_fingerprint(
        self, receipt_fingerprint: str
    ) -> NotificationCallbackReceipt | None:
        stmt = select(NotificationCallbackReceipt).where(
            NotificationCallbackReceipt.receipt_fingerprint == receipt_fingerprint
        )
        return self._session.scalars(stmt).first()

    def add_and_flush(self, instance: object) -> None:
        self._session.add(instance)
        self._session.flush()

    def flush(self) -> None:
        self._session.flush()

    def commit(self) -> None:
        self._session.commit()

    def rollback(self) -> None:
        self._session.rollback()

    def recover_expired_leases(self, *, now: datetime.datetime) -> int:
        """Unlock stale PROCESSING leases whose worker died or paused beyond lease expiry."""
        stmt = (
            select(NotificationDelivery)
            .where(
                and_(
                    NotificationDelivery.status == "PROCESSING",
                    NotificationDelivery.lease_expires_at.is_not(None),
                    NotificationDelivery.lease_expires_at <= now,
                )
            )
            .with_for_update(skip_locked=True)
        )
        stale_rows = list(self._session.scalars(stmt).all())
        count = 0
        for row in stale_rows:
            if row.status != "PROCESSING":
                continue
            row.lease_owner = None
            row.lease_expires_at = None
            row.last_error_code = "WORKER_LEASE_EXPIRED"
            row.updated_at = now
            if row.attempt_count >= row.max_attempts:
                row.status = "DEAD_LETTER"
                row.next_attempt_at = None
            else:
                row.status = "RETRY_PENDING"
                row.next_attempt_at = now
            attempt = self.get_latest_attempt(row.delivery_id)
            if attempt is not None and attempt.result_status == "DISPATCHING":
                attempt.completed_at = now
                attempt.result_status = (
                    "DEAD_LETTER" if row.status == "DEAD_LETTER" else "RETRY_SCHEDULED"
                )
                attempt.error_code = "WORKER_LEASE_EXPIRED"
            count += 1
        if count:
            self._session.flush()
        return count

    def reconcile_timed_out_callbacks(
        self,
        *,
        now: datetime.datetime,
        callback_timeout_seconds: int,
    ) -> int:
        """Promote stale AWAITING_CALLBACK / RECONCILIATION_REQUIRED deliveries for retry."""
        cutoff = now - datetime.timedelta(seconds=callback_timeout_seconds)
        stmt = (
            select(NotificationDelivery)
            .where(
                and_(
                    NotificationDelivery.status.in_(
                        ("AWAITING_CALLBACK", "RECONCILIATION_REQUIRED")
                    ),
                    NotificationDelivery.last_attempt_at.is_not(None),
                    NotificationDelivery.last_attempt_at <= cutoff,
                )
            )
            .with_for_update(skip_locked=True)
        )
        rows = list(self._session.scalars(stmt).all())
        count = 0
        for row in rows:
            if row.status == "DELIVERED":
                continue
            row.updated_at = now
            if row.attempt_count >= row.max_attempts:
                row.status = "DEAD_LETTER"
                row.last_error_code = row.last_error_code or "CALLBACK_TIMEOUT_EXHAUSTED"
                row.next_attempt_at = None
            else:
                row.status = "RETRY_PENDING"
                row.last_error_code = row.last_error_code or "CALLBACK_TIMEOUT"
                row.next_attempt_at = now
            count += 1
        if count:
            self._session.flush()
        return count

    def claim_due_deliveries(
        self,
        *,
        worker_id: str,
        now: datetime.datetime,
        batch_size: int,
        lease_seconds: int,
    ) -> list[ClaimedDelivery]:
        """Claim pending or due retry deliveries atomically via FOR UPDATE SKIP LOCKED."""
        stmt = (
            select(NotificationDelivery, NotificationOutbox)
            .join(
                NotificationOutbox,
                NotificationDelivery.outbox_id == NotificationOutbox.id,
            )
            .where(
                and_(
                    NotificationDelivery.status.in_(("PENDING", "RETRY_PENDING")),
                    or_(
                        NotificationDelivery.next_attempt_at.is_(None),
                        NotificationDelivery.next_attempt_at <= now,
                    ),
                    NotificationDelivery.attempt_count < NotificationDelivery.max_attempts,
                )
            )
            .order_by(
                case(
                    (NotificationDelivery.next_attempt_at.is_(None), 0),
                    else_=1,
                ),
                NotificationDelivery.next_attempt_at.asc(),
                NotificationDelivery.created_at.asc(),
                NotificationDelivery.id.asc(),
            )
            .limit(batch_size)
            .with_for_update(of=NotificationDelivery, skip_locked=True)
        )
        rows = self._session.execute(stmt).all()
        if not rows:
            return []

        lease_expires = now + datetime.timedelta(seconds=lease_seconds)
        claimed: list[ClaimedDelivery] = []
        for delivery, outbox in rows:
            new_attempt_num = delivery.attempt_count + 1
            delivery.status = "PROCESSING"
            delivery.attempt_count = new_attempt_num
            delivery.last_attempt_at = now
            delivery.next_attempt_at = None
            delivery.lease_owner = worker_id
            delivery.lease_expires_at = lease_expires
            delivery.updated_at = now

            attempt = NotificationDeliveryAttempt(
                delivery_id=delivery.delivery_id,
                attempt_number=new_attempt_num,
                started_at=now,
                result_status="DISPATCHING",
                created_at=now,
            )
            self._session.add(attempt)
            claimed.append(
                ClaimedDelivery(
                    delivery_id=delivery.delivery_id,
                    outbox_id=outbox.id,
                    attempt_number=new_attempt_num,
                    channel=delivery.channel,
                    recipient_alias=outbox.recipient_alias,
                    preferred_language=outbox.preferred_language,
                    template=outbox.template,
                    canonical_payload=delivery.canonical_payload,
                    payload_hash=delivery.payload_hash,
                    max_attempts=delivery.max_attempts,
                )
            )
        self._session.flush()
        return claimed

    def list_deliveries_for_grievance(
        self,
        grievance_id: uuid.UUID,
    ) -> list[tuple[NotificationDelivery, NotificationOutbox]]:
        stmt = (
            select(NotificationDelivery, NotificationOutbox)
            .join(
                NotificationOutbox,
                NotificationDelivery.outbox_id == NotificationOutbox.id,
            )
            .where(NotificationOutbox.grievance_id == grievance_id)
            .order_by(NotificationDelivery.created_at.asc(), NotificationDelivery.channel.asc())
        )
        return [(row[0], row[1]) for row in self._session.execute(stmt).all()]

    def list_active_grievances_for_sla(
        self,
        *,
        limit: int = 50,
        after_id: uuid.UUID | None = None,
    ) -> list[ActiveSlaGrievanceCandidate]:
        conditions = [Grievance.status.notin_(("RESOLVED", "CLOSED"))]
        if after_id is not None:
            conditions.append(Grievance.id > after_id)
        try:
            has_eff_table = (
                self._session.execute(
                    text("SELECT pg_catalog.to_regclass('app.grievance_effective_policies')")
                ).scalar_one_or_none()
                is not None
            )
        except Exception:
            has_eff_table = False

        if has_eff_table:
            stmt = (
                select(
                    Grievance.id,
                    Grievance.department_id,
                    Grievance.submitted_at,
                    func.coalesce(
                        GrievanceEffectivePolicy.effective_sla_days,
                        Grievance.sla_days,
                    ).label("sla_days"),
                    func.coalesce(
                        GrievanceEffectivePolicy.effective_deadline,
                        Grievance.sla_due_at,
                    ).label("sla_due_at"),
                    Grievance.status,
                    or_(
                        Grievance.is_sensitive,
                        func.coalesce(GrievanceEffectivePolicy.identity_protected, False),
                    ).label("is_sensitive"),
                    Grievance.identity_hiding,
                )
                .outerjoin(
                    GrievanceEffectivePolicy,
                    GrievanceEffectivePolicy.grievance_id == Grievance.id,
                )
                .where(and_(*conditions))
                .order_by(Grievance.id.asc())
                .limit(limit)
            )
        else:
            stmt = (
                select(
                    Grievance.id,
                    Grievance.department_id,
                    Grievance.submitted_at,
                    Grievance.sla_days,
                    Grievance.sla_due_at,
                    Grievance.status,
                    Grievance.is_sensitive,
                    Grievance.identity_hiding,
                )
                .where(and_(*conditions))
                .order_by(Grievance.id.asc())
                .limit(limit)
            )
        rows = self._session.execute(stmt).mappings().all()
        return [
            ActiveSlaGrievanceCandidate(
                grievance_id=r["id"],
                department_id=r["department_id"],
                submitted_at=r["submitted_at"],
                sla_days=r["sla_days"],
                sla_due_at=r["sla_due_at"],
                status=r["status"],
                is_sensitive=bool(r["is_sensitive"]),
                identity_hiding=bool(r["identity_hiding"]),
            )
            for r in rows
        ]

    def insert_sla_claim_if_absent(
        self,
        *,
        grievance_id: uuid.UUID,
        deadline_at: datetime.datetime,
        threshold: str,
        outbox_id: uuid.UUID,
        claimed_at: datetime.datetime,
    ) -> bool:
        """Atomically insert SLA claim row; return False on duplicate conflict."""
        self._session.flush()
        stmt = (
            pg_insert(SlaAlertClaim)
            .values(
                grievance_id=grievance_id,
                deadline_at=deadline_at,
                threshold=threshold,
                outbox_id=outbox_id,
                claimed_at=claimed_at,
            )
            .on_conflict_do_nothing(
                constraint="sla_alert_claims_unique_key"
            )
            .returning(SlaAlertClaim.id)
        )
        result = self._session.execute(stmt)
        return result.scalar_one_or_none() is not None


class PostgresAlertStore:
    """PostgreSQL AlertStore adapter compatible with Raj's escalation.AlertStore protocol.

    Atomic guarantee: executes ``INSERT ... ON CONFLICT DO NOTHING`` inside the caller's active
    SQLAlchemy transaction alongside outbox insertion; never commits independently.
    """

    def __init__(
        self,
        repo: NotificationRepository,
        *,
        outbox_id_provider: dict[tuple[str, str, str], uuid.UUID] | None = None,
        clock: datetime.datetime | None = None,
    ) -> None:
        self._repo = repo
        self._outbox_ids = outbox_id_provider if outbox_id_provider is not None else {}
        self._now = clock or datetime.datetime.now(datetime.UTC)

    def bind_outbox_id(
        self, case_id: str, deadline_iso: str, threshold: str, outbox_id: uuid.UUID
    ) -> None:
        self._outbox_ids[(case_id, deadline_iso, threshold)] = outbox_id

    def claim(self, case_id: str, deadline_iso: str, threshold: str) -> bool:
        grievance_uuid = uuid.UUID(str(case_id))
        deadline_dt = datetime.datetime.fromisoformat(deadline_iso)
        if deadline_dt.tzinfo is None:
            deadline_dt = deadline_dt.replace(tzinfo=datetime.UTC)
        outbox_id = self._outbox_ids.get((str(case_id), deadline_iso, threshold))
        if outbox_id is None:
            raise ValueError("Outbox ID must be bound inside the same transaction before claiming SLA alert.")
        return self._repo.insert_sla_claim_if_absent(
            grievance_id=grievance_uuid,
            deadline_at=deadline_dt,
            threshold=threshold,
            outbox_id=outbox_id,
            claimed_at=self._now,
        )
