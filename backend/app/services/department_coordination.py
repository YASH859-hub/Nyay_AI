"""Persistent PostgreSQL-backed application service for Extension 03."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from ..core.config import Settings, get_settings
from ..intelligence.orchestration.redaction import redact_text, sanitize_trace_metadata
from ..models.department_coordination import (
    GrievanceDepartmentTask,
    TaskAuditEventRecord,
    TaskDependency,
    TaskProgressEntry,
    TaskTransferHistory,
)
from ..policies.live import LivePolicyResolverPort
from ..repositories.department_coordination import (
    DepartmentTaskRepository,
    StaffActorRecord,
)
from ..schemas.auth import AuthenticatedUserContext
from ..schemas.department_coordination import (
    DepartmentTaskCreateRequest,
    DepartmentTaskResponse,
    GrievanceClosureGateResponse,
    TaskAuditEventItem,
    TaskAuditEventListResponse,
    TaskBoardResponse,
    TaskCompleteRequest,
    TaskCompleteResponse,
    TaskDependencyAddRequest,
    TaskProgressCreateRequest,
    TaskSeniorReassignRequest,
    TaskTransferHistoryItem,
    TaskTransferHistoryListResponse,
    TaskTransferRequest,
    TaskTransferResponse,
)
from ..schemas.identity import DepartmentRole, PlatformRole
from .authorization import AuthorizationError, AuthorizationService
from .exceptions import (
    GrievanceNotFoundError,
    GrievanceUnavailableError,
    InvalidStatusTransitionError,
    ResourceNotFoundError,
    ServiceValidationError,
)
from .grievance_policy import Clock, ensure_utc, utc_now
from .notification_outbox import NotificationOutboxService


_NON_ALNUM_RE = re.compile(r"[^a-z0-9\u0900-\u097f]+")
_CITIZEN_EVIDENCE_TYPES: frozenset[str] = frozenset(
    {
        "CITIZEN_INITIAL",
        "CITIZEN_ADDITIONAL",
        "CITIZEN_DISPUTE",
        "CITIZEN_REOPEN",
    }
)
_DEPARTMENTAL_PROGRESS_EVIDENCE_TYPES: frozenset[str] = frozenset(
    {
        "OFFICER_RESOLUTION",
    }
)
_TRIVIAL_PROGRESS_PHRASES: frozenset[str] = frozenset(
    {
        "please check again",
        "check again",
        "recheck",
        "rechecking",
        "checking",
        "forwarded",
        "forwarding",
        "same as before",
        "no change",
        "no update",
        "pending",
        "under review",
        "see previous note",
        "not ours",
        "not our department",
        "wrong department",
    }
)


def _normalize_progress_text(value: str) -> str:
    return _NON_ALNUM_RE.sub(" ", (value or "").casefold()).strip()


def _is_trivial_progress_note(normalized: str) -> bool:
    if len(normalized) < 12:
        return True
    if normalized in _TRIVIAL_PROGRESS_PHRASES:
        return True
    return any(normalized.startswith(p) and len(normalized) <= len(p) + 8 for p in _TRIVIAL_PROGRESS_PHRASES)


def _redact(text: str, max_len: int = 240) -> str:
    return redact_text(str(text)).strip()[:max_len]


def _has_cycle(adj: dict[UUID, set[UUID]], start_node: UUID) -> bool:
    visiting: set[UUID] = set()
    visited: set[UUID] = set()

    def dfs(node: UUID) -> bool:
        if node in visiting:
            return True
        if node in visited:
            return False
        visiting.add(node)
        for dep in adj.get(node, ()):
            if dfs(dep):
                return True
        visiting.remove(node)
        visited.add(node)
        return False

    return dfs(start_node)


def _progress_fingerprint(
    progress_count: int,
    evidence_attachment_id: UUID | None,
) -> str:
    raw = f"{progress_count}|{evidence_attachment_id or ''}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _current_transfer_boundary(
    task: GrievanceDepartmentTask,
    history: Sequence[TaskTransferHistory],
) -> datetime:
    """Derive the immutable assignment/transfer boundary for the task's current leg.

    Uses immutable ``task.created_at`` and accepted ``TRANSFER`` / ``SENIOR_REASSIGNMENT``
    history entries only — never mutable ``task.updated_at``.
    """
    boundary = ensure_utc(task.created_at)
    for entry in history:
        if entry.entry_type in {"TRANSFER", "SENIOR_REASSIGNMENT"} and not entry.blocked:
            occ = ensure_utc(entry.occurred_at)
            if occ > boundary:
                boundary = occ
    return boundary


class DepartmentCoordinationService:
    """Transactional, DB-authorized, append-only service for Extension 03."""

    def __init__(
        self,
        session: Session,
        *,
        policy_resolver: LivePolicyResolverPort | None = None,
        settings: Settings | None = None,
        clock: Clock = utc_now,
    ) -> None:
        self._repo = DepartmentTaskRepository(session)
        self._policy = policy_resolver
        self._settings = settings or get_settings()
        self._clock = clock

    def _require_tables(self) -> None:
        if not self._repo.tables_present():
            raise GrievanceUnavailableError(
                "Department coordination schema (Migration 014) is not installed."
            )

    def _validate_departmental_progress_evidence(
        self,
        task: GrievanceDepartmentTask,
        attachment_id: UUID,
        transfer_history: Sequence[TaskTransferHistory],
    ) -> str:
        """Authoritatively validate departmental evidence for meaningful task progress.

        Used identically by ``record_progress()`` and ``transfer_task()``. Rejects
        citizen-originated evidence, cross-grievance/cross-department attachments,
        deleted/unfinalized uploads, attachments predating the immutable transfer
        boundary, and reused attachment IDs or content SHA-256 digests.
        """
        ev = self._repo.get_evidence_attachment_record(attachment_id)
        if ev is None:
            raise ServiceValidationError(
                "Referenced evidence attachment was not found."
            )
        if ev.grievance_id != task.grievance_id:
            raise ServiceValidationError(
                "Evidence attachment does not belong to this grievance."
            )
        if ev.evidence_type in _CITIZEN_EVIDENCE_TYPES:
            raise ServiceValidationError(
                f"Citizen evidence ({ev.evidence_type}) cannot be used as independent proof of departmental task progress."
            )
        if ev.evidence_type not in _DEPARTMENTAL_PROGRESS_EVIDENCE_TYPES:
            raise ServiceValidationError(
                f"Evidence type {ev.evidence_type!r} cannot qualify as departmental task progress."
            )
        if (
            ev.deleted_at is not None
            or ev.upload_status not in {"READY", "LINKED"}
            or not ev.storage_object_written
            or not ev.thumbnail_object_written
            or ev.finalized_at is None
        ):
            raise ServiceValidationError(
                "Evidence attachment must be stored, finalized, not deleted, and in READY/LINKED state."
            )

        uploader = self._repo.get_active_staff_actor(ev.uploaded_by, task.department_id)
        uploader_authorized = bool(
            uploader is not None
            and uploader.profile_active
            and (
                uploader.platform_role == PlatformRole.ADMIN.value
                or (
                    uploader.platform_role == PlatformRole.STAFF.value
                    and uploader.membership_active
                    and uploader.department_role
                    in {DepartmentRole.OFFICER.value, DepartmentRole.SUPERVISOR.value}
                )
            )
        )
        if not uploader_authorized:
            raise ServiceValidationError(
                "Evidence uploader does not have active authorized provenance for the task's current department."
            )
        if (
            ev.assignment_id is not None
            and ev.assignment_department_id != task.department_id
        ):
            raise ServiceValidationError(
                "Evidence attachment is tied to a different department assignment."
            )

        boundary = _current_transfer_boundary(task, transfer_history)
        if ensure_utc(ev.created_at) < boundary or ensure_utc(ev.finalized_at) < boundary:
            raise ServiceValidationError(
                "Evidence attachment predates the task's current assignment or transfer boundary."
            )

        used_ids = self._repo.list_grievance_progress_evidence_ids(task.grievance_id)
        used_shas = self._repo.list_grievance_used_evidence_sha256s(task.grievance_id)
        if ev.id in used_ids or ev.content_sha256 in used_shas:
            raise ServiceValidationError(
                "Evidence attachment or identical content hash has already been used as task progress."
            )
        return ev.content_sha256

    def _authorize_db_actor(
        self,
        current_user: AuthenticatedUserContext,
        department_id: str,
        *,
        allowed_dept_roles: frozenset[str],
    ) -> tuple[str, str]:
        """Verify caller in PostgreSQL and return (audit_actor_type, role_label)."""
        active = AuthorizationService.require_active(current_user)
        AuthorizationService.require_staff(active, allow_admin=True)
        db_actor: StaffActorRecord | None = self._repo.get_active_staff_actor(
            active.user_id,
            department_id,
        )
        if db_actor is None or not db_actor.profile_active:
            raise AuthorizationError("Authenticated account is inactive or missing.")
        if db_actor.platform_role == PlatformRole.ADMIN.value:
            return "ADMIN", "ADMIN"
        if (
            db_actor.platform_role != PlatformRole.STAFF.value
            or not db_actor.membership_active
            or db_actor.department_role not in allowed_dept_roles
        ):
            raise AuthorizationError("Insufficient department membership permissions.")
        actor_type = (
            "SUPERVISOR"
            if db_actor.department_role == DepartmentRole.SUPERVISOR.value
            else "STAFF"
        )
        return actor_type, db_actor.department_role or "OFFICER"

    def _authorize_read_grievance_tasks(
        self,
        current_user: AuthenticatedUserContext,
        grievance_id: UUID,
    ) -> None:
        active = AuthorizationService.require_active(current_user)
        AuthorizationService.require_staff(active, allow_admin=True)
        if active.platform_role == PlatformRole.ADMIN:
            return
        grievance = self._repo.get_grievance(grievance_id)
        if grievance is None:
            raise GrievanceNotFoundError("Grievance was not found.")
        tasks = self._repo.list_tasks_for_grievance(grievance_id)
        candidate_depts = (
            {grievance.department_id}
            | {t.department_id for t in tasks}
            | {t.responsible_department_id for t in tasks if t.responsible_department_id}
        )
        for dept in candidate_depts:
            db_actor = self._repo.get_active_staff_actor(active.user_id, dept)
            if (
                db_actor is not None
                and db_actor.profile_active
                and db_actor.platform_role == PlatformRole.STAFF.value
                and db_actor.membership_active
                and db_actor.department_role
                in {DepartmentRole.OFFICER.value, DepartmentRole.SUPERVISOR.value}
            ):
                return
        raise AuthorizationError("Insufficient department membership permissions.")

    def _record_audit(
        self,
        *,
        grievance_id: UUID,
        task_id: UUID,
        event_type: str,
        actor_type: str,
        actor_user_id: UUID | None,
        summary_redacted: str,
        metadata: dict[str, Any] | None = None,
        occurred_at: datetime,
    ) -> TaskAuditEventRecord:
        record = TaskAuditEventRecord(
            grievance_id=grievance_id,
            task_id=task_id,
            event_type=event_type,
            actor_type=actor_type,
            actor_user_id=actor_user_id,
            summary_redacted=_redact(summary_redacted, 500),
            metadata_json=sanitize_trace_metadata(metadata),
            occurred_at=ensure_utc(occurred_at),
        )
        return self._repo.add_and_flush(record)

    def _to_task_response(
        self,
        task: GrievanceDepartmentTask,
        prereq_ids: list[UUID],
    ) -> DepartmentTaskResponse:
        return DepartmentTaskResponse(
            id=task.id,
            task_key=task.task_key,
            grievance_id=task.grievance_id,
            title_redacted=task.title_redacted,
            department_id=task.department_id,
            owner_user_id=task.owner_user_id,
            owner_role=task.owner_role,
            deadline_at=ensure_utc(task.deadline_at),
            is_required=task.is_required,
            status=task.status,  # type: ignore[arg-type]
            transfers_locked=task.transfers_locked,
            responsible_owner_user_id=task.responsible_owner_user_id,
            responsible_owner_role=task.responsible_owner_role,
            responsible_department_id=task.responsible_department_id,
            human_intervention_required=task.human_intervention_required,
            progress_count=task.progress_count,
            transfer_leg_sequence=task.transfer_leg_sequence,
            version=task.version,
            prerequisite_task_ids=tuple(prereq_ids),
            created_at=ensure_utc(task.created_at),
            updated_at=ensure_utc(task.updated_at),
            completed_at=ensure_utc(task.completed_at) if task.completed_at is not None else None,
        )

    def _to_transfer_item(self, row: TaskTransferHistory) -> TaskTransferHistoryItem:
        return TaskTransferHistoryItem(
            id=row.id,
            task_id=row.task_id,
            grievance_id=row.grievance_id,
            sequence_no=row.sequence_no,
            transfer_leg=row.transfer_leg,
            entry_type=row.entry_type,  # type: ignore[arg-type]
            from_department_id=row.from_department_id,
            to_department_id=row.to_department_id,
            actor_role=row.actor_role,
            reason_redacted=row.reason_redacted,
            meaningful_progress_verified=row.meaningful_progress_verified,
            progress_evidence_attachment_id=row.progress_evidence_attachment_id,
            blocked=row.blocked,
            loop_detected=row.loop_detected,
            loop_path=tuple(row.loop_path_json) if row.loop_path_json else None,
            occurred_at=ensure_utc(row.occurred_at),
        )

    def _incomplete_prereq_ids(
        self,
        task_id: UUID,
        tasks_by_id: dict[UUID, GrievanceDepartmentTask],
        deps_map: dict[UUID, list[UUID]],
    ) -> list[UUID]:
        return [
            pid
            for pid in deps_map.get(task_id, [])
            if pid in tasks_by_id and tasks_by_id[pid].status != "COMPLETED"
        ]

    def _validate_target_owner(self, owner_user_id: UUID, department_id: str) -> str:
        actor = self._repo.get_active_staff_actor(owner_user_id, department_id)
        if actor is None or not actor.profile_active:
            raise ServiceValidationError("owner_user_id must refer to an active profile.")
        if actor.platform_role == PlatformRole.ADMIN.value:
            return "ADMIN"
        if actor.platform_role != PlatformRole.STAFF.value or not actor.membership_active:
            raise ServiceValidationError(
                "owner_user_id must hold an active membership in the target department."
            )
        return actor.department_role or "OFFICER"

    def get_task_board(
        self,
        current_user: AuthenticatedUserContext,
        grievance_id: UUID,
    ) -> TaskBoardResponse:
        self._require_tables()
        self._authorize_read_grievance_tasks(current_user, grievance_id)
        tasks = self._repo.list_tasks_for_grievance(grievance_id)
        deps_map = self._repo.get_dependencies_map([t.id for t in tasks])
        items = [self._to_task_response(t, deps_map.get(t.id, [])) for t in tasks]
        gate = self._repo.evaluate_closure_gate(grievance_id)
        return TaskBoardResponse(
            grievance_id=grievance_id,
            ready_tasks=tuple(i for i in items if i.status == "READY"),
            blocked_tasks=tuple(i for i in items if i.status == "BLOCKED"),
            in_progress_tasks=tuple(i for i in items if i.status == "IN_PROGRESS"),
            completed_tasks=tuple(i for i in items if i.status == "COMPLETED"),
            escalated_tasks=tuple(i for i in items if i.status == "ESCALATED_LOOP_BLOCKED"),
            closure_gate=GrievanceClosureGateResponse(
                grievance_id=gate.grievance_id,
                can_close=gate.can_close,
                blocking_task_ids=gate.blocking_task_ids,
                incomplete_required_count=gate.incomplete_required_count,
                total_required_count=gate.total_required_count,
                reason=gate.reason,
            ),
        )

    def create_task(
        self,
        current_user: AuthenticatedUserContext,
        grievance_id: UUID,
        payload: DepartmentTaskCreateRequest,
    ) -> DepartmentTaskResponse:
        self._require_tables()
        now = ensure_utc(self._clock())
        clean_dept = payload.department_id.strip()
        try:
            # FIX-04: Lock and validate parent grievance FIRST before authorizing task creation.
            active = AuthorizationService.require_active(current_user)
            AuthorizationService.require_staff(active, allow_admin=True)
            grievance = self._repo.lock_grievance_for_update(grievance_id)
            if grievance is None:
                raise GrievanceNotFoundError("Grievance was not found.")
            if grievance.status in {"CLOSED", "RESOLVED"}:
                raise InvalidStatusTransitionError(
                    f"Cannot attach new departmental tasks to a {grievance.status} grievance."
                )

            sibling_tasks = self._repo.lock_tasks_for_grievance(grievance_id)
            authorized_parent_depts = {grievance.department_id} | {
                t.department_id for t in sibling_tasks
            }
            # Caller must be ADMIN or an active SUPERVISOR in the primary grievance department
            # (or an already participating coordination department), never an unrelated department.
            actor_type: str | None = None
            role_label: str | None = None
            for candidate_dept in sorted(authorized_parent_depts):
                try:
                    actor_type, role_label = self._authorize_db_actor(
                        current_user,
                        candidate_dept,
                        allowed_dept_roles=frozenset({DepartmentRole.SUPERVISOR.value}),
                    )
                    break
                except AuthorizationError:
                    continue
            if actor_type is None or role_label is None:
                raise AuthorizationError(
                    "Only an authorized primary/participating department supervisor or admin may create linked tasks."
                )

            if not self._repo.department_exists(clean_dept):
                raise ServiceValidationError(f"Unknown department_id: {clean_dept!r}.")
            owner_role = self._validate_target_owner(payload.owner_user_id, clean_dept)
            title_redacted = _redact(payload.title, 240)
            if not title_redacted:
                raise ServiceValidationError("Task title must be non-empty.")

            tasks_by_id = {t.id: t for t in sibling_tasks}
            unique_prereqs = list(dict.fromkeys(payload.prerequisite_task_ids))
            for pid in unique_prereqs:
                if pid not in tasks_by_id:
                    raise ServiceValidationError(
                        "All prerequisite tasks must exist on the same grievance."
                    )

            incomplete = [pid for pid in unique_prereqs if tasks_by_id[pid].status != "COMPLETED"]
            initial_status = "BLOCKED" if incomplete else "READY"
            task = GrievanceDepartmentTask(
                task_key=payload.task_key.strip(),
                grievance_id=grievance_id,
                title_redacted=title_redacted,
                department_id=clean_dept,
                owner_user_id=payload.owner_user_id,
                owner_role=owner_role,
                deadline_at=ensure_utc(payload.deadline_at),
                is_required=payload.is_required,
                status=initial_status,
                responsible_owner_user_id=payload.owner_user_id,
                responsible_owner_role=owner_role,
                responsible_department_id=clean_dept,
                created_at=now,
                updated_at=now,
            )
            self._repo.add_and_flush(task)
            for pid in unique_prereqs:
                self._repo.add_and_flush(
                    TaskDependency(
                        task_id=task.id,
                        prerequisite_task_id=pid,
                        created_at=now,
                    )
                )
            self._record_audit(
                grievance_id=grievance_id,
                task_id=task.id,
                event_type="TASK_CREATED",
                actor_type=actor_type,
                actor_user_id=current_user.user_id,
                summary_redacted=(
                    f"Task created by {role_label} for {clean_dept} "
                    f"with initial status {initial_status}."
                ),
                metadata={
                    "department_id": clean_dept,
                    "actor_role": role_label,
                    "status": initial_status,
                    "is_required": payload.is_required,
                },
                occurred_at=now,
            )
            self._repo.commit()
            return self._to_task_response(task, unique_prereqs)
        except (
            AuthorizationError,
            GrievanceNotFoundError,
            ServiceValidationError,
            InvalidStatusTransitionError,
        ):
            self._repo.rollback()
            raise
        except IntegrityError:
            self._repo.rollback()
            raise InvalidStatusTransitionError(
                "Task key already exists or violates coordination constraints."
            ) from None
        except SQLAlchemyError:
            self._repo.rollback()
            raise GrievanceUnavailableError(
                "Department coordination service is temporarily unavailable."
            ) from None

    def add_dependency(
        self,
        current_user: AuthenticatedUserContext,
        task_id: UUID,
        payload: TaskDependencyAddRequest,
    ) -> DepartmentTaskResponse:
        self._require_tables()
        now = ensure_utc(self._clock())
        try:
            raw_task = self._repo.get_task(task_id)
            if raw_task is None:
                raise ResourceNotFoundError("Task was not found.")
            # FIX-08: Parent-first deterministic lock ordering prevents deadlocks across sibling tasks.
            self._repo.lock_grievance_for_update(raw_task.grievance_id)
            sibling_tasks = self._repo.lock_tasks_for_grievance(raw_task.grievance_id)
            tasks_by_id = {t.id: t for t in sibling_tasks}
            task = tasks_by_id.get(task_id)
            if task is None:
                raise ResourceNotFoundError("Task was not found.")
            actor_type, role_label = self._authorize_db_actor(
                current_user,
                task.department_id,
                allowed_dept_roles=frozenset({DepartmentRole.SUPERVISOR.value}),
            )
            if task.status == "COMPLETED":
                raise InvalidStatusTransitionError("Cannot add dependencies to a completed task.")
            if payload.prerequisite_task_id == task.id:
                raise ServiceValidationError("A task cannot depend on itself.")

            prereq = tasks_by_id.get(payload.prerequisite_task_id)
            if prereq is None:
                raise ServiceValidationError(
                    "Prerequisite task must exist on the same grievance."
                )

            deps_map = self._repo.get_dependencies_map(list(tasks_by_id.keys()))
            if payload.prerequisite_task_id in deps_map.get(task.id, []):
                self._repo.rollback()
                return self._to_task_response(task, deps_map.get(task.id, []))

            adj: dict[UUID, set[UUID]] = {
                tid: set(pids) for tid, pids in deps_map.items()
            }
            adj.setdefault(task.id, set()).add(payload.prerequisite_task_id)
            if _has_cycle(adj, task.id):
                raise ServiceValidationError("Adding this dependency creates a cycle.")

            self._repo.add_and_flush(
                TaskDependency(
                    task_id=task.id,
                    prerequisite_task_id=payload.prerequisite_task_id,
                    created_at=now,
                )
            )
            if (
                prereq.status != "COMPLETED"
                and task.status in {"READY", "IN_PROGRESS"}
                and not task.transfers_locked
            ):
                task.status = "BLOCKED"
                task.version += 1
                task.updated_at = now
                self._repo.flush()

            updated_prereqs = sorted(adj[task.id], key=str)
            self._record_audit(
                grievance_id=task.grievance_id,
                task_id=task.id,
                event_type="TASK_DEPENDENCY_ADDED",
                actor_type=actor_type,
                actor_user_id=current_user.user_id,
                summary_redacted=(
                    f"Dependency added by {role_label} in {task.department_id}; "
                    f"task status is {task.status}."
                ),
                metadata={
                    "department_id": task.department_id,
                    "actor_role": role_label,
                    "prerequisite_task_id": str(payload.prerequisite_task_id),
                    "status": task.status,
                },
                occurred_at=now,
            )
            self._repo.commit()
            return self._to_task_response(task, updated_prereqs)
        except (
            AuthorizationError,
            ResourceNotFoundError,
            ServiceValidationError,
            InvalidStatusTransitionError,
        ):
            self._repo.rollback()
            raise
        except SQLAlchemyError:
            self._repo.rollback()
            raise GrievanceUnavailableError(
                "Department coordination service is temporarily unavailable."
            ) from None

    def start_task(
        self,
        current_user: AuthenticatedUserContext,
        task_id: UUID,
    ) -> DepartmentTaskResponse:
        self._require_tables()
        now = ensure_utc(self._clock())
        try:
            raw_task = self._repo.get_task(task_id)
            if raw_task is None:
                raise ResourceNotFoundError("Task was not found.")
            self._repo.lock_grievance_for_update(raw_task.grievance_id)
            sibling_tasks = self._repo.lock_tasks_for_grievance(raw_task.grievance_id)
            tasks_by_id = {t.id: t for t in sibling_tasks}
            task = tasks_by_id.get(task_id)
            if task is None:
                raise ResourceNotFoundError("Task was not found.")
            actor_type, role_label = self._authorize_db_actor(
                current_user,
                task.department_id,
                allowed_dept_roles=frozenset(
                    {DepartmentRole.OFFICER.value, DepartmentRole.SUPERVISOR.value}
                ),
            )
            if task.transfers_locked or task.status == "ESCALATED_LOOP_BLOCKED":
                raise InvalidStatusTransitionError(
                    "Task is escalated and locked pending supervisor intervention."
                )
            if task.status == "COMPLETED":
                raise InvalidStatusTransitionError("Task is already COMPLETED.")
            deps_map = self._repo.get_dependencies_map(list(tasks_by_id.keys()))
            blocking = self._incomplete_prereq_ids(task.id, tasks_by_id, deps_map)
            if task.status == "BLOCKED" or blocking:
                raise InvalidStatusTransitionError(
                    "Task is BLOCKED waiting for incomplete prerequisites."
                )
            if task.status == "READY":
                task.status = "IN_PROGRESS"
                task.version += 1
                task.updated_at = now
                self._repo.flush()
                self._record_audit(
                    grievance_id=task.grievance_id,
                    task_id=task.id,
                    event_type="TASK_STARTED",
                    actor_type=actor_type,
                    actor_user_id=current_user.user_id,
                    summary_redacted=f"Task started by {role_label} in {task.department_id}.",
                    metadata={
                        "department_id": task.department_id,
                        "actor_role": role_label,
                    },
                    occurred_at=now,
                )
            self._repo.commit()
            return self._to_task_response(task, deps_map.get(task.id, []))
        except (AuthorizationError, ResourceNotFoundError, InvalidStatusTransitionError):
            self._repo.rollback()
            raise
        except SQLAlchemyError:
            self._repo.rollback()
            raise GrievanceUnavailableError(
                "Department coordination service is temporarily unavailable."
            ) from None

    def record_progress(
        self,
        current_user: AuthenticatedUserContext,
        task_id: UUID,
        payload: TaskProgressCreateRequest,
    ) -> DepartmentTaskResponse:
        self._require_tables()
        now = ensure_utc(self._clock())
        try:
            raw_task = self._repo.get_task(task_id)
            if raw_task is None:
                raise ResourceNotFoundError("Task was not found.")
            self._repo.lock_grievance_for_update(raw_task.grievance_id)
            sibling_tasks = self._repo.lock_tasks_for_grievance(raw_task.grievance_id)
            tasks_by_id = {t.id: t for t in sibling_tasks}
            task = tasks_by_id.get(task_id)
            if task is None:
                raise ResourceNotFoundError("Task was not found.")
            actor_type, role_label = self._authorize_db_actor(
                current_user,
                task.department_id,
                allowed_dept_roles=frozenset(
                    {DepartmentRole.OFFICER.value, DepartmentRole.SUPERVISOR.value}
                ),
            )
            if task.transfers_locked or task.status == "ESCALATED_LOOP_BLOCKED":
                raise InvalidStatusTransitionError(
                    "Cannot record progress on a loop-locked task."
                )
            if task.status == "COMPLETED":
                raise InvalidStatusTransitionError("Cannot record progress on a completed task.")
            deps_map = self._repo.get_dependencies_map(list(tasks_by_id.keys()))
            if task.status == "BLOCKED" or self._incomplete_prereq_ids(
                task.id, tasks_by_id, deps_map
            ):
                raise InvalidStatusTransitionError(
                    "Cannot record progress on a BLOCKED task."
                )
            summary_redacted = _redact(payload.summary, 500)
            if not summary_redacted:
                raise ServiceValidationError("Progress summary must be non-empty.")

            # FIX-02: Authoritative departmental evidence validation shared with transfer_task()
            has_new_evidence = False
            if payload.evidence_attachment_id is not None:
                transfer_history = self._repo.list_transfer_history(task.id)
                self._validate_departmental_progress_evidence(
                    task,
                    payload.evidence_attachment_id,
                    transfer_history,
                )
                has_new_evidence = True

            norm_summary = _normalize_progress_text(summary_redacted)
            prior_norm_summaries = {
                _normalize_progress_text(s) for s in self._repo.list_progress_summaries(task.id)
            }
            # Trustworthy verification of meaningful progress:
            # 1) Newly attached, unused, non-duplicate-SHA256 evidence on this grievance, OR
            # 2) Supervisor/Admin-verified MILESTONE / INSPECTION_OUTCOME with distinct non-trivial summary.
            # Ordinary NOTE entries and officer self-asserted text milestones are preserved in history
            # but never increment progress_count to bypass loop detection.
            is_verified_authority_milestone = (
                role_label in {DepartmentRole.SUPERVISOR.value, PlatformRole.ADMIN.value}
                and payload.progress_kind in {"MILESTONE", "INSPECTION_OUTCOME"}
                and not _is_trivial_progress_note(norm_summary)
                and norm_summary not in prior_norm_summaries
            )
            meaningful_progress_verified = bool(
                has_new_evidence or is_verified_authority_milestone
            )

            self._repo.add_progress_entry(
                TaskProgressEntry(
                    task_id=task.id,
                    grievance_id=task.grievance_id,
                    department_id=task.department_id,
                    actor_user_id=current_user.user_id,
                    actor_role=role_label,
                    summary_redacted=summary_redacted,
                    evidence_attachment_id=payload.evidence_attachment_id,
                    created_at=now,
                )
            )
            if meaningful_progress_verified:
                task.progress_count += 1
            task.version += 1
            task.updated_at = now
            self._repo.flush()
            self._record_audit(
                grievance_id=task.grievance_id,
                task_id=task.id,
                event_type="TASK_PROGRESS_RECORDED",
                actor_type=actor_type,
                actor_user_id=current_user.user_id,
                summary_redacted=(
                    f"Progress recorded by {role_label} in {task.department_id}: "
                    f"{summary_redacted}"
                ),
                metadata={
                    "department_id": task.department_id,
                    "actor_role": role_label,
                    "progress_kind": payload.progress_kind,
                    "meaningful_progress_verified": meaningful_progress_verified,
                    "has_evidence_attachment": payload.evidence_attachment_id is not None,
                },
                occurred_at=now,
            )
            self._repo.commit()
            return self._to_task_response(task, deps_map.get(task.id, []))
        except (
            AuthorizationError,
            ResourceNotFoundError,
            ServiceValidationError,
            InvalidStatusTransitionError,
        ):
            self._repo.rollback()
            raise
        except SQLAlchemyError:
            self._repo.rollback()
            raise GrievanceUnavailableError(
                "Department coordination service is temporarily unavailable."
            ) from None

    def complete_task(
        self,
        current_user: AuthenticatedUserContext,
        task_id: UUID,
        payload: TaskCompleteRequest,
    ) -> TaskCompleteResponse:
        self._require_tables()
        now = ensure_utc(self._clock())
        try:
            raw_task = self._repo.get_task(task_id)
            if raw_task is None:
                raise ResourceNotFoundError("Task was not found.")
            self._repo.lock_grievance_for_update(raw_task.grievance_id)
            sibling_tasks = self._repo.lock_tasks_for_grievance(raw_task.grievance_id)
            tasks_by_id = {t.id: t for t in sibling_tasks}
            task = tasks_by_id.get(task_id)
            if task is None:
                raise ResourceNotFoundError("Task was not found.")
            actor_type, role_label = self._authorize_db_actor(
                current_user,
                task.department_id,
                allowed_dept_roles=frozenset(
                    {DepartmentRole.OFFICER.value, DepartmentRole.SUPERVISOR.value}
                ),
            )
            if task.transfers_locked or task.status == "ESCALATED_LOOP_BLOCKED":
                raise InvalidStatusTransitionError(
                    "Task is escalated and locked pending supervisor intervention."
                )
            deps_map = self._repo.get_dependencies_map(list(tasks_by_id.keys()))
            blocking = self._incomplete_prereq_ids(task.id, tasks_by_id, deps_map)
            if task.status == "BLOCKED" or blocking:
                raise InvalidStatusTransitionError(
                    "Task cannot complete while prerequisite tasks remain incomplete."
                )
            if task.status == "COMPLETED":
                self._repo.commit()
                return TaskCompleteResponse(
                    task=self._to_task_response(task, deps_map.get(task.id, [])),
                    unblocked_task_ids=(),
                )

            task.status = "COMPLETED"
            task.completed_at = now
            task.version += 1
            task.updated_at = now
            self._repo.flush()
            summary = _redact(payload.completion_summary, 240) or "Task completed."
            self._record_audit(
                grievance_id=task.grievance_id,
                task_id=task.id,
                event_type="TASK_COMPLETED",
                actor_type=actor_type,
                actor_user_id=current_user.user_id,
                summary_redacted=(
                    f"Task completed by {role_label} in {task.department_id}: {summary}"
                ),
                metadata={
                    "department_id": task.department_id,
                    "actor_role": role_label,
                },
                occurred_at=now,
            )

            unblocked: list[UUID] = []
            for sibling in sibling_tasks:
                if sibling.status != "BLOCKED" or sibling.transfers_locked:
                    continue
                if not self._incomplete_prereq_ids(sibling.id, tasks_by_id, deps_map):
                    sibling.status = "READY"
                    sibling.version += 1
                    sibling.updated_at = now
                    unblocked.append(sibling.id)
                    self._record_audit(
                        grievance_id=sibling.grievance_id,
                        task_id=sibling.id,
                        event_type="TASK_UNBLOCKED",
                        actor_type="AI_SYSTEM",
                        actor_user_id=None,
                        summary_redacted="Task unblocked and transitioned to READY.",
                        metadata={
                            "department_id": sibling.department_id,
                            "unblocked_by_task_id": str(task.id),
                        },
                        occurred_at=now,
                    )
            self._repo.commit()
            return TaskCompleteResponse(
                task=self._to_task_response(task, deps_map.get(task.id, [])),
                unblocked_task_ids=tuple(unblocked),
            )
        except (AuthorizationError, ResourceNotFoundError, InvalidStatusTransitionError):
            self._repo.rollback()
            raise
        except SQLAlchemyError:
            self._repo.rollback()
            raise GrievanceUnavailableError(
                "Department coordination service is temporarily unavailable."
            ) from None

    def transfer_task(
        self,
        current_user: AuthenticatedUserContext,
        task_id: UUID,
        payload: TaskTransferRequest,
    ) -> TaskTransferResponse:
        self._require_tables()
        now = ensure_utc(self._clock())
        target_dept = payload.to_department_id.strip()
        clean_reason = _redact(payload.reason, 500)
        try:
            raw_task = self._repo.get_task(task_id)
            if raw_task is None:
                raise ResourceNotFoundError("Task was not found.")
            grievance = self._repo.lock_grievance_for_update(raw_task.grievance_id)
            if grievance is None:
                raise GrievanceNotFoundError("Grievance was not found.")
            sibling_tasks = self._repo.lock_tasks_for_grievance(raw_task.grievance_id)
            tasks_by_id = {t.id: t for t in sibling_tasks}
            task = tasks_by_id.get(task_id)
            if task is None:
                raise ResourceNotFoundError("Task was not found.")
            actor_type, role_label = self._authorize_db_actor(
                current_user,
                task.department_id,
                allowed_dept_roles=frozenset(
                    {DepartmentRole.OFFICER.value, DepartmentRole.SUPERVISOR.value}
                ),
            )
            if task.transfers_locked or task.status == "ESCALATED_LOOP_BLOCKED":
                raise InvalidStatusTransitionError(
                    "Transfers for this task are locked pending supervisor intervention."
                )
            if task.status == "COMPLETED":
                raise InvalidStatusTransitionError("Cannot transfer a completed task.")
            if not clean_reason:
                raise ServiceValidationError("Transfer reason must be non-empty.")
            if target_dept == task.department_id:
                raise ServiceValidationError(
                    "Target department must differ from current department."
                )
            if not self._repo.department_exists(target_dept):
                raise ServiceValidationError(f"Unknown to_department_id: {target_dept!r}.")
            # FIX-06: Derive escalation department strictly server-side from trusted config/policy
            configured_esc = self._settings.e03_escalation_department_id.strip()
            esc_dept = (
                configured_esc
                if self._repo.department_exists(configured_esc)
                else grievance.department_id
            )
            new_owner_role = self._validate_target_owner(
                payload.new_owner_user_id, target_dept
            )

            history = self._repo.list_transfer_history(task.id)
            accepted_in_leg = [
                h
                for h in history
                if h.transfer_leg == task.transfer_leg_sequence
                and h.entry_type == "TRANSFER"
                and not h.blocked
            ]
            if accepted_in_leg:
                prior_path = [accepted_in_leg[0].from_department_id] + [
                    h.to_department_id for h in accepted_in_leg
                ]
            else:
                prior_path = [task.department_id]

            ev_id = payload.progress_evidence_attachment_id
            has_verified_evidence = False
            if ev_id is not None:
                self._validate_departmental_progress_evidence(
                    task,
                    ev_id,
                    history,
                )
                has_verified_evidence = True
            has_new_progress = task.progress_count > task.progress_count_at_last_hop
            verified_progress = bool(has_new_progress or has_verified_evidence)

            revisiting = target_dept in prior_path
            is_loop = revisiting and not verified_progress
            seq_no = self._repo.get_next_transfer_sequence(task.id)
            source_dept = task.department_id
            fp = _progress_fingerprint(
                task.progress_count,
                ev_id if has_verified_evidence else None,
            )

            if is_loop:
                loop_path = [*prior_path, target_dept]
                rec = TaskTransferHistory(
                    task_id=task.id,
                    grievance_id=task.grievance_id,
                    sequence_no=seq_no,
                    transfer_leg=task.transfer_leg_sequence,
                    entry_type="TRANSFER",
                    from_department_id=source_dept,
                    to_department_id=target_dept,
                    actor_user_id=current_user.user_id,
                    actor_role=role_label,
                    reason_redacted=clean_reason,
                    meaningful_progress_verified=False,
                    progress_evidence_attachment_id=None,
                    progress_fingerprint=fp,
                    blocked=True,
                    loop_detected=True,
                    loop_path_json=loop_path,
                    occurred_at=now,
                )
                self._repo.add_and_flush(rec)
                # FIX-05: Resolve active supervisor deterministically and never leave stale owner ID
                senior_actor = self._repo.find_active_supervisor_for_department(esc_dept)
                if senior_actor is None and esc_dept != grievance.department_id:
                    senior_actor = self._repo.find_active_supervisor_for_department(
                        grievance.department_id
                    )
                task.transfers_locked = True
                task.status = "ESCALATED_LOOP_BLOCKED"
                task.human_intervention_required = True
                if senior_actor is not None:
                    task.responsible_owner_user_id = senior_actor.user_id
                    task.responsible_owner_role = "SUPERVISOR"
                    task.responsible_department_id = senior_actor.department_id
                    manual_assignment_required = False
                else:
                    task.responsible_owner_user_id = None
                    task.responsible_owner_role = None
                    task.responsible_department_id = esc_dept
                    manual_assignment_required = True
                task.version += 1
                task.updated_at = now
                self._repo.flush()

                # Atomic idempotent senior notification inside notification_outbox (zero external HTTP)
                alert_enqueued = False
                if senior_actor is not None:
                    outbox_svc = NotificationOutboxService(
                        self._repo.session,
                        enabled=True,
                        settings=self._settings,
                        clock=self._clock,
                    )
                    outbox = outbox_svc.enqueue_intent(
                        action_key=f"e03:loop:{task.id.hex}:leg{task.transfer_leg_sequence}",
                        grievance_id=task.grievance_id,
                        source_event_id=None,
                        event_type="SLA_WARNING",
                        recipient_alias="supervisor-demo",
                        preferred_language="en",
                        template="sla_warning",
                        is_sensitive_masked=bool(
                            grievance.is_sensitive or grievance.identity_hiding
                        ),
                        occurred_at=now,
                    )
                    alert_enqueued = outbox is not None

                self._record_audit(
                    grievance_id=task.grievance_id,
                    task_id=task.id,
                    event_type="TRANSFER_LOOP_DETECTED",
                    actor_type="AI_SYSTEM",
                    actor_user_id=None,
                    summary_redacted=(
                        f"Loop detected on path {' -> '.join(loop_path)}; "
                        f"transfers locked pending SUPERVISOR intervention in {task.responsible_department_id}."
                    ),
                    metadata={
                        "loop_path": loop_path,
                        "from_department_id": source_dept,
                        "to_department_id": target_dept,
                        "responsible_department_id": task.responsible_department_id,
                        "responsible_owner_assigned": not manual_assignment_required,
                        "manual_assignment_required": manual_assignment_required,
                        "senior_alert_enqueued": alert_enqueued,
                    },
                    occurred_at=now,
                )
                deps_map = self._repo.get_dependencies_map([task.id])
                self._repo.commit()
                return TaskTransferResponse(
                    accepted=False,
                    loop_detected=True,
                    transfer_blocked=True,
                    record=self._to_transfer_item(rec),
                    task=self._to_task_response(task, deps_map.get(task.id, [])),
                )

            rec = TaskTransferHistory(
                task_id=task.id,
                grievance_id=task.grievance_id,
                sequence_no=seq_no,
                transfer_leg=task.transfer_leg_sequence,
                entry_type="TRANSFER",
                from_department_id=source_dept,
                to_department_id=target_dept,
                actor_user_id=current_user.user_id,
                actor_role=role_label,
                reason_redacted=clean_reason,
                meaningful_progress_verified=verified_progress,
                progress_evidence_attachment_id=ev_id if has_verified_evidence else None,
                progress_fingerprint=fp,
                blocked=False,
                loop_detected=False,
                loop_path_json=None,
                occurred_at=now,
            )
            self._repo.add_and_flush(rec)
            task.department_id = target_dept
            task.owner_user_id = payload.new_owner_user_id
            task.owner_role = new_owner_role
            task.responsible_owner_user_id = payload.new_owner_user_id
            task.responsible_owner_role = new_owner_role
            task.responsible_department_id = target_dept
            task.progress_count_at_last_hop = task.progress_count
            task.version += 1
            task.updated_at = now
            self._repo.flush()
            self._record_audit(
                grievance_id=task.grievance_id,
                task_id=task.id,
                event_type="TRANSFER_RECORDED",
                actor_type=actor_type,
                actor_user_id=current_user.user_id,
                summary_redacted=(
                    f"Task transferred {source_dept} -> {target_dept} by {role_label}: "
                    f"{clean_reason}"
                ),
                metadata={
                    "from_department_id": source_dept,
                    "to_department_id": target_dept,
                    "actor_role": role_label,
                    "meaningful_progress_verified": verified_progress,
                },
                occurred_at=now,
            )
            deps_map = self._repo.get_dependencies_map([task.id])
            self._repo.commit()
            return TaskTransferResponse(
                accepted=True,
                loop_detected=False,
                transfer_blocked=False,
                record=self._to_transfer_item(rec),
                task=self._to_task_response(task, deps_map.get(task.id, [])),
            )
        except (
            AuthorizationError,
            ResourceNotFoundError,
            ServiceValidationError,
            InvalidStatusTransitionError,
        ):
            self._repo.rollback()
            raise
        except SQLAlchemyError:
            self._repo.rollback()
            raise GrievanceUnavailableError(
                "Department coordination service is temporarily unavailable."
            ) from None

    def senior_reassign_task(
        self,
        current_user: AuthenticatedUserContext,
        task_id: UUID,
        payload: TaskSeniorReassignRequest,
    ) -> DepartmentTaskResponse:
        self._require_tables()
        now = ensure_utc(self._clock())
        target_dept = payload.target_department_id.strip()
        clean_reason = _redact(payload.decision_reason, 500)
        try:
            raw_task = self._repo.get_task(task_id)
            if raw_task is None:
                raise ResourceNotFoundError("Task was not found.")
            self._repo.lock_grievance_for_update(raw_task.grievance_id)
            sibling_tasks = self._repo.lock_tasks_for_grievance(raw_task.grievance_id)
            tasks_by_id = {t.id: t for t in sibling_tasks}
            task = tasks_by_id.get(task_id)
            if task is None:
                raise ResourceNotFoundError("Task was not found.")
            if task.status == "COMPLETED":
                raise InvalidStatusTransitionError("Cannot reassign a completed task.")
            if not task.transfers_locked or task.status != "ESCALATED_LOOP_BLOCKED":
                raise InvalidStatusTransitionError(
                    "Senior reassignment is only permitted on loop-locked tasks."
                )
            auth_dept = task.responsible_department_id or task.department_id
            actor_type, role_label = self._authorize_db_actor(
                current_user,
                auth_dept,
                allowed_dept_roles=frozenset({DepartmentRole.SUPERVISOR.value}),
            )
            if not clean_reason:
                raise ServiceValidationError("Decision reason must be non-empty.")
            if not self._repo.department_exists(target_dept):
                raise ServiceValidationError(
                    f"Unknown target_department_id: {target_dept!r}."
                )
            new_owner_role = self._validate_target_owner(
                payload.new_owner_user_id, target_dept
            )

            deps_map = self._repo.get_dependencies_map(list(tasks_by_id.keys()))
            new_status = (
                "BLOCKED"
                if self._incomplete_prereq_ids(task.id, tasks_by_id, deps_map)
                else "READY"
            )
            previous_dept = task.department_id
            seq_no = self._repo.get_next_transfer_sequence(task.id)
            self._repo.add_and_flush(
                TaskTransferHistory(
                    task_id=task.id,
                    grievance_id=task.grievance_id,
                    sequence_no=seq_no,
                    transfer_leg=task.transfer_leg_sequence,
                    entry_type="SENIOR_REASSIGNMENT",
                    from_department_id=previous_dept,
                    to_department_id=target_dept,
                    actor_user_id=current_user.user_id,
                    actor_role=role_label,
                    reason_redacted=clean_reason,
                    meaningful_progress_verified=False,
                    progress_evidence_attachment_id=None,
                    progress_fingerprint=_progress_fingerprint(task.progress_count, None),
                    blocked=False,
                    loop_detected=False,
                    loop_path_json=None,
                    occurred_at=now,
                )
            )
            task.department_id = target_dept
            task.owner_user_id = payload.new_owner_user_id
            task.owner_role = new_owner_role
            task.responsible_owner_user_id = payload.new_owner_user_id
            task.responsible_owner_role = new_owner_role
            task.responsible_department_id = target_dept
            task.transfers_locked = False
            task.human_intervention_required = False
            task.transfer_leg_sequence += 1
            task.progress_count_at_last_hop = task.progress_count
            task.status = new_status
            task.version += 1
            task.updated_at = now
            self._repo.flush()
            self._record_audit(
                grievance_id=task.grievance_id,
                task_id=task.id,
                event_type="SENIOR_OFFICER_DECISION",
                actor_type=actor_type,
                actor_user_id=current_user.user_id,
                summary_redacted=(
                    f"{role_label} reassigned task {previous_dept} -> {target_dept} "
                    f"and unlocked to {new_status}: {clean_reason}"
                ),
                metadata={
                    "from_department_id": previous_dept,
                    "target_department_id": target_dept,
                    "actor_role": role_label,
                    "new_status": new_status,
                    "new_transfer_leg": task.transfer_leg_sequence,
                },
                occurred_at=now,
            )
            self._repo.commit()
            return self._to_task_response(task, deps_map.get(task.id, []))
        except (
            AuthorizationError,
            ResourceNotFoundError,
            ServiceValidationError,
            InvalidStatusTransitionError,
        ):
            self._repo.rollback()
            raise
        except SQLAlchemyError:
            self._repo.rollback()
            raise GrievanceUnavailableError(
                "Department coordination service is temporarily unavailable."
            ) from None

    def list_transfers(
        self,
        current_user: AuthenticatedUserContext,
        task_id: UUID,
    ) -> TaskTransferHistoryListResponse:
        self._require_tables()
        task = self._repo.get_task(task_id)
        if task is None:
            raise ResourceNotFoundError("Task was not found.")
        self._authorize_read_grievance_tasks(current_user, task.grievance_id)
        rows = self._repo.list_transfer_history(task_id)
        return TaskTransferHistoryListResponse(
            task_id=task_id,
            items=tuple(self._to_transfer_item(r) for r in rows),
        )

    def list_audit_events(
        self,
        current_user: AuthenticatedUserContext,
        *,
        grievance_id: UUID | None = None,
        task_id: UUID | None = None,
    ) -> TaskAuditEventListResponse:
        self._require_tables()
        if task_id is not None:
            task = self._repo.get_task(task_id)
            if task is None:
                raise ResourceNotFoundError("Task was not found.")
            self._authorize_read_grievance_tasks(current_user, task.grievance_id)
        elif grievance_id is not None:
            self._authorize_read_grievance_tasks(current_user, grievance_id)
        else:
            AuthorizationService.require_admin(current_user)
        rows = self._repo.list_audit_events(grievance_id=grievance_id, task_id=task_id)
        return TaskAuditEventListResponse(
            items=tuple(
                TaskAuditEventItem(
                    id=r.id,
                    grievance_id=r.grievance_id,
                    task_id=r.task_id,
                    event_type=r.event_type,
                    actor_type=r.actor_type,
                    summary_redacted=r.summary_redacted,
                    metadata=dict(r.metadata_json or {}),
                    occurred_at=ensure_utc(r.occurred_at),
                )
                for r in rows
            )
        )
