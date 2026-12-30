from __future__ import annotations

import datetime
from typing import TYPE_CHECKING
import uuid

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    desc,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..database.base import Base

if TYPE_CHECKING:
    from .department import Department
    from .department_membership import DepartmentMembership
    from .grievance import Grievance
    from .profile import Profile


class GrievanceAssignment(Base):
    """Officer assignment history and single active assignment state per grievance."""

    __tablename__ = "grievance_assignments"
    __table_args__ = (
        CheckConstraint(
            "officer_role_snapshot IN ('OFFICER')",
            name="grievance_assignments_officer_role_snapshot_check",
        ),
        CheckConstraint(
            "assigned_by_role_snapshot IN ('SUPERVISOR', 'ADMIN')",
            name="grievance_assignments_assigned_by_role_snapshot_check",
        ),
        CheckConstraint(
            "("
            "assigned_by_role_snapshot = 'SUPERVISOR' "
            "AND assigned_by_membership_id IS NOT NULL "
            "AND assigned_by_admin_user_id IS NULL"
            ") OR ("
            "assigned_by_role_snapshot = 'ADMIN' "
            "AND assigned_by_membership_id IS NULL "
            "AND assigned_by_admin_user_id IS NOT NULL"
            ")",
            name="grievance_assignments_actor_attribution_check",
        ),
        CheckConstraint(
            "assigned_by_membership_id IS NULL OR officer_membership_id <> assigned_by_membership_id",
            name="grievance_assignments_distinct_memberships_check",
        ),
        CheckConstraint(
            "assignment_reason IS NULL OR (length(trim(assignment_reason)) BETWEEN 1 AND 500 AND assignment_reason = trim(assignment_reason))",
            name="grievance_assignments_reason_check",
        ),
        CheckConstraint(
            "end_reason IS NULL OR (length(trim(end_reason)) BETWEEN 1 AND 500 AND end_reason = trim(end_reason))",
            name="grievance_assignments_end_reason_check",
        ),
        CheckConstraint(
            "("
            "is_active = 1 AND ended_at IS NULL AND ended_by_membership_id IS NULL "
            "AND ended_by_admin_user_id IS NULL AND end_reason IS NULL"
            ") OR ("
            "is_active = 0 AND ended_at IS NOT NULL AND ended_at >= assigned_at "
            "AND ((ended_by_membership_id IS NOT NULL AND ended_by_admin_user_id IS NULL) "
            "OR (ended_by_membership_id IS NULL AND ended_by_admin_user_id IS NOT NULL)) "
            "AND end_reason IS NOT NULL"
            ")",
            name="grievance_assignments_lifecycle_consistency_check",
        ),
        Index(
            "grievance_assignments_one_active_per_grievance_idx",
            "grievance_id",
            unique=True,
            postgresql_where=text("is_active IS TRUE"),
            sqlite_where=text("is_active = 1"),
        ),
        Index(
            "grievance_assignments_officer_active_idx",
            "officer_membership_id",
            desc("assigned_at"),
            desc("id"),
            postgresql_where=text("is_active IS TRUE"),
            sqlite_where=text("is_active = 1"),
        ),
        Index(
            "grievance_assignments_grievance_history_idx",
            "grievance_id",
            "assigned_at",
            "id",
        ),
        Index(
            "grievance_assignments_department_active_idx",
            "department_id",
            desc("assigned_at"),
            desc("id"),
            postgresql_where=text("is_active IS TRUE"),
            sqlite_where=text("is_active = 1"),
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
        ForeignKey(
            "app.grievances.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievance_assignments_grievance_id_fkey",
        ),
        nullable=False,
    )
    department_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey(
            "app.department_directory.department_id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievance_assignments_department_id_fkey",
        ),
        nullable=False,
    )
    officer_membership_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.department_memberships.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievance_assignments_officer_membership_id_fkey",
        ),
        nullable=False,
    )
    assigned_by_membership_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.department_memberships.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievance_assignments_assigned_by_membership_id_fkey",
        ),
        nullable=True,
    )
    assigned_by_admin_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.profiles.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievance_assignments_assigned_by_admin_user_id_fkey",
        ),
        nullable=True,
        deferred=True,
    )
    officer_role_snapshot: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="OFFICER",
        server_default=text("'OFFICER'"),
    )
    assigned_by_role_snapshot: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="SUPERVISOR",
        server_default=text("'SUPERVISOR'"),
    )
    assigned_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    assignment_reason: Mapped[str | None] = mapped_column(
        String(500),
        nullable=True,
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("true"),
    )
    ended_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    ended_by_membership_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.department_memberships.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievance_assignments_ended_by_membership_id_fkey",
        ),
        nullable=True,
    )
    ended_by_admin_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.profiles.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievance_assignments_ended_by_admin_user_id_fkey",
        ),
        nullable=True,
        deferred=True,
    )
    end_reason: Mapped[str | None] = mapped_column(
        String(500),
        nullable=True,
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

    grievance: Mapped["Grievance"] = relationship(lazy="raise")
    department: Mapped["Department"] = relationship(lazy="raise")
    officer_membership: Mapped["DepartmentMembership"] = relationship(
        foreign_keys=[officer_membership_id],
        lazy="raise",
    )
    assigned_by_membership: Mapped["DepartmentMembership | None"] = relationship(
        foreign_keys=[assigned_by_membership_id],
        lazy="raise",
    )
    ended_by_membership: Mapped["DepartmentMembership | None"] = relationship(
        foreign_keys=[ended_by_membership_id],
        lazy="raise",
    )

    def __repr__(self) -> str:
        return (
            f"GrievanceAssignment(id={self.id!r}, grievance_id={self.grievance_id!r}, "
            f"department_id={self.department_id!r}, is_active={self.is_active!r})"
        )

    __str__ = __repr__


class GrievanceResolution(Base):
    """Formal officer resolution summary linked to an assignment cycle."""

    __tablename__ = "grievance_resolutions"
    __table_args__ = (
        UniqueConstraint(
            "assignment_id",
            name="grievance_resolutions_assignment_key",
        ),
        UniqueConstraint(
            "grievance_id",
            "resolution_cycle",
            name="grievance_resolutions_grievance_cycle_key",
        ),
        CheckConstraint(
            "resolution_cycle >= 1",
            name="grievance_resolutions_cycle_check",
        ),
        CheckConstraint(
            "length(trim(public_resolution_summary)) BETWEEN 20 AND 2000 "
            "AND public_resolution_summary = trim(public_resolution_summary)",
            name="grievance_resolutions_public_summary_check",
        ),
        CheckConstraint(
            "internal_resolution_notes IS NULL OR ("
            "length(trim(internal_resolution_notes)) BETWEEN 1 AND 2000 "
            "AND internal_resolution_notes = trim(internal_resolution_notes)"
            ")",
            name="grievance_resolutions_internal_notes_check",
        ),
        Index(
            "grievance_resolutions_grievance_resolved_idx",
            "grievance_id",
            desc("resolution_cycle"),
            desc("resolved_at"),
        ),
        Index(
            "grievance_resolutions_department_resolved_idx",
            "department_id",
            desc("resolved_at"),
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
        ForeignKey(
            "app.grievances.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievance_resolutions_grievance_id_fkey",
        ),
        nullable=False,
    )
    assignment_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.grievance_assignments.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievance_resolutions_assignment_id_fkey",
        ),
        nullable=False,
    )
    resolved_by_membership_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.department_memberships.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievance_resolutions_resolved_by_membership_id_fkey",
        ),
        nullable=False,
    )
    department_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey(
            "app.department_directory.department_id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievance_resolutions_department_id_fkey",
        ),
        nullable=False,
    )
    resolution_cycle: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default=text("1"),
    )
    public_resolution_summary: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )
    internal_resolution_notes: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )
    resolved_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    grievance: Mapped["Grievance"] = relationship(lazy="raise")
    assignment: Mapped["GrievanceAssignment"] = relationship(lazy="raise")
    resolved_by_membership: Mapped["DepartmentMembership"] = relationship(lazy="raise")
    department: Mapped["Department"] = relationship(lazy="raise")

    def __repr__(self) -> str:
        return (
            f"GrievanceResolution(id={self.id!r}, grievance_id={self.grievance_id!r}, "
            f"resolution_cycle={self.resolution_cycle!r}, department_id={self.department_id!r})"
        )

    __str__ = __repr__


