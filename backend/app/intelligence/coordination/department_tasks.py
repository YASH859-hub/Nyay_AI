"""Linked departmental tasks with dependency DAG and closure gating (Extension 03).

Supports one parent grievance coordinating multiple departments in parallel or
sequentially, independent deadlines and owners, automatic unblocking when
prerequisites complete, cycle detection, immutable DTO snapshots, server-verified
authorization, redacted audit events, and mandatory required-task completion
before parent grievance closure (while allowing legacy 0-task grievances to close).
"""
from __future__ import annotations

import copy
import csv
import datetime
import hashlib
import itertools
import threading
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping

from backend.app.intelligence.orchestration.redaction import (
    redact_text,
    sanitize_trace_metadata,
)
from backend.app.schemas.auth import AuthenticatedUserContext
from backend.app.schemas.identity import DepartmentRole, PlatformRole
from backend.app.services.authorization import AuthorizationService

_DEFAULT_DEPARTMENT_DIRECTORY_PATH = (
    Path(__file__).resolve().parents[4] / "data" / "raw" / "department_directory.csv"
)


class TaskStatus(StrEnum):
    READY = "READY"
    BLOCKED = "BLOCKED"
    IN_PROGRESS = "IN_PROGRESS"
    COMPLETED = "COMPLETED"
    ESCALATED_LOOP_BLOCKED = "ESCALATED_LOOP_BLOCKED"


class TaskDependencyCycleError(ValueError):
    """Raised when adding a task dependency would create a cycle."""


class TaskBlockedError(RuntimeError):
    """Raised when attempting to act on or complete a task with incomplete prerequisites."""


class TaskTransferLockedError(RuntimeError):
    """Raised when acting on or transferring a task locked by loop detection."""


@dataclass(frozen=True)
class TaskAuditEvent:
    """Append-only redacted audit event emitted for task and hand-off operations."""

    event_id: str
    grievance_id: str
    task_id: str
    event_type: str
    actor_type: str  # "AI_SYSTEM" | "STAFF" | "SUPERVISOR" | "ADMIN"
    summary_redacted: str
    occurred_at_utc: str
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class DepartmentTask:
    """Immutable snapshot DTO of a departmental task linked under one grievance."""

    task_id: str
    grievance_id: str
    title: str
    department_id: str
    owner_id: str
    owner_role: str
    deadline_utc: str
    is_required: bool = True
    depends_on: tuple[str, ...] = ()
    status: TaskStatus = TaskStatus.READY
    transfers_locked: bool = False
    responsible_owner_id: str | None = None
    responsible_owner_role: str | None = None
    responsible_department_id: str | None = None
    human_intervention_required: bool = False
    progress_notes: tuple[str, ...] = ()
    transfer_leg: int = 1
    created_at_utc: str = ""
    completed_at_utc: str | None = None


@dataclass
class _TaskRecord:
    """Internal mutable task state encapsulated inside DepartmentTaskCoordinator."""

    task_id: str
    grievance_id: str
    title: str
    department_id: str
    owner_id: str
    owner_role: str
    deadline_utc: str
    is_required: bool = True
    depends_on: tuple[str, ...] = ()
    status: TaskStatus = TaskStatus.READY
    transfers_locked: bool = False
    responsible_owner_id: str | None = None
    responsible_owner_role: str | None = None
    responsible_department_id: str | None = None
    human_intervention_required: bool = False
    progress_notes: tuple[str, ...] = ()
    transfer_leg: int = 1
    created_at_utc: str = ""
    completed_at_utc: str | None = None

    def to_snapshot(self) -> DepartmentTask:
        return DepartmentTask(
            task_id=self.task_id,
            grievance_id=self.grievance_id,
            title=self.title,
            department_id=self.department_id,
            owner_id=self.owner_id,
            owner_role=self.owner_role,
            deadline_utc=self.deadline_utc,
            is_required=self.is_required,
            depends_on=tuple(self.depends_on),
            status=self.status,
            transfers_locked=self.transfers_locked,
            responsible_owner_id=self.responsible_owner_id,
            responsible_owner_role=self.responsible_owner_role,
            responsible_department_id=self.responsible_department_id,
            human_intervention_required=self.human_intervention_required,
            progress_notes=tuple(self.progress_notes),
            transfer_leg=self.transfer_leg,
            created_at_utc=self.created_at_utc,
            completed_at_utc=self.completed_at_utc,
        )


