"""Pydantic v2 API schemas for Extension 03 departmental tasks & hand-off loop protection."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


TaskStatusLiteral = Literal[
    "READY",
    "BLOCKED",
    "IN_PROGRESS",
    "COMPLETED",
    "ESCALATED_LOOP_BLOCKED",
]
TransferEntryTypeLiteral = Literal[
    "TRANSFER",
    "SENIOR_REASSIGNMENT",
    "POLICY_RECONCILIATION",
]


def _require_tz_aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Timestamp must include an explicit UTC timezone offset.")
    return value


class DepartmentTaskCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    task_key: str = Field(min_length=1, max_length=120)
    title: str = Field(min_length=1, max_length=240)
    department_id: str = Field(min_length=1, max_length=64)
    owner_user_id: UUID
    deadline_at: datetime
    is_required: bool = True
    prerequisite_task_ids: tuple[UUID, ...] = ()

    @field_validator("deadline_at")
    @classmethod
    def _validate_deadline_tz(cls, v: datetime) -> datetime:
        return _require_tz_aware(v)


class TaskDependencyAddRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    prerequisite_task_id: UUID


class TaskProgressCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    summary: str = Field(min_length=1, max_length=500)
    evidence_attachment_id: UUID | None = None
    progress_kind: Literal["NOTE", "MILESTONE", "INSPECTION_OUTCOME"] = "MILESTONE"


class TaskCompleteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    completion_summary: str = Field(min_length=1, max_length=500)


class TaskTransferRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    to_department_id: str = Field(min_length=1, max_length=64)
    reason: str = Field(min_length=1, max_length=500)
    new_owner_user_id: UUID
    progress_evidence_attachment_id: UUID | None = None


class TaskSeniorReassignRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    target_department_id: str = Field(min_length=1, max_length=64)
    new_owner_user_id: UUID
    decision_reason: str = Field(min_length=1, max_length=500)


class DepartmentTaskResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    task_key: str
    grievance_id: UUID
    title_redacted: str
    department_id: str
    owner_user_id: UUID
    owner_role: str
    deadline_at: datetime
    is_required: bool
    status: TaskStatusLiteral
    transfers_locked: bool
    responsible_owner_user_id: UUID | None
    responsible_owner_role: str | None
    responsible_department_id: str | None
    human_intervention_required: bool
    progress_count: int
    transfer_leg_sequence: int
    version: int
    prerequisite_task_ids: tuple[UUID, ...]
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None


class GrievanceClosureGateResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    grievance_id: UUID
    can_close: bool
    blocking_task_ids: tuple[UUID, ...]
    incomplete_required_count: int
    total_required_count: int
    reason: str


class TaskBoardResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    grievance_id: UUID
    ready_tasks: tuple[DepartmentTaskResponse, ...]
    blocked_tasks: tuple[DepartmentTaskResponse, ...]
    in_progress_tasks: tuple[DepartmentTaskResponse, ...]
    completed_tasks: tuple[DepartmentTaskResponse, ...]
    escalated_tasks: tuple[DepartmentTaskResponse, ...]
    closure_gate: GrievanceClosureGateResponse


class TaskCompleteResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    task: DepartmentTaskResponse
    unblocked_task_ids: tuple[UUID, ...]


class TaskTransferHistoryItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    task_id: UUID
    grievance_id: UUID
    sequence_no: int
    transfer_leg: int
    entry_type: TransferEntryTypeLiteral
    from_department_id: str
    to_department_id: str
    actor_role: str
    reason_redacted: str
    meaningful_progress_verified: bool
    progress_evidence_attachment_id: UUID | None
    blocked: bool
    loop_detected: bool
    loop_path: tuple[str, ...] | None
    occurred_at: datetime


class TaskTransferResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    accepted: bool
    loop_detected: bool
    transfer_blocked: bool
    record: TaskTransferHistoryItem
    task: DepartmentTaskResponse


class TaskTransferHistoryListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    task_id: UUID
    items: tuple[TaskTransferHistoryItem, ...]


class TaskAuditEventItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    grievance_id: UUID
    task_id: UUID
    event_type: str
    actor_type: str
    summary_redacted: str
    metadata: dict[str, Any]
    occurred_at: datetime


class TaskAuditEventListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    items: tuple[TaskAuditEventItem, ...]