class GrievanceWorkflowAudit(Base):
    """Append-only internal workflow transition audit log."""

    __tablename__ = "grievance_workflow_audit"
    __table_args__ = (
        CheckConstraint(
            "action_type IN ('ASSIGN', 'REASSIGN', 'START_WORK', 'RESOLVE')",
            name="grievance_workflow_audit_action_type_check",
        ),
        CheckConstraint(
            "previous_status IN ('SUBMITTED', 'ASSIGNED', 'IN_PROGRESS', 'RESOLVED', 'CLOSED', 'REOPENED')",
            name="grievance_workflow_audit_previous_status_check",
        ),
        CheckConstraint(
            "new_status IN ('SUBMITTED', 'ASSIGNED', 'IN_PROGRESS', 'RESOLVED', 'CLOSED', 'REOPENED')",
            name="grievance_workflow_audit_new_status_check",
        ),
        CheckConstraint(
            "actor_role_snapshot IN ('OFFICER', 'SUPERVISOR', 'ADMIN')",
            name="grievance_workflow_audit_actor_role_check",
        ),
        CheckConstraint(
            "("
            "actor_role_snapshot IN ('OFFICER', 'SUPERVISOR') "
            "AND actor_membership_id IS NOT NULL "
            "AND actor_admin_user_id IS NULL"
            ") OR ("
            "actor_role_snapshot = 'ADMIN' "
            "AND actor_membership_id IS NULL "
            "AND actor_admin_user_id IS NOT NULL"
            ")",
            name="grievance_workflow_audit_actor_attribution_check",
        ),
        CheckConstraint(
            "internal_reason IS NULL OR (length(trim(internal_reason)) BETWEEN 1 AND 500 AND internal_reason = trim(internal_reason))",
            name="grievance_workflow_audit_internal_reason_check",
        ),
        CheckConstraint(
            "grievance_version >= 2",
            name="grievance_workflow_audit_version_check",
        ),
        Index(
            "grievance_workflow_audit_grievance_idx",
            "grievance_id",
            "occurred_at",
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
    grievance_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.grievances.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievance_workflow_audit_grievance_id_fkey",
        ),
        nullable=False,
    )
    assignment_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.grievance_assignments.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievance_workflow_audit_assignment_id_fkey",
        ),
        nullable=True,
    )
    action_type: Mapped[str] = mapped_column(Text, nullable=False)
    previous_status: Mapped[str] = mapped_column(Text, nullable=False)
    new_status: Mapped[str] = mapped_column(Text, nullable=False)
    actor_membership_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.department_memberships.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievance_workflow_audit_actor_membership_id_fkey",
        ),
        nullable=True,
    )
    actor_admin_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.profiles.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievance_workflow_audit_actor_admin_user_id_fkey",
        ),
        nullable=True,
        deferred=True,
    )
    actor_role_snapshot: Mapped[str] = mapped_column(Text, nullable=False)
    department_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey(
            "app.department_directory.department_id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievance_workflow_audit_department_id_fkey",
        ),
        nullable=False,
    )
    target_officer_membership_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.department_memberships.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievance_workflow_audit_target_officer_id_fkey",
        ),
        nullable=True,
    )
    internal_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    grievance_version: Mapped[int] = mapped_column(Integer, nullable=False)
    occurred_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    def __repr__(self) -> str:
        return (
            f"GrievanceWorkflowAudit(id={self.id!r}, grievance_id={self.grievance_id!r}, "
            f"action_type={self.action_type!r}, new_status={self.new_status!r})"
        )

    __str__ = __repr__


