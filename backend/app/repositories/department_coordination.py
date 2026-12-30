"""Repository for Extension 03 departmental tasks, dependencies, transfers, and audit logs."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, inspect, select, text
from sqlalchemy.orm import Session

from ..models.department import Department
from ..models.department_coordination import (
    GrievanceDepartmentTask,
    TaskAuditEventRecord,
    TaskDependency,
    TaskPolicyReconciliation,
    TaskProgressEntry,
    TaskTransferHistory,
)
from ..models.department_membership import DepartmentMembership
from ..models.grievance import Grievance
from ..models.grievance_attachment import GrievanceAttachment
from ..models.grievance_workflow import GrievanceAssignment
from ..models.profile import Profile


@dataclass(frozen=True)
class ClosureGateSnapshot:
    grievance_id: UUID
    can_close: bool
    blocking_task_ids: tuple[UUID, ...]
    incomplete_required_count: int
    total_required_count: int
    reason: str


@dataclass(frozen=True)
class StaffActorRecord:
    user_id: UUID
    platform_role: str
    profile_active: bool
    department_id: str | None
    department_role: str | None
    membership_active: bool


@dataclass(frozen=True)
class ProgressEvidenceRecord:
    id: UUID
    grievance_id: UUID
    uploaded_by: UUID
    evidence_type: str
    upload_status: str
    storage_object_written: bool
    thumbnail_object_written: bool
    content_sha256: str
    created_at: datetime
    finalized_at: datetime | None
    deleted_at: datetime | None
    assignment_id: UUID | None
    assignment_department_id: str | None


class DepartmentTaskRepository:
    """Data-access layer for Migration 014 department coordination tables."""

    def __init__(self, session: Session) -> None:
        self._session = session

    @property
    def session(self) -> Session:
        return self._session

    def commit(self) -> None:
        self._session.commit()

    def rollback(self) -> None:
        self._session.rollback()

    def flush(self) -> None:
        self._session.flush()

    def add_and_flush(self, obj: Any) -> Any:
        self._session.add(obj)
        self._session.flush()
        return obj

    def tables_present(self) -> bool:
        """Return True only if Migration 014 tables exist on the bound database."""
        bind = self._session.get_bind()
        if bind is None:
            return False
        dialect = bind.dialect.name
        if dialect == "postgresql":
            reg = self._session.execute(
                text("SELECT pg_catalog.to_regclass('app.grievance_department_tasks')")
            ).scalar()
            return reg is not None
        insp = inspect(bind)
        return insp.has_table("grievance_department_tasks", schema="app")

    def get_grievance(self, grievance_id: UUID) -> Grievance | None:
        return (
            self._session.execute(
                select(Grievance).where(Grievance.id == grievance_id)
            )
            .scalars()
            .first()
        )

    def lock_grievance_for_update(self, grievance_id: UUID) -> Grievance | None:
        return (
            self._session.execute(
                select(Grievance)
                .where(Grievance.id == grievance_id)
                .with_for_update()
            )
            .scalars()
            .first()
        )

    def get_task(self, task_id: UUID) -> GrievanceDepartmentTask | None:
        return (
            self._session.execute(
                select(GrievanceDepartmentTask).where(GrievanceDepartmentTask.id == task_id)
            )
            .scalars()
            .first()
        )

    def lock_task_for_update(self, task_id: UUID) -> GrievanceDepartmentTask | None:
        return (
            self._session.execute(
                select(GrievanceDepartmentTask)
                .where(GrievanceDepartmentTask.id == task_id)
                .with_for_update()
            )
            .scalars()
            .first()
        )

    def lock_tasks_for_grievance(self, grievance_id: UUID) -> list[GrievanceDepartmentTask]:
        return list(
            self._session.execute(
                select(GrievanceDepartmentTask)
                .where(GrievanceDepartmentTask.grievance_id == grievance_id)
                .order_by(GrievanceDepartmentTask.id.asc())
                .with_for_update()
            )
            .scalars()
            .all()
        )

    def list_tasks_for_grievance(self, grievance_id: UUID) -> list[GrievanceDepartmentTask]:
        return list(
            self._session.execute(
                select(GrievanceDepartmentTask)
                .where(GrievanceDepartmentTask.grievance_id == grievance_id)
                .order_by(
                    GrievanceDepartmentTask.created_at.asc(),
                    GrievanceDepartmentTask.id.asc(),
                )
            )
            .scalars()
            .all()
        )

    def get_dependencies_map(self, task_ids: list[UUID]) -> dict[UUID, list[UUID]]:
        if not task_ids:
            return {}
        rows = self._session.execute(
            select(TaskDependency.task_id, TaskDependency.prerequisite_task_id)
            .where(TaskDependency.task_id.in_(task_ids))
            .order_by(TaskDependency.prerequisite_task_id.asc())
        ).all()
        deps: dict[UUID, list[UUID]] = {tid: [] for tid in task_ids}
        for tid, prereq_id in rows:
            deps.setdefault(tid, []).append(prereq_id)
        return deps

    def department_exists(self, department_id: str) -> bool:
        found = self._session.execute(
            select(Department.department_id).where(Department.department_id == department_id)
        ).scalar()
        return found is not None

    def get_active_staff_actor(
        self,
        user_id: UUID,
        department_id: str,
    ) -> StaffActorRecord | None:
        profile = (
            self._session.execute(select(Profile).where(Profile.id == user_id))
            .scalars()
            .first()
        )
        if profile is None:
            return None
        membership = (
            self._session.execute(
                select(DepartmentMembership).where(
                    DepartmentMembership.user_id == user_id,
                    DepartmentMembership.department_id == department_id,
                )
            )
            .scalars()
            .first()
        )
        return StaffActorRecord(
            user_id=profile.id,
            platform_role=profile.platform_role,
            profile_active=bool(profile.is_active),
            department_id=membership.department_id if membership is not None else None,
            department_role=membership.department_role if membership is not None else None,
            membership_active=bool(membership.is_active) if membership is not None else False,
        )

    def verify_evidence_attachment(
        self,
        grievance_id: UUID,
        attachment_id: UUID,
    ) -> bool:
        return self.get_evidence_attachment_sha256(grievance_id, attachment_id) is not None

    def get_evidence_attachment_sha256(
        self,
        grievance_id: UUID,
        attachment_id: UUID,
    ) -> str | None:
        return self._session.execute(
            select(GrievanceAttachment.content_sha256).where(
                GrievanceAttachment.id == attachment_id,
                GrievanceAttachment.grievance_id == grievance_id,
                GrievanceAttachment.upload_status.in_(("READY", "LINKED")),
            )
        ).scalar_one_or_none()

    def get_evidence_attachment_record(
        self,
        attachment_id: UUID,
    ) -> ProgressEvidenceRecord | None:
        row = self._session.execute(
            select(GrievanceAttachment, GrievanceAssignment.department_id)
            .outerjoin(
                GrievanceAssignment,
                GrievanceAttachment.assignment_id == GrievanceAssignment.id,
            )
            .where(GrievanceAttachment.id == attachment_id)
        ).first()
        if row is None:
            return None
        att, assignment_dept_id = row
        return ProgressEvidenceRecord(
            id=att.id,
            grievance_id=att.grievance_id,
            uploaded_by=att.uploaded_by,
            evidence_type=str(att.evidence_type),
            upload_status=str(att.upload_status),
            storage_object_written=bool(att.storage_object_written),
            thumbnail_object_written=bool(att.thumbnail_object_written),
            content_sha256=str(att.content_sha256),
            created_at=att.created_at,
            finalized_at=att.finalized_at,
            deleted_at=att.deleted_at,
            assignment_id=att.assignment_id,
            assignment_department_id=str(assignment_dept_id) if assignment_dept_id else None,
        )

    def list_progress_evidence_ids(self, task_id: UUID) -> set[UUID]:
        transfer_rows = self._session.execute(
            select(TaskTransferHistory.progress_evidence_attachment_id).where(
                TaskTransferHistory.task_id == task_id,
                TaskTransferHistory.progress_evidence_attachment_id.is_not(None),
                TaskTransferHistory.blocked.is_(False),
            )
        ).scalars().all()
        progress_rows = self._session.execute(
            select(TaskProgressEntry.evidence_attachment_id).where(
                TaskProgressEntry.task_id == task_id,
                TaskProgressEntry.evidence_attachment_id.is_not(None),
            )
        ).scalars().all()
        return set(transfer_rows) | set(progress_rows)

    def list_used_evidence_sha256s(self, task_id: UUID) -> set[str]:
        used_ids = self.list_progress_evidence_ids(task_id)
        if not used_ids:
            return set()
        rows = self._session.execute(
            select(GrievanceAttachment.content_sha256).where(
                GrievanceAttachment.id.in_(tuple(used_ids))
            )
        ).scalars().all()
        return {str(r) for r in rows if r}

    def list_grievance_progress_evidence_ids(self, grievance_id: UUID) -> set[UUID]:
        transfer_rows = self._session.execute(
            select(TaskTransferHistory.progress_evidence_attachment_id).where(
                TaskTransferHistory.grievance_id == grievance_id,
                TaskTransferHistory.progress_evidence_attachment_id.is_not(None),
                TaskTransferHistory.blocked.is_(False),
            )
        ).scalars().all()
        progress_rows = self._session.execute(
            select(TaskProgressEntry.evidence_attachment_id).where(
                TaskProgressEntry.grievance_id == grievance_id,
                TaskProgressEntry.evidence_attachment_id.is_not(None),
            )
        ).scalars().all()
        return set(transfer_rows) | set(progress_rows)

    def list_grievance_used_evidence_sha256s(self, grievance_id: UUID) -> set[str]:
        used_ids = self.list_grievance_progress_evidence_ids(grievance_id)
        if not used_ids:
            return set()
        rows = self._session.execute(
            select(GrievanceAttachment.content_sha256).where(
                GrievanceAttachment.id.in_(tuple(used_ids))
            )
        ).scalars().all()
        return {str(r) for r in rows if r}

    def list_progress_summaries(self, task_id: UUID) -> list[str]:
        return list(
            self._session.execute(
                select(TaskProgressEntry.summary_redacted).where(
                    TaskProgressEntry.task_id == task_id
                )
            )
            .scalars()
            .all()
        )

    def find_active_supervisor_for_department(
        self,
        department_id: str,
    ) -> StaffActorRecord | None:
        row = self._session.execute(
            select(Profile, DepartmentMembership)
            .join(DepartmentMembership, DepartmentMembership.user_id == Profile.id)
            .where(
                Profile.is_active.is_(True),
                Profile.platform_role == "STAFF",
                DepartmentMembership.department_id == department_id,
                DepartmentMembership.department_role == "SUPERVISOR",
                DepartmentMembership.is_active.is_(True),
            )
            .order_by(Profile.id.asc())
            .limit(1)
        ).first()
        if row is None:
            return None
        profile, membership = row
        return StaffActorRecord(
            user_id=profile.id,
            platform_role=profile.platform_role,
            profile_active=True,
            department_id=membership.department_id,
            department_role=membership.department_role,
            membership_active=True,
        )

    def get_next_transfer_sequence(self, task_id: UUID) -> int:
        current = self._session.execute(
            select(func.coalesce(func.max(TaskTransferHistory.sequence_no), 0)).where(
                TaskTransferHistory.task_id == task_id
            )
        ).scalar_one()
        return int(current) + 1

    def list_transfer_history(self, task_id: UUID) -> list[TaskTransferHistory]:
        return list(
            self._session.execute(
                select(TaskTransferHistory)
                .where(TaskTransferHistory.task_id == task_id)
                .order_by(TaskTransferHistory.sequence_no.asc())
            )
            .scalars()
            .all()
        )

    def list_audit_events(
        self,
        *,
        grievance_id: UUID | None = None,
        task_id: UUID | None = None,
    ) -> list[TaskAuditEventRecord]:
        stmt = select(TaskAuditEventRecord)
        if grievance_id is not None:
            stmt = stmt.where(TaskAuditEventRecord.grievance_id == grievance_id)
        if task_id is not None:
            stmt = stmt.where(TaskAuditEventRecord.task_id == task_id)
        stmt = stmt.order_by(
            TaskAuditEventRecord.occurred_at.asc(),
            TaskAuditEventRecord.id.asc(),
        )
        return list(self._session.execute(stmt).scalars().all())

    def get_reconciliation(self, event_id: UUID) -> TaskPolicyReconciliation | None:
        return (
            self._session.execute(
                select(TaskPolicyReconciliation).where(
                    TaskPolicyReconciliation.event_id == event_id
                )
            )
            .scalars()
            .first()
        )

    def add_progress_entry(self, entry: TaskProgressEntry) -> TaskProgressEntry:
        return self.add_and_flush(entry)

    def evaluate_closure_gate(self, grievance_id: UUID) -> ClosureGateSnapshot:
        """Return can_close=True for legacy 0-task grievances and only when all required tasks complete."""
        tasks = self.list_tasks_for_grievance(grievance_id)
        if not tasks:
            return ClosureGateSnapshot(
                grievance_id=grievance_id,
                can_close=True,
                blocking_task_ids=(),
                incomplete_required_count=0,
                total_required_count=0,
                reason="No linked departmental tasks blocking closure.",
            )
        required = [t for t in tasks if t.is_required]
        blocking = tuple(t.id for t in required if t.status != "COMPLETED")
        if blocking:
            return ClosureGateSnapshot(
                grievance_id=grievance_id,
                can_close=False,
                blocking_task_ids=blocking,
                incomplete_required_count=len(blocking),
                total_required_count=len(required),
                reason=(
                    f"Grievance must remain open until {len(blocking)} required "
                    f"departmental task(s) are completed."
                ),
            )
        return ClosureGateSnapshot(
            grievance_id=grievance_id,
            can_close=True,
            blocking_task_ids=(),
            incomplete_required_count=0,
            total_required_count=len(required),
            reason="All required departmental tasks are completed.",
        )
