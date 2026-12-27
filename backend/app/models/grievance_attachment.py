from __future__ import annotations

import datetime
import uuid

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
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


class GrievanceAttachment(Base):
    """Metadata and upload lifecycle state for private grievance image evidence."""

    __tablename__ = "grievance_attachments"
    __table_args__ = (
        UniqueConstraint("id", "grievance_id", name="grievance_attachments_id_grievance_key"),
        UniqueConstraint("storage_object_key", name="grievance_attachments_storage_object_key_key"),
        UniqueConstraint(
            "thumbnail_object_key",
            name="grievance_attachments_thumbnail_object_key_key",
        ),
        CheckConstraint(
            "evidence_type IN ('CITIZEN_INITIAL', 'CITIZEN_ADDITIONAL', 'OFFICER_RESOLUTION', 'CITIZEN_DISPUTE', 'CITIZEN_REOPEN')",
            name="grievance_attachments_evidence_type_check",
        ),
        CheckConstraint(
            "storage_object_key <> thumbnail_object_key",
            name="grievance_attachments_distinct_keys_check",
        ),
        CheckConstraint(
            "source_mime_type IN ('image/jpeg', 'image/png', 'image/webp')",
            name="grievance_attachments_source_mime_check",
        ),
        CheckConstraint(
            "source_size_bytes > 0 AND source_size_bytes <= 20971520",
            name="grievance_attachments_source_size_check",
        ),
        CheckConstraint(
            "mime_type IN ('image/webp', 'image/jpeg', 'image/png')",
            name="grievance_attachments_mime_check",
        ),
        CheckConstraint(
            "file_size_bytes > 0 AND file_size_bytes <= 5242880",
            name="grievance_attachments_file_size_check",
        ),
        CheckConstraint(
            "thumbnail_size_bytes > 0 AND thumbnail_size_bytes <= 5242880",
            name="grievance_attachments_thumb_size_check",
        ),
        CheckConstraint(
            "width > 0 AND width <= 8192 AND height > 0 AND height <= 8192 "
            "AND thumbnail_width > 0 AND thumbnail_width <= 1024 "
            "AND thumbnail_height > 0 AND thumbnail_height <= 1024",
            name="grievance_attachments_dimensions_check",
        ),
        CheckConstraint(
            "upload_status IN ('PENDING', 'READY', 'LINKED', 'FAILED', 'DELETE_PENDING', 'DELETED', 'EXPIRED')",
            name="grievance_attachments_status_check",
        ),
        CheckConstraint("version >= 1", name="grievance_attachments_version_check"),
        Index(
            "grievance_attachments_grievance_list_idx",
            "grievance_id",
            "evidence_type",
            desc("created_at"),
            "id",
        ),
        Index(
            "grievance_attachments_status_idx",
            "upload_status",
            desc("created_at"),
            "id",
        ),
        Index(
            "grievance_attachments_assignment_idx",
            "assignment_id",
            "upload_status",
            "id",
            postgresql_where=text("assignment_id IS NOT NULL"),
            sqlite_where=text("assignment_id IS NOT NULL"),
        ),
        Index(
            "grievance_attachments_resolution_idx",
            "resolution_id",
            "evidence_type",
            "id",
            postgresql_where=text("resolution_id IS NOT NULL"),
            sqlite_where=text("resolution_id IS NOT NULL"),
        ),
        Index(
            "grievance_attachments_feedback_idx",
            "feedback_id",
            "id",
            postgresql_where=text("feedback_id IS NOT NULL"),
            sqlite_where=text("feedback_id IS NOT NULL"),
        ),
        Index(
            "grievance_attachments_reopening_idx",
            "reopening_id",
            "id",
            postgresql_where=text("reopening_id IS NOT NULL"),
            sqlite_where=text("reopening_id IS NOT NULL"),
        ),
        Index(
            "grievance_attachments_uploader_idx",
            "uploaded_by",
            desc("created_at"),
            "id",
        ),
        Index(
            "grievance_attachments_pending_cleanup_idx",
            "pending_expires_at",
            "id",
            postgresql_where=text("upload_status IN ('PENDING', 'FAILED', 'EXPIRED', 'DELETE_PENDING')"),
            sqlite_where=text("upload_status IN ('PENDING', 'FAILED', 'EXPIRED', 'DELETE_PENDING')"),
        ),
        Index(
            "grievance_attachments_ready_cleanup_idx",
            "finalized_at",
            "id",
            postgresql_where=text("upload_status = 'READY'"),
            sqlite_where=text("upload_status = 'READY'"),
        ),
        Index(
            "grievance_attachments_idempotency_uidx",
            "uploaded_by",
            "idempotency_key",
            unique=True,
            postgresql_where=text("idempotency_key IS NOT NULL"),
            sqlite_where=text("idempotency_key IS NOT NULL"),
        ),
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
        ForeignKey("app.grievances.id", ondelete="RESTRICT", onupdate="NO ACTION"),
        nullable=False,
    )
    uploaded_by: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("app.profiles.id", ondelete="RESTRICT", onupdate="NO ACTION"),
        nullable=False,
    )
    evidence_type: Mapped[str] = mapped_column(Text, nullable=False)
    assignment_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("app.grievance_assignments.id", ondelete="RESTRICT", onupdate="NO ACTION"),
        nullable=True,
    )
    resolution_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("app.grievance_resolutions.id", ondelete="RESTRICT", onupdate="NO ACTION"),
        nullable=True,
    )
    feedback_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("app.grievance_feedback.id", ondelete="RESTRICT", onupdate="NO ACTION"),
        nullable=True,
    )
    reopening_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("app.grievance_reopenings.id", ondelete="RESTRICT", onupdate="NO ACTION"),
        nullable=True,
    )
    storage_bucket: Mapped[str] = mapped_column(Text, nullable=False)
    storage_object_key: Mapped[str] = mapped_column(Text, nullable=False)
    thumbnail_object_key: Mapped[str] = mapped_column(Text, nullable=False)
    source_mime_type: Mapped[str] = mapped_column(Text, nullable=False)
    source_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    source_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    mime_type: Mapped[str] = mapped_column(Text, nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    thumbnail_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    width: Mapped[int] = mapped_column(Integer, nullable=False)
    height: Mapped[int] = mapped_column(Integer, nullable=False)
    thumbnail_width: Mapped[int] = mapped_column(Integer, nullable=False)
    thumbnail_height: Mapped[int] = mapped_column(Integer, nullable=False)
    content_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    thumbnail_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    caption: Mapped[str | None] = mapped_column(Text, nullable=True)
    upload_status: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="PENDING",
        server_default=text("'PENDING'"),
    )
    idempotency_key: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    request_fingerprint: Mapped[str] = mapped_column(Text, nullable=False)
    failure_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    storage_object_written: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    thumbnail_object_written: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    upload_attempt_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        nullable=True,
    )
    processing_lease_expires_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    pending_expires_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    finalized_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    deleted_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    deleted_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("app.profiles.id", ondelete="RESTRICT", onupdate="NO ACTION"),
        nullable=True,
    )
    version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default=text("1"),
    )

    def __repr__(self) -> str:
        return (
            f"GrievanceAttachment(id={self.id!r}, grievance_id={self.grievance_id!r}, "
            f"evidence_type={self.evidence_type!r}, upload_status={self.upload_status!r})"
        )

    __str__ = __repr__