class GrievanceWorkflowRequest(Base):
    """Append-only idempotency tracking table for workflow mutation actions."""

    __tablename__ = "grievance_workflow_requests"
    __table_args__ = (
        UniqueConstraint(
            "actor_user_id",
            "grievance_id",
            "action_type",
            "idempotency_key",
            name="grievance_workflow_requests_actor_action_key",
        ),
        CheckConstraint(
            "action_type IN ('ASSIGN', 'REASSIGN', 'START_WORK', 'RESOLVE')",
            name="grievance_workflow_requests_action_type_check",
        ),
        CheckConstraint(
            "length(request_fingerprint) = 64",
            name="grievance_workflow_requests_fingerprint_check",
        ),
        CheckConstraint(
            "resulting_version >= 2",
            name="grievance_workflow_requests_version_check",
        ),
        CheckConstraint(
            "result_status IN ('ASSIGNED', 'IN_PROGRESS', 'RESOLVED')",
            name="grievance_workflow_requests_result_status_check",
        ),
        Index(
            "grievance_workflow_requests_lookup_idx",
            "actor_user_id",
            "grievance_id",
            "action_type",
            desc("created_at"),
        ),
        {"schema": "app"},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    actor_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.profiles.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievance_workflow_requests_actor_user_id_fkey",
        ),
        nullable=False,
    )
    grievance_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "app.grievances.id",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
            name="grievance_workflow_requests_grievance_id_fkey",
        ),
        nullable=False,
    )
    action_type: Mapped[str] = mapped_column(Text, nullable=False)
    idempotency_key: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(Text, nullable=False)
    resulting_version: Mapped[int] = mapped_column(Integer, nullable=False)
    result_status: Mapped[str] = mapped_column(Text, nullable=False)
    result_reference: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    actor: Mapped["Profile"] = relationship(lazy="raise")

    def __repr__(self) -> str:
        return (
            f"GrievanceWorkflowRequest(id={self.id!r}, grievance_id={self.grievance_id!r}, "
            f"action_type={self.action_type!r}, resulting_version={self.resulting_version!r})"
        )

    __str__ = __repr__