@dataclass(frozen=True)
class GrievanceClosureGateResult:
    """Deterministic closure check ensuring all required tasks are completed."""

    grievance_id: str
    can_close: bool
    blocking_task_ids: tuple[str, ...]
    incomplete_required_count: int
    total_required_count: int
    reason: str


@dataclass(frozen=True)
class TaskBoard:
    """Immutable snapshot of all linked tasks under one grievance."""

    grievance_id: str
    ready_tasks: tuple[DepartmentTask, ...]
    blocked_tasks: tuple[DepartmentTask, ...]
    in_progress_tasks: tuple[DepartmentTask, ...]
    completed_tasks: tuple[DepartmentTask, ...]
    escalated_tasks: tuple[DepartmentTask, ...]
    closure_gate: GrievanceClosureGateResult


def load_valid_departments(
    csv_path: Path = _DEFAULT_DEPARTMENT_DIRECTORY_PATH,
) -> frozenset[str]:
    """Load approved department IDs from the synthetic directory CSV (UTF-8-BOM safe)."""
    if not csv_path.exists():
        return frozenset()
    departments: set[str] = set()
    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            dept_id = (row.get("department_id") or "").strip()
            if dept_id:
                departments.add(dept_id)
    return frozenset(departments)


def _utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _redact_summary(text: str, max_len: int = 240) -> str:
    return redact_text(str(text)).strip()[:max_len]


def _validate_utc_timestamp(value: str, *, field_name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a timezone-aware ISO-8601 UTC timestamp.")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} must be a non-empty timezone-aware ISO-8601 UTC timestamp.")
    try:
        parsed = datetime.datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"Invalid ISO-8601 {field_name}: {value!r}") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(
            f"{field_name} must include an explicit UTC timezone offset (naive timestamps rejected)."
        )
    return parsed.astimezone(datetime.timezone.utc).isoformat()


def _freeze_metadata(metadata: dict[str, Any] | None) -> Mapping[str, Any]:
    sanitized = sanitize_trace_metadata(metadata)
    return MappingProxyType(copy.deepcopy(sanitized))


def _make_event_id(grievance_id: str, task_id: str, event_type: str, seq: int) -> str:
    digest = hashlib.sha256(
        f"{grievance_id}|{task_id}|{event_type}|{seq}".encode("utf-8")
    ).hexdigest()[:12]
    return f"TSK-AUD-{digest.upper()}"


def _actor_label(actor: AuthenticatedUserContext, department_id: str) -> tuple[str, str]:
    """Return (audit_actor_type, role_label) without exposing raw user identifiers."""
    if actor.platform_role == PlatformRole.ADMIN:
        return "ADMIN", "ADMIN"
    role = actor.role_for_department(department_id)
    if role == DepartmentRole.SUPERVISOR:
        return "SUPERVISOR", "SUPERVISOR"
    return "STAFF", (role.value if role is not None else "OFFICER")


