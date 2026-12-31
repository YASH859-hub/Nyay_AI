from __future__ import annotations

import datetime
import uuid

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    Uuid,
    desc,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from ..database.base import Base


class NotificationOutbox(Base):
    """Authorized notification intent emitted transactionally inside app.notification_outbox."""

    __tablename__ = "notification_outbox"
    __table_args__ = (
        UniqueConstraint("event_id", name="notification_outbox_event_id_key"),
        UniqueConstraint("action_key", name="notification_outbox_action_key_key"),
        CheckConstraint(
            "event_type IN ('GRIEVANCE_REGISTERED', 'GRIEVANCE_ASSIGNED', 'SLA_WARNING', 'RESOLUTION_PROPOSED', 'GRIEVANCE_REOPENED', 'CITIZEN_INFORMATION_REQUESTED', 'CITIZEN_REMINDER', 'RESOLUTION_CONFIRMATION_REMINDER', 'CITIZEN_RESPONSE_RECEIVED', 'HUMAN_INTERVENTION_REQUIRED')",
            name="notification_outbox_event_type_check",
        ),
        CheckConstraint(
            "recipient_alias IN ('citizen-demo', 'supervisor-demo', 'department-demo')",
            name="notification_outbox_recipient_alias_check",
        ),
        CheckConstraint(
            "preferred_language IN ('mr', 'hi', 'en')",
            name="notification_outbox_preferred_language_check",
        ),
        CheckConstraint(
            "template IN ('grievance_registered', 'grievance_assigned', 'sla_warning', 'resolution_proposed', 'grievance_reopened', 'citizen_information_requested', 'citizen_reminder', 'resolution_confirmation_reminder', 'citizen_response_received', 'human_intervention_required')",
            name="notification_outbox_template_check",
        ),
        Index(
            "notification_outbox_grievance_created_idx",
            "grievance_id",
            desc("created_at"),
            "id",
        ),
        {"schema": "app"},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    event_id: Mapped[str] = mapped_column(Text, nullable=False)
    action_key: Mapped[str] = mapped_column(Text, nullable=False)
    grievance_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.grievances.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="notification_outbox_grievance_id_fkey",
        ),
        nullable=True,
    )
    source_event_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.grievance_events.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="notification_outbox_source_event_id_fkey",
        ),
        nullable=True,
    )
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    recipient_alias: Mapped[str] = mapped_column(Text, nullable=False)
    preferred_language: Mapped[str] = mapped_column(Text, nullable=False)
    template: Mapped[str] = mapped_column(Text, nullable=False)
    trace_id: Mapped[str] = mapped_column(Text, nullable=False)
    is_sensitive_masked: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class NotificationDelivery(Base):
    """Independent per-channel delivery state machine backed by PostgreSQL locks & leases."""

    __tablename__ = "notification_deliveries"
    __table_args__ = (
        UniqueConstraint("delivery_id", name="notification_deliveries_delivery_id_key"),
        UniqueConstraint("outbox_id", "channel", name="notification_deliveries_outbox_channel_key"),
        CheckConstraint(
            "channel IN ('email', 'sms', 'whatsapp')",
            name="notification_deliveries_channel_check",
        ),
        CheckConstraint(
            "status IN ('PENDING', 'PROCESSING', 'AWAITING_CALLBACK', 'RETRY_PENDING', 'DELIVERED', 'FAILED', 'RECONCILIATION_REQUIRED', 'DEAD_LETTER')",
            name="notification_deliveries_status_check",
        ),
        Index(
            "notification_deliveries_due_dispatch_idx",
            "next_attempt_at",
            "created_at",
            "id",
            postgresql_where=text("status IN ('PENDING', 'RETRY_PENDING')"),
        ),
        Index(
            "notification_deliveries_expired_lease_idx",
            "lease_expires_at",
            "id",
            postgresql_where=text("status = 'PROCESSING'"),
        ),
        Index(
            "notification_deliveries_awaiting_cb_idx",
            "last_attempt_at",
            "id",
            postgresql_where=text("status IN ('AWAITING_CALLBACK', 'RECONCILIATION_REQUIRED')"),
        ),
        Index("notification_deliveries_outbox_idx", "outbox_id", "channel"),
        {"schema": "app"},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    delivery_id: Mapped[str] = mapped_column(Text, nullable=False)
    outbox_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.notification_outbox.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="notification_deliveries_outbox_id_fkey",
        ),
        nullable=False,
    )
    channel: Mapped[str] = mapped_column(Text, nullable=False)
    canonical_payload: Mapped[str] = mapped_column(Text, nullable=False)
    payload_hash: Mapped[str] = mapped_column(Text, nullable=False)

    def __repr__(self) -> str:
        return (
            f"NotificationDelivery(delivery_id={self.delivery_id!r}, "
            f"channel={self.channel!r}, status={self.status!r})"
        )
    status: Mapped[str] = mapped_column(
        Text, nullable=False, default="PENDING", server_default=text("'PENDING'")
    )
    attempt_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    max_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=5, server_default=text("5")
    )
    next_attempt_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_attempt_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    lease_owner: Mapped[str | None] = mapped_column(Text, nullable=True)
    lease_expires_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    delivered_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_error_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class NotificationDeliveryAttempt(Base):
    """Immutable per-attempt dispatch audit record without bodies or secrets."""

    __tablename__ = "notification_delivery_attempts"
    __table_args__ = (
        UniqueConstraint("delivery_id", "attempt_number", name="notification_delivery_attempts_seq_key"),
        Index(
            "notification_delivery_attempts_delivery_idx",
            "delivery_id",
            desc("attempt_number"),
        ),
        {"schema": "app"},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    delivery_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey(
            "app.notification_deliveries.delivery_id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="notification_delivery_attempts_delivery_fkey",
        ),
        nullable=False,
    )
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    started_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    completed_at: Mapped[datetime.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    result_status: Mapped[str] = mapped_column(Text, nullable=False)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    callback_received_at: Mapped[datetime.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class NotificationCallbackReceipt(Base):
    """Replay-safe record of authenticated n8n callbacks (never stores raw signatures)."""

    __tablename__ = "notification_callback_receipts"
    __table_args__ = (
        UniqueConstraint("receipt_fingerprint", name="notification_callback_receipts_fingerprint_key"),
        Index(
            "notification_callback_receipts_delivery_idx",
            "delivery_id",
            desc("received_at"),
        ),
        {"schema": "app"},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    delivery_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey(
            "app.notification_deliveries.delivery_id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="notification_callback_receipts_delivery_fkey",
        ),
        nullable=False,
    )
    receipt_fingerprint: Mapped[str] = mapped_column(Text, nullable=False)
    reported_status: Mapped[str] = mapped_column(Text, nullable=False)
    callback_timestamp: Mapped[int] = mapped_column(BigInteger, nullable=False)
    replay_flag: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    processing_outcome: Mapped[str] = mapped_column(Text, nullable=False)
    received_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class SlaAlertClaim(Base):
    """Atomic deterministic SLA threshold claim linked to its transactional outbox intent."""

    __tablename__ = "sla_alert_claims"
    __table_args__ = (
        UniqueConstraint("grievance_id", "deadline_at", "threshold", name="sla_alert_claims_unique_key"),
        Index("sla_alert_claims_outbox_idx", "outbox_id"),
        {"schema": "app"},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    grievance_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.grievances.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="sla_alert_claims_grievance_fkey",
        ),
        nullable=False,
    )
    deadline_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    threshold: Mapped[str] = mapped_column(Text, nullable=False)
    outbox_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.notification_outbox.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="sla_alert_claims_outbox_fkey",
        ),
        nullable=False,
    )
    claimed_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