class GrievanceAttachmentAudit(Base):
    """Append-only security and lifecycle audit log for grievance evidence attachments."""

    __tablename__ = "grievance_attachment_audit"
    __table_args__ = (
        ForeignKeyConstraint(
            ["attachment_id", "grievance_id"],
            ["app.grievance_attachments.id", "app.grievance_attachments.grievance_id"],
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievance_attachment_audit_attachment_grievance_fkey",
        ),
        CheckConstraint(
            "event_type IN ('UPLOAD_RESERVED', 'UPLOAD_COMPLETED', 'UPLOAD_FAILED', "
            "'EVIDENCE_LINKED', 'EVIDENCE_DELETED', 'ACCESS_AUTHORIZED', "
            "'ACCESS_DENIED', 'SIGNED_ACCESS_ISSUED', 'CLEANUP_COMPLETED')",
            name="grievance_attachment_audit_event_type_check",
        ),
        CheckConstraint(
            "actor_role IN ('CITIZEN', 'OFFICER', 'SUPERVISOR', 'ADMIN', 'SYSTEM', 'ANONYMOUS')",
            name="grievance_attachment_audit_actor_role_check",
        ),
        CheckConstraint(
            "variant IS NULL OR variant IN ('thumbnail', 'full')",
            name="grievance_attachment_audit_variant_check",
        ),
        Index(
            "grievance_attachment_audit_att_chronology_idx",
            "attachment_id",
            desc("occurred_at"),
            "id",
        ),
        Index(
            "grievance_attachment_audit_grv_chronology_idx",
            "grievance_id",
            desc("occurred_at"),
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
    attachment_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("app.grievance_attachments.id", ondelete="RESTRICT", onupdate="NO ACTION"),
        nullable=False,
    )
    grievance_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("app.grievances.id", ondelete="RESTRICT", onupdate="NO ACTION"),
        nullable=False,
    )
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("app.profiles.id", ondelete="RESTRICT", onupdate="NO ACTION"),
        nullable=True,
    )
    actor_role: Mapped[str] = mapped_column(Text, nullable=False)
    variant: Mapped[str | None] = mapped_column(Text, nullable=True)
    detail_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    occurred_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    def __repr__(self) -> str:
        return (
            f"GrievanceAttachmentAudit(id={self.id!r}, attachment_id={self.attachment_id!r}, "
            f"event_type={self.event_type!r}, actor_role={self.actor_role!r})"
        )

    __str__ = __repr__