class DepartmentTaskCoordinator:
    """Thread-safe, immutable-read deterministic coordinator for E03 departmental tasks."""

    def __init__(
        self,
        *,
        valid_departments: frozenset[str] | set[str] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._tasks: dict[str, _TaskRecord] = {}
        self._grievance_tasks: dict[str, list[str]] = {}
        self._audit_events: list[TaskAuditEvent] = []
        self._event_seq = itertools.count(1)
        self._reconciled_event_ids: set[str] = set()
        if valid_departments is not None:
            self._valid_departments = frozenset(d.strip() for d in valid_departments if d.strip())
        else:
            self._valid_departments = load_valid_departments()

    @property
    def valid_departments(self) -> frozenset[str]:
        return self._valid_departments

    @property
    def audit_events(self) -> tuple[TaskAuditEvent, ...]:
        with self._lock:
            return tuple(self._audit_events)

    def _validate_department(self, department_id: str, *, field_name: str = "department_id") -> str:
        clean = department_id.strip() if isinstance(department_id, str) else ""
        if not clean:
            raise ValueError(f"{field_name} is required.")
        if self._valid_departments and clean not in self._valid_departments:
            raise ValueError(
                f"Unknown {field_name}: {clean!r}. Must exist in department_directory."
            )
        return clean

    def _require_supervisor_or_admin(
        self,
        actor: AuthenticatedUserContext | None,
        department_id: str,
    ) -> AuthenticatedUserContext:
        active = AuthorizationService.require_active(actor)
        AuthorizationService.require_staff(active, allow_admin=True)
        if active.platform_role == PlatformRole.ADMIN:
            return active
        AuthorizationService.require_department_membership(
            active,
            department_id,
            allowed_roles=(DepartmentRole.SUPERVISOR,),
        )
        return active

    def _require_staff_member_or_admin(
        self,
        actor: AuthenticatedUserContext | None,
        department_id: str,
    ) -> AuthenticatedUserContext:
        active = AuthorizationService.require_active(actor)
        AuthorizationService.require_staff(active, allow_admin=True)
        if active.platform_role == PlatformRole.ADMIN:
            return active
        AuthorizationService.require_department_membership(
            active,
            department_id,
            allowed_roles=(DepartmentRole.OFFICER, DepartmentRole.SUPERVISOR),
        )
        return active

    def _get_record(self, task_id: str) -> _TaskRecord:
        if task_id not in self._tasks:
            raise KeyError(f"Unknown task_id: {task_id!r}")
        return self._tasks[task_id]

    def get_task(self, task_id: str) -> DepartmentTask:
        with self._lock:
            return self._get_record(task_id).to_snapshot()

    def get_audit_events(
        self,
        *,
        grievance_id: str | None = None,
        task_id: str | None = None,
    ) -> tuple[TaskAuditEvent, ...]:
        with self._lock:
            return tuple(
                ev
                for ev in self._audit_events
                if (grievance_id is None or ev.grievance_id == grievance_id)
                and (task_id is None or ev.task_id == task_id)
            )

    def _record_audit_event_unlocked(
        self,
        *,
        grievance_id: str,
        task_id: str,
        event_type: str,
        actor_type: str,
        summary_redacted: str,
        occurred_at_utc: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> TaskAuditEvent:
        ts = (
            _validate_utc_timestamp(occurred_at_utc, field_name="occurred_at_utc")
            if occurred_at_utc is not None
            else _utc_now_iso()
        )
        seq = next(self._event_seq)
        event = TaskAuditEvent(
            event_id=_make_event_id(grievance_id, task_id, event_type, seq),
            grievance_id=grievance_id,
            task_id=task_id,
            event_type=event_type,
            actor_type=actor_type,
            summary_redacted=_redact_summary(summary_redacted),
            occurred_at_utc=ts,
            metadata=_freeze_metadata(metadata),
        )
        self._audit_events.append(event)
        return event

    def record_audit_event(
        self,
        *,
        grievance_id: str,
        task_id: str,
        event_type: str,
        actor_type: str,
        summary_redacted: str,
        occurred_at_utc: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> TaskAuditEvent:
        with self._lock:
            return self._record_audit_event_unlocked(
                grievance_id=grievance_id,
                task_id=task_id,
                event_type=event_type,
                actor_type=actor_type,
                summary_redacted=summary_redacted,
                occurred_at_utc=occurred_at_utc,
                metadata=metadata,
            )

    def _has_cycle_after_adding_unlocked(
        self,
        new_task_id: str,
        depends_on: tuple[str, ...],
    ) -> bool:
        adj: dict[str, tuple[str, ...]] = {
            tid: task.depends_on for tid, task in self._tasks.items()
        }
        adj[new_task_id] = depends_on

        visiting: set[str] = set()
        visited: set[str] = set()

        def dfs(node: str) -> bool:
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

        return dfs(new_task_id)

    def _incomplete_prerequisites_unlocked(self, task: _TaskRecord) -> tuple[str, ...]:
        return tuple(
            dep_id
            for dep_id in task.depends_on
            if self._tasks[dep_id].status != TaskStatus.COMPLETED
        )

    def incomplete_prerequisites(self, task: DepartmentTask | str) -> tuple[str, ...]:
        with self._lock:
            tid = task if isinstance(task, str) else task.task_id
            return self._incomplete_prerequisites_unlocked(self._get_record(tid))

    def create_task(
        self,
        *,
        task_id: str,
        grievance_id: str,
        title: str,
        department_id: str,
        owner_id: str,
        deadline_utc: str,
        actor: AuthenticatedUserContext,
        owner_role: str = "OFFICER",
        is_required: bool = True,
        depends_on: tuple[str, ...] = (),
        created_at_utc: str | None = None,
    ) -> DepartmentTask:
        tid = task_id.strip() if isinstance(task_id, str) else ""
        gid = grievance_id.strip() if isinstance(grievance_id, str) else ""
        owner = owner_id.strip() if isinstance(owner_id, str) else ""
        clean_title = _redact_summary(title) if isinstance(title, str) else ""

        if not tid or not gid or not owner or not clean_title:
            raise ValueError(
                "task_id, grievance_id, title, department_id, owner_id, and deadline_utc are required."
            )
        dept = self._validate_department(department_id)
        deadline = _validate_utc_timestamp(deadline_utc, field_name="deadline_utc")
        created_ts = (
            _validate_utc_timestamp(created_at_utc, field_name="created_at_utc")
            if created_at_utc is not None
            else _utc_now_iso()
        )
        self._require_supervisor_or_admin(actor, dept)

        with self._lock:
            if tid in self._tasks:
                raise ValueError(f"Duplicate task_id: {tid!r}")

            unique_deps = tuple(dict.fromkeys(d.strip() for d in depends_on if d.strip()))
            for dep_id in unique_deps:
                if dep_id == tid:
                    raise TaskDependencyCycleError(f"Task {tid!r} cannot depend on itself.")
                if dep_id not in self._tasks:
                    raise ValueError(f"Unknown prerequisite task_id: {dep_id!r}")
                if self._tasks[dep_id].grievance_id != gid:
                    raise ValueError(
                        f"Prerequisite {dep_id!r} belongs to a different grievance than {gid!r}."
                    )

            if self._has_cycle_after_adding_unlocked(tid, unique_deps):
                raise TaskDependencyCycleError(
                    f"Adding dependencies {unique_deps!r} for task {tid!r} creates a cycle."
                )

            incomplete = [
                dep_id
                for dep_id in unique_deps
                if self._tasks[dep_id].status != TaskStatus.COMPLETED
            ]
            initial_status = TaskStatus.BLOCKED if incomplete else TaskStatus.READY
            clean_owner_role = owner_role.strip().upper() if owner_role else "OFFICER"
            if clean_owner_role not in {"OFFICER", "SUPERVISOR", "ADMIN"}:
                clean_owner_role = "OFFICER"

            record = _TaskRecord(
                task_id=tid,
                grievance_id=gid,
                title=clean_title,
                department_id=dept,
                owner_id=owner,
                owner_role=clean_owner_role,
                deadline_utc=deadline,
                is_required=bool(is_required),
                depends_on=unique_deps,
                status=initial_status,
                responsible_owner_id=owner,
                responsible_owner_role=clean_owner_role,
                responsible_department_id=dept,
                created_at_utc=created_ts,
            )
            self._tasks[tid] = record
            self._grievance_tasks.setdefault(gid, []).append(tid)
            actor_type, role_label = _actor_label(actor, dept)
            self._record_audit_event_unlocked(
                grievance_id=gid,
                task_id=tid,
                event_type="TASK_CREATED",
                actor_type=actor_type,
                summary_redacted=(
                    f"Task created by {role_label} for {dept} "
                    f"with initial status {initial_status.value}."
                ),
                occurred_at_utc=created_ts,
                metadata={
                    "department_id": dept,
                    "actor_role": role_label,
                    "status": initial_status.value,
                    "is_required": bool(is_required),
                    "depends_on": list(unique_deps),
                    "deadline_utc": deadline,
                },
            )
            return record.to_snapshot()

    def add_dependency(
        self,
        task_id: str,
        prerequisite_task_id: str,
        *,
        actor: AuthenticatedUserContext,
        occurred_at_utc: str | None = None,
    ) -> DepartmentTask:
        """Add a prerequisite edge to an existing task with multi-hop cycle rejection."""
        ts = (
            _validate_utc_timestamp(occurred_at_utc, field_name="occurred_at_utc")
            if occurred_at_utc is not None
            else _utc_now_iso()
        )
        with self._lock:
            task = self._get_record(task_id)
            prereq = self._get_record(prerequisite_task_id)
            self._require_supervisor_or_admin(actor, task.department_id)

            if task.status == TaskStatus.COMPLETED:
                raise ValueError(f"Cannot add dependencies to completed task {task_id!r}.")
            if prereq.grievance_id != task.grievance_id:
                raise ValueError(
                    f"Prerequisite {prerequisite_task_id!r} belongs to a different grievance than {task.grievance_id!r}."
                )
            if prerequisite_task_id == task_id:
                raise TaskDependencyCycleError(f"Task {task_id!r} cannot depend on itself.")
            if prerequisite_task_id in task.depends_on:
                return task.to_snapshot()

            candidate_deps = (*task.depends_on, prerequisite_task_id)
            if self._has_cycle_after_adding_unlocked(task_id, candidate_deps):
                raise TaskDependencyCycleError(
                    f"Adding dependency {prerequisite_task_id!r} -> {task_id!r} creates a cycle."
                )

            task.depends_on = candidate_deps
            if (
                prereq.status != TaskStatus.COMPLETED
                and task.status in (TaskStatus.READY, TaskStatus.IN_PROGRESS)
                and not task.transfers_locked
            ):
                task.status = TaskStatus.BLOCKED

            actor_type, role_label = _actor_label(actor, task.department_id)
            self._record_audit_event_unlocked(
                grievance_id=task.grievance_id,
                task_id=task.task_id,
                event_type="TASK_DEPENDENCY_ADDED",
                actor_type=actor_type,
                summary_redacted=(
                    f"Dependency on {prerequisite_task_id} added by {role_label} "
                    f"in {task.department_id}; task status is {task.status.value}."
                ),
                occurred_at_utc=ts,
                metadata={
                    "prerequisite_task_id": prerequisite_task_id,
                    "department_id": task.department_id,
                    "actor_role": role_label,
                    "status": task.status.value,
                },
            )
            return task.to_snapshot()

    def start_task(
        self,
        task_id: str,
        *,
        actor: AuthenticatedUserContext,
        occurred_at_utc: str | None = None,
    ) -> DepartmentTask:
        ts = (
            _validate_utc_timestamp(occurred_at_utc, field_name="occurred_at_utc")
            if occurred_at_utc is not None
            else _utc_now_iso()
        )
        with self._lock:
            task = self._get_record(task_id)
            self._require_staff_member_or_admin(actor, task.department_id)
            if task.status == TaskStatus.ESCALATED_LOOP_BLOCKED or task.transfers_locked:
                raise TaskTransferLockedError(
                    f"Task {task_id!r} is escalated and locked pending senior officer intervention."
                )
            blocking = self._incomplete_prerequisites_unlocked(task)
            if task.status == TaskStatus.BLOCKED or blocking:
                raise TaskBlockedError(
                    f"Task {task_id!r} is BLOCKED waiting for prerequisites: {', '.join(blocking)}."
                )
            if task.status == TaskStatus.COMPLETED:
                raise ValueError(f"Task {task_id!r} is already COMPLETED.")
            if task.status == TaskStatus.READY:
                task.status = TaskStatus.IN_PROGRESS
                actor_type, role_label = _actor_label(actor, task.department_id)
                self._record_audit_event_unlocked(
                    grievance_id=task.grievance_id,
                    task_id=task.task_id,
                    event_type="TASK_STARTED",
                    actor_type=actor_type,
                    summary_redacted=f"Task started by {role_label} in {task.department_id}.",
                    occurred_at_utc=ts,
                    metadata={
                        "department_id": task.department_id,
                        "actor_role": role_label,
                    },
                )
            return task.to_snapshot()

    def record_progress(
        self,
        task_id: str,
        progress_summary: str,
        *,
        actor: AuthenticatedUserContext,
        evidence_ref: str | None = None,
        occurred_at_utc: str | None = None,
    ) -> DepartmentTask:
        ts = (
            _validate_utc_timestamp(occurred_at_utc, field_name="occurred_at_utc")
            if occurred_at_utc is not None
            else _utc_now_iso()
        )
        with self._lock:
            task = self._get_record(task_id)
            self._require_staff_member_or_admin(actor, task.department_id)
            if task.status == TaskStatus.ESCALATED_LOOP_BLOCKED or task.transfers_locked:
                raise TaskTransferLockedError(
                    f"Task {task_id!r} is escalated and locked pending senior officer intervention."
                )
            blocking = self._incomplete_prerequisites_unlocked(task)
            if task.status == TaskStatus.BLOCKED or blocking:
                raise TaskBlockedError(
                    f"Cannot record progress on BLOCKED task {task_id!r}; waiting for: {', '.join(blocking)}."
                )
            if task.status == TaskStatus.COMPLETED:
                raise ValueError(f"Cannot record progress on completed task {task_id!r}.")
            summary = _redact_summary(progress_summary)
            if not summary:
                raise ValueError("progress_summary must be non-empty.")
            clean_ref = evidence_ref.strip() if evidence_ref and evidence_ref.strip() else None
            note = f"{summary} [ref:{clean_ref}]" if clean_ref else summary
            task.progress_notes = task.progress_notes + (note,)
            actor_type, role_label = _actor_label(actor, task.department_id)
            self._record_audit_event_unlocked(
                grievance_id=task.grievance_id,
                task_id=task.task_id,
                event_type="TASK_PROGRESS_RECORDED",
                actor_type=actor_type,
                summary_redacted=(
                    f"Progress recorded by {role_label} in {task.department_id}: {summary}"
                ),
                occurred_at_utc=ts,
                metadata={
                    "department_id": task.department_id,
                    "actor_role": role_label,
                    "has_evidence_ref": bool(clean_ref),
                },
            )
            return task.to_snapshot()

    def complete_task(
        self,
        task_id: str,
        completion_summary: str,
        *,
        actor: AuthenticatedUserContext,
        occurred_at_utc: str | None = None,
    ) -> tuple[str, ...]:
        ts = (
            _validate_utc_timestamp(occurred_at_utc, field_name="occurred_at_utc")
            if occurred_at_utc is not None
            else _utc_now_iso()
        )
        with self._lock:
            task = self._get_record(task_id)
            self._require_staff_member_or_admin(actor, task.department_id)
            if task.status == TaskStatus.ESCALATED_LOOP_BLOCKED or task.transfers_locked:
                raise TaskTransferLockedError(
                    f"Task {task_id!r} is escalated and locked pending senior officer intervention."
                )
            blocking = self._incomplete_prerequisites_unlocked(task)
            if task.status == TaskStatus.BLOCKED or blocking:
                raise TaskBlockedError(
                    f"Task {task_id!r} is BLOCKED waiting for prerequisites: {', '.join(blocking)}."
                )
            if task.status == TaskStatus.COMPLETED:
                return ()

            task.status = TaskStatus.COMPLETED
            task.completed_at_utc = ts
            summary = _redact_summary(completion_summary) or "Task completed."
            actor_type, role_label = _actor_label(actor, task.department_id)
            self._record_audit_event_unlocked(
                grievance_id=task.grievance_id,
                task_id=task.task_id,
                event_type="TASK_COMPLETED",
                actor_type=actor_type,
                summary_redacted=(
                    f"Task completed by {role_label} in {task.department_id}: {summary}"
                ),
                occurred_at_utc=ts,
                metadata={
                    "department_id": task.department_id,
                    "actor_role": role_label,
                },
            )

            unblocked: list[str] = []
            for sibling_id in self._grievance_tasks.get(task.grievance_id, []):
                sibling = self._tasks[sibling_id]
                if sibling.status != TaskStatus.BLOCKED or sibling.transfers_locked:
                    continue
                if not self._incomplete_prerequisites_unlocked(sibling):
                    sibling.status = TaskStatus.READY
                    unblocked.append(sibling.task_id)
                    self._record_audit_event_unlocked(
                        grievance_id=sibling.grievance_id,
                        task_id=sibling.task_id,
                        event_type="TASK_UNBLOCKED",
                        actor_type="AI_SYSTEM",
                        summary_redacted=(
                            f"Task unblocked and transitioned to READY after {task.task_id} completed."
                        ),
                        occurred_at_utc=ts,
                        metadata={
                            "unblocked_by_task_id": task.task_id,
                            "department_id": sibling.department_id,
                        },
                    )

            return tuple(sorted(unblocked))

    def _apply_transfer_update_unlocked(
        self,
        *,
        task_id: str,
        target_department_id: str,
        new_owner_id: str,
        new_owner_role: str,
        transfers_locked: bool | None = None,
        status: TaskStatus | None = None,
        human_intervention_required: bool | None = None,
        increment_transfer_leg: bool = False,
    ) -> DepartmentTask:
        record = self._get_record(task_id)
        record.department_id = target_department_id
        record.owner_id = new_owner_id
        record.owner_role = new_owner_role
        record.responsible_owner_id = new_owner_id
        record.responsible_owner_role = new_owner_role
        record.responsible_department_id = target_department_id
        if transfers_locked is not None:
            record.transfers_locked = transfers_locked
        if status is not None:
            record.status = status
        if human_intervention_required is not None:
            record.human_intervention_required = human_intervention_required
        if increment_transfer_leg:
            record.transfer_leg += 1
        return record.to_snapshot()

    def _escalate_loop_lock_unlocked(
        self,
        *,
        task_id: str,
        senior_owner_id: str,
        senior_department_id: str,
    ) -> DepartmentTask:
        record = self._get_record(task_id)
        record.transfers_locked = True
        record.status = TaskStatus.ESCALATED_LOOP_BLOCKED
        record.responsible_owner_id = senior_owner_id
        record.responsible_owner_role = "SUPERVISOR"
        record.responsible_department_id = senior_department_id
        record.human_intervention_required = True
        return record.to_snapshot()

    def flag_routing_change_for_grievance(
        self,
        *,
        event_id: str,
        grievance_id: str,
        previous_department_id: str,
        effective_department_id: str,
        policy_version: str,
        policy_revision: str,
        occurred_at_utc: str,
    ) -> int:
        """Idempotently flag open tasks when E01 policy routing changes (never auto-transfers/closes)."""
        ts = _validate_utc_timestamp(occurred_at_utc, field_name="occurred_at_utc")
        with self._lock:
            if event_id in self._reconciled_event_ids:
                return 0
            self._reconciled_event_ids.add(event_id)
            affected = 0
            for tid in self._grievance_tasks.get(grievance_id, []):
                record = self._tasks[tid]
                if record.status == TaskStatus.COMPLETED:
                    continue
                if record.department_id != previous_department_id:
                    continue
                record.human_intervention_required = True
                affected += 1
                self._record_audit_event_unlocked(
                    grievance_id=grievance_id,
                    task_id=record.task_id,
                    event_type="POLICY_ROUTING_CHANGE_FLAGGED",
                    actor_type="AI_SYSTEM",
                    summary_redacted=(
                        f"Policy routing changed {previous_department_id} -> {effective_department_id} "
                        f"({policy_version}); supervisor review required."
                    ),
                    occurred_at_utc=ts,
                    metadata={
                        "event_id": event_id,
                        "previous_department_id": previous_department_id,
                        "effective_department_id": effective_department_id,
                        "policy_version": policy_version,
                        "policy_revision": policy_revision,
                    },
                )
            return affected

    def can_close_grievance(self, grievance_id: str) -> GrievanceClosureGateResult:
        with self._lock:
            task_ids = self._grievance_tasks.get(grievance_id, [])
            tasks = [self._tasks[tid] for tid in task_ids]
            required = [t for t in tasks if t.is_required]

            if not tasks:
                return GrievanceClosureGateResult(
                    grievance_id=grievance_id,
                    can_close=True,
                    blocking_task_ids=(),
                    incomplete_required_count=0,
                    total_required_count=0,
                    reason="No linked departmental tasks blocking closure.",
                )

            blocking = tuple(
                sorted(t.task_id for t in required if t.status != TaskStatus.COMPLETED)
            )
            if blocking:
                return GrievanceClosureGateResult(
                    grievance_id=grievance_id,
                    can_close=False,
                    blocking_task_ids=blocking,
                    incomplete_required_count=len(blocking),
                    total_required_count=len(required),
                    reason=(
                        f"Grievance must remain open until required tasks complete: "
                        f"{', '.join(blocking)}."
                    ),
                )

            return GrievanceClosureGateResult(
                grievance_id=grievance_id,
                can_close=True,
                blocking_task_ids=(),
                incomplete_required_count=0,
                total_required_count=len(required),
                reason="All required departmental tasks are completed.",
            )

    def get_task_board(self, grievance_id: str) -> TaskBoard:
        with self._lock:
            tasks = [
                self._tasks[tid].to_snapshot()
                for tid in self._grievance_tasks.get(grievance_id, [])
            ]
            return TaskBoard(
                grievance_id=grievance_id,
                ready_tasks=tuple(t for t in tasks if t.status == TaskStatus.READY),
                blocked_tasks=tuple(t for t in tasks if t.status == TaskStatus.BLOCKED),
                in_progress_tasks=tuple(
                    t for t in tasks if t.status == TaskStatus.IN_PROGRESS
                ),
                completed_tasks=tuple(t for t in tasks if t.status == TaskStatus.COMPLETED),
                escalated_tasks=tuple(
                    t for t in tasks if t.status == TaskStatus.ESCALATED_LOOP_BLOCKED
                ),
                closure_gate=self.can_close_grievance(grievance_id),
            )


def build_burst_pipeline_demo(
    coordinator: DepartmentTaskCoordinator,
    *,
    actor: AuthenticatedUserContext,
    grievance_id: str = "GRV-BURST-PIPE-001",
) -> TaskBoard:
    """Create the canonical Extension 03 Burst Pipeline multi-department scenario."""
    coordinator.create_task(
        task_id=f"{grievance_id}-WATER",
        grievance_id=grievance_id,
        title="Repair burst drinking water pipeline",
        department_id="D002",
        owner_id="OFFICER-D002-01",
        deadline_utc="2026-06-05T18:00:00+00:00",
        actor=actor,
        is_required=True,
    )
    coordinator.create_task(
        task_id=f"{grievance_id}-ELEC",
        grievance_id=grievance_id,
        title="Inspect affected streetlight and wiring safety",
        department_id="D005",
        owner_id="OFFICER-D005-01",
        deadline_utc="2026-06-04T18:00:00+00:00",
        actor=actor,
        is_required=True,
    )
    coordinator.create_task(
        task_id=f"{grievance_id}-ROAD",
        grievance_id=grievance_id,
        title="Repair damaged road surface above pipeline",
        department_id="D001",
        owner_id="OFFICER-D001-01",
        deadline_utc="2026-06-08T18:00:00+00:00",
        actor=actor,
        is_required=True,
        depends_on=(f"{grievance_id}-WATER",),
    )
    return coordinator.get_task_board(grievance_id)
