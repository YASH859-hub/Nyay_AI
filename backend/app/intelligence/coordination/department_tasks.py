"""Linked departmental tasks with dependency DAG and closure gating (Extension 03).

Supports one parent grievance coordinating multiple departments in parallel or
sequentially, independent deadlines and owners, automatic unblocking when
prerequisites complete, cycle detection, redacted audit events, and mandatory
required-task completion before parent grievance closure.
"""
from __future__ import annotations

import datetime
import hashlib
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from backend.app.intelligence.orchestration.redaction import (
    redact_text,
    sanitize_trace_metadata,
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
    """Raised when attempting to start or complete a task with incomplete prerequisites."""


class TaskTransferLockedError(RuntimeError):
    """Raised when acting on or transferring a task locked by loop detection."""


@dataclass(frozen=True)
class TaskAuditEvent:
    """Append-only redacted audit event emitted for task and hand-off operations."""

    event_id: str
    grievance_id: str
    task_id: str
    event_type: str
    actor_type: str  # "AI_SYSTEM" | "STAFF" | "SENIOR_OFFICER"
    summary_redacted: str
    occurred_at_utc: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class DepartmentTask:
    """Mutable coordinator-managed task entity linked under one parent grievance."""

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
    created_at_utc: str = ""
    completed_at_utc: str | None = None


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
    """Deterministic snapshot of all linked tasks under one grievance."""

    grievance_id: str
    ready_tasks: tuple[DepartmentTask, ...]
    blocked_tasks: tuple[DepartmentTask, ...]
    in_progress_tasks: tuple[DepartmentTask, ...]
    completed_tasks: tuple[DepartmentTask, ...]
    escalated_tasks: tuple[DepartmentTask, ...]
    closure_gate: GrievanceClosureGateResult


def _utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _redact_summary(text: str, max_len: int = 240) -> str:
    return redact_text(str(text))[:max_len]


def _validate_iso_timestamp(value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("deadline_utc must be a non-empty ISO-8601 timestamp.")
    try:
        datetime.datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"Invalid ISO-8601 deadline_utc: {value!r}") from exc
    return cleaned


def _make_event_id(grievance_id: str, task_id: str, event_type: str, seq: int) -> str:
    digest = hashlib.sha256(
        f"{grievance_id}|{task_id}|{event_type}|{seq}".encode("utf-8")
    ).hexdigest()[:12]
    return f"TSK-AUD-{digest.upper()}"


class DepartmentTaskCoordinator:
    """In-memory deterministic coordinator for linked multi-department grievance tasks."""

    def __init__(self) -> None:
        self._tasks: dict[str, DepartmentTask] = {}
        self._grievance_tasks: dict[str, list[str]] = {}
        self._audit_events: list[TaskAuditEvent] = []

    @property
    def audit_events(self) -> tuple[TaskAuditEvent, ...]:
        return tuple(self._audit_events)

    def get_task(self, task_id: str) -> DepartmentTask:
        if task_id not in self._tasks:
            raise KeyError(f"Unknown task_id: {task_id!r}")
        return self._tasks[task_id]

    def get_audit_events(
        self,
        *,
        grievance_id: str | None = None,
        task_id: str | None = None,
    ) -> tuple[TaskAuditEvent, ...]:
        return tuple(
            ev
            for ev in self._audit_events
            if (grievance_id is None or ev.grievance_id == grievance_id)
            and (task_id is None or ev.task_id == task_id)
        )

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
        seq = len(self._audit_events) + 1
        event = TaskAuditEvent(
            event_id=_make_event_id(grievance_id, task_id, event_type, seq),
            grievance_id=grievance_id,
            task_id=task_id,
            event_type=event_type,
            actor_type=actor_type,
            summary_redacted=_redact_summary(summary_redacted),
            occurred_at_utc=occurred_at_utc or _utc_now_iso(),
            metadata=sanitize_trace_metadata(metadata),
        )
        self._audit_events.append(event)
        return event

    def _has_cycle_after_adding(self, new_task_id: str, depends_on: tuple[str, ...]) -> bool:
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

    def incomplete_prerequisites(self, task: DepartmentTask) -> tuple[str, ...]:
        return tuple(
            dep_id
            for dep_id in task.depends_on
            if self._tasks[dep_id].status != TaskStatus.COMPLETED
        )

    def create_task(
        self,
        *,
        task_id: str,
        grievance_id: str,
        title: str,
        department_id: str,
        owner_id: str,
        deadline_utc: str,
        owner_role: str = "OFFICER",
        is_required: bool = True,
        depends_on: tuple[str, ...] = (),
        created_at_utc: str | None = None,
    ) -> DepartmentTask:
        tid = task_id.strip()
        gid = grievance_id.strip()
        dept = department_id.strip()
        owner = owner_id.strip()
        deadline = deadline_utc.strip()
        clean_title = title.strip()

        if not tid or not gid or not dept or not owner or not deadline or not clean_title:
            raise ValueError(
                "task_id, grievance_id, title, department_id, owner_id, and deadline_utc are required."
            )
        deadline = _validate_iso_timestamp(deadline)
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

        if self._has_cycle_after_adding(tid, unique_deps):
            raise TaskDependencyCycleError(
                f"Adding dependencies {unique_deps!r} for task {tid!r} creates a cycle."
            )

        incomplete = [
            dep_id
            for dep_id in unique_deps
            if self._tasks[dep_id].status != TaskStatus.COMPLETED
        ]
        initial_status = TaskStatus.BLOCKED if incomplete else TaskStatus.READY
        now = created_at_utc or _utc_now_iso()

        task = DepartmentTask(
            task_id=tid,
            grievance_id=gid,
            title=clean_title,
            department_id=dept,
            owner_id=owner,
            owner_role=owner_role.strip() or "OFFICER",
            deadline_utc=deadline,
            is_required=is_required,
            depends_on=unique_deps,
            status=initial_status,
            responsible_owner_id=owner,
            responsible_owner_role=owner_role.strip() or "OFFICER",
            responsible_department_id=dept,
            created_at_utc=now,
        )
        self._tasks[tid] = task
        self._grievance_tasks.setdefault(gid, []).append(tid)
        self.record_audit_event(
            grievance_id=gid,
            task_id=tid,
            event_type="TASK_CREATED",
            actor_type="AI_SYSTEM",
            summary_redacted=f"Task created for {dept} with initial status {initial_status.value}.",
            occurred_at_utc=now,
            metadata={
                "department_id": dept,
                "status": initial_status.value,
                "is_required": is_required,
                "depends_on": list(unique_deps),
                "deadline_utc": deadline,
            },
        )
        return task

    def add_dependency(
        self,
        task_id: str,
        prerequisite_task_id: str,
        *,
        occurred_at_utc: str | None = None,
    ) -> DepartmentTask:
        """Add a prerequisite edge to an existing task with multi-hop cycle rejection."""
        task = self.get_task(task_id)
        prereq = self.get_task(prerequisite_task_id)
        if task.status == TaskStatus.COMPLETED:
            raise ValueError(f"Cannot add dependencies to completed task {task_id!r}.")
        if prereq.grievance_id != task.grievance_id:
            raise ValueError(
                f"Prerequisite {prerequisite_task_id!r} belongs to a different grievance than {task.grievance_id!r}."
            )
        if prerequisite_task_id == task_id:
            raise TaskDependencyCycleError(f"Task {task_id!r} cannot depend on itself.")
        if prerequisite_task_id in task.depends_on:
            return task

        candidate_deps = (*task.depends_on, prerequisite_task_id)
        if self._has_cycle_after_adding(task_id, candidate_deps):
            raise TaskDependencyCycleError(
                f"Adding dependency {prerequisite_task_id!r} -> {task_id!r} creates a cycle."
            )

        task.depends_on = candidate_deps
        if (
            prereq.status != TaskStatus.COMPLETED
            and task.status == TaskStatus.READY
            and not task.transfers_locked
        ):
            task.status = TaskStatus.BLOCKED

        self.record_audit_event(
            grievance_id=task.grievance_id,
            task_id=task.task_id,
            event_type="TASK_DEPENDENCY_ADDED",
            actor_type="AI_SYSTEM",
            summary_redacted=(
                f"Added dependency on {prerequisite_task_id}; task status is {task.status.value}."
            ),
            occurred_at_utc=occurred_at_utc,
            metadata={
                "prerequisite_task_id": prerequisite_task_id,
                "status": task.status.value,
            },
        )
        return task

    def start_task(
        self,
        task_id: str,
        actor_id: str,
        *,
        occurred_at_utc: str | None = None,
    ) -> DepartmentTask:
        actor = actor_id.strip()
        if not actor:
            raise ValueError("actor_id is required.")
        task = self.get_task(task_id)
        if task.status == TaskStatus.ESCALATED_LOOP_BLOCKED or task.transfers_locked:
            raise TaskTransferLockedError(
                f"Task {task_id!r} is escalated and locked pending senior officer intervention."
            )
        if task.status == TaskStatus.BLOCKED:
            blocking = self.incomplete_prerequisites(task)
            raise TaskBlockedError(
                f"Task {task_id!r} is BLOCKED waiting for prerequisites: {', '.join(blocking)}."
            )
        if task.status == TaskStatus.COMPLETED:
            raise ValueError(f"Task {task_id!r} is already COMPLETED.")
        if task.status == TaskStatus.READY:
            task.status = TaskStatus.IN_PROGRESS
            self.record_audit_event(
                grievance_id=task.grievance_id,
                task_id=task.task_id,
                event_type="TASK_STARTED",
                actor_type="STAFF",
                summary_redacted=f"Task started by {actor} in {task.department_id}.",
                occurred_at_utc=occurred_at_utc,
                metadata={"department_id": task.department_id},
            )
        return task

    def record_progress(
        self,
        task_id: str,
        actor_id: str,
        progress_summary: str,
        *,
        evidence_ref: str | None = None,
        occurred_at_utc: str | None = None,
    ) -> DepartmentTask:
        actor = actor_id.strip()
        if not actor:
            raise ValueError("actor_id is required.")
        task = self.get_task(task_id)
        if task.status == TaskStatus.COMPLETED:
            raise ValueError(f"Cannot record progress on completed task {task_id!r}.")
        summary = _redact_summary(progress_summary)
        if not summary:
            raise ValueError("progress_summary must be non-empty.")
        clean_ref = evidence_ref.strip() if evidence_ref and evidence_ref.strip() else None
        note = f"{summary} [ref:{clean_ref}]" if clean_ref else summary
        task.progress_notes = task.progress_notes + (note,)
        self.record_audit_event(
            grievance_id=task.grievance_id,
            task_id=task.task_id,
            event_type="TASK_PROGRESS_RECORDED",
            actor_type="STAFF",
            summary_redacted=f"Progress recorded by {actor} in {task.department_id}: {summary}",
            occurred_at_utc=occurred_at_utc,
            metadata={
                "department_id": task.department_id,
                "has_evidence_ref": bool(clean_ref),
            },
        )
        return task

    def complete_task(
        self,
        task_id: str,
        actor_id: str,
        completion_summary: str,
        *,
        occurred_at_utc: str | None = None,
    ) -> tuple[str, ...]:
        actor = actor_id.strip()
        if not actor:
            raise ValueError("actor_id is required.")
        task = self.get_task(task_id)
        if task.status == TaskStatus.ESCALATED_LOOP_BLOCKED or task.transfers_locked:
            raise TaskTransferLockedError(
                f"Task {task_id!r} is escalated and locked pending senior officer intervention."
            )
        if task.status == TaskStatus.BLOCKED:
            blocking = self.incomplete_prerequisites(task)
            raise TaskBlockedError(
                f"Task {task_id!r} is BLOCKED waiting for prerequisites: {', '.join(blocking)}."
            )
        if task.status == TaskStatus.COMPLETED:
            return ()

        now = occurred_at_utc or _utc_now_iso()
        task.status = TaskStatus.COMPLETED
        task.completed_at_utc = now
        summary = _redact_summary(completion_summary) or "Task completed."
        self.record_audit_event(
            grievance_id=task.grievance_id,
            task_id=task.task_id,
            event_type="TASK_COMPLETED",
            actor_type="STAFF",
            summary_redacted=f"Task completed by {actor} in {task.department_id}: {summary}",
            occurred_at_utc=now,
            metadata={"department_id": task.department_id},
        )

        unblocked: list[str] = []
        for sibling_id in self._grievance_tasks.get(task.grievance_id, []):
            sibling = self._tasks[sibling_id]
            if sibling.status != TaskStatus.BLOCKED or sibling.transfers_locked:
                continue
            if not self.incomplete_prerequisites(sibling):
                sibling.status = TaskStatus.READY
                unblocked.append(sibling.task_id)
                self.record_audit_event(
                    grievance_id=sibling.grievance_id,
                    task_id=sibling.task_id,
                    event_type="TASK_UNBLOCKED",
                    actor_type="AI_SYSTEM",
                    summary_redacted=(
                        f"Task unblocked and transitioned to READY after {task.task_id} completed."
                    ),
                    occurred_at_utc=now,
                    metadata={
                        "unblocked_by_task_id": task.task_id,
                        "department_id": sibling.department_id,
                    },
                )

        return tuple(sorted(unblocked))

    def can_close_grievance(self, grievance_id: str) -> GrievanceClosureGateResult:
        task_ids = self._grievance_tasks.get(grievance_id, [])
        tasks = [self._tasks[tid] for tid in task_ids]
        required = [t for t in tasks if t.is_required]

        if not tasks:
            return GrievanceClosureGateResult(
                grievance_id=grievance_id,
                can_close=False,
                blocking_task_ids=(),
                incomplete_required_count=0,
                total_required_count=0,
                reason="No linked departmental tasks exist for this grievance.",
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
        tasks = [self._tasks[tid] for tid in self._grievance_tasks.get(grievance_id, [])]
        return TaskBoard(
            grievance_id=grievance_id,
            ready_tasks=tuple(t for t in tasks if t.status == TaskStatus.READY),
            blocked_tasks=tuple(t for t in tasks if t.status == TaskStatus.BLOCKED),
            in_progress_tasks=tuple(t for t in tasks if t.status == TaskStatus.IN_PROGRESS),
            completed_tasks=tuple(t for t in tasks if t.status == TaskStatus.COMPLETED),
            escalated_tasks=tuple(
                t for t in tasks if t.status == TaskStatus.ESCALATED_LOOP_BLOCKED
            ),
            closure_gate=self.can_close_grievance(grievance_id),
        )


def build_burst_pipeline_demo(
    coordinator: DepartmentTaskCoordinator,
    *,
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
        is_required=True,
    )
    coordinator.create_task(
        task_id=f"{grievance_id}-ELEC",
        grievance_id=grievance_id,
        title="Inspect affected streetlight and wiring safety",
        department_id="D005",
        owner_id="OFFICER-D005-01",
        deadline_utc="2026-06-04T18:00:00+00:00",
        is_required=True,
    )
    coordinator.create_task(
        task_id=f"{grievance_id}-ROAD",
        grievance_id=grievance_id,
        title="Repair damaged road surface above pipeline",
        department_id="D001",
        owner_id="OFFICER-D001-01",
        deadline_utc="2026-06-08T18:00:00+00:00",
        is_required=True,
        depends_on=(f"{grievance_id}-WATER",),
    )
    return coordinator.get_task_board(grievance_id)
