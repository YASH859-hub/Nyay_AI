"""Transfer-loop detection and senior officer escalation (Extension 03).

Tracks append-only transfer history per task, validates genuine progress before
allowing return hand-offs, automatically blocks unchanged A -> B -> A loops,
locks further transfers, assigns an explicit responsible senior officer, and
emits redacted audit events.
"""
from __future__ import annotations

import datetime
import hashlib
from dataclasses import dataclass

from backend.app.intelligence.coordination.department_tasks import (
    DepartmentTask,
    DepartmentTaskCoordinator,
    TaskAuditEvent,
    TaskStatus,
    TaskTransferLockedError,
)
from backend.app.intelligence.orchestration.redaction import redact_text


@dataclass(frozen=True)
class TransferRecord:
    """Append-only history record of a single department transfer attempt."""

    transfer_id: str
    task_id: str
    grievance_id: str
    from_department_id: str
    to_department_id: str
    initiated_by: str
    reason: str
    meaningful_progress_recorded: bool
    progress_evidence_ref: str | None
    progress_fingerprint: str
    occurred_at_utc: str
    blocked: bool
    loop_detected: bool


@dataclass(frozen=True)
class LoopInterventionAlert:
    """Escalation alert raised when an unchanged hand-off loop is blocked."""

    alert_id: str
    grievance_id: str
    task_id: str
    loop_path: tuple[str, ...]
    blocked_transfer_to_department: str
    senior_officer_id: str
    senior_officer_role: str
    responsible_department_id: str
    human_intervention_required: bool
    reason: str
    created_at_utc: str


@dataclass(frozen=True)
class TransferResult:
    """Outcome of a department hand-off attempt."""

    accepted: bool
    loop_detected: bool
    transfer_blocked: bool
    record: TransferRecord
    intervention_alert: LoopInterventionAlert | None
    responsible_owner_id: str
    responsible_department_id: str
    audit_events: tuple[TaskAuditEvent, ...]


def _utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _progress_fingerprint(task: DepartmentTask, evidence_ref: str | None) -> str:
    ref_part = evidence_ref.strip() if evidence_ref else ""
    payload = "|".join((*task.progress_notes, ref_part)).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


class HandoffLoopDetector:
    """Tracks department transfer paths and halts unchanged hand-off loops."""

    def __init__(self, coordinator: DepartmentTaskCoordinator) -> None:
        self._coordinator = coordinator
        self._history: dict[str, list[TransferRecord]] = {}
        self._alerts: list[LoopInterventionAlert] = []
        self._progress_count_at_last_hop: dict[str, int] = {}
        self._used_evidence_refs: dict[str, set[str]] = {}

    @property
    def alerts(self) -> tuple[LoopInterventionAlert, ...]:
        return tuple(self._alerts)

    def get_transfer_history(self, task_id: str) -> tuple[TransferRecord, ...]:
        return tuple(self._history.get(task_id, []))

    def _visit_path(self, task_id: str, current_department_id: str) -> tuple[str, ...]:
        records = self._history.get(task_id, [])
        accepted = [r for r in records if not r.blocked]
        if not accepted:
            return (current_department_id,)
        path = [accepted[0].from_department_id]
        for rec in accepted:
            path.append(rec.to_department_id)
        return tuple(path)

    def transfer_task(
        self,
        *,
        task_id: str,
        to_department_id: str,
        initiated_by: str,
        reason: str,
        meaningful_progress_recorded: bool = False,
        progress_evidence_ref: str | None = None,
        new_owner_id: str | None = None,
        senior_officer_id: str = "SENIOR-D020",
        senior_department_id: str = "D020",
        occurred_at_utc: str | None = None,
    ) -> TransferResult:
        task = self._coordinator.get_task(task_id)
        target_dept = to_department_id.strip()
        actor = initiated_by.strip()
        clean_reason = redact_text(reason)[:240]

        if task.transfers_locked or task.status == TaskStatus.ESCALATED_LOOP_BLOCKED:
            raise TaskTransferLockedError(
                f"Transfers for task {task_id!r} are locked pending senior officer decision."
            )
        if task.status == TaskStatus.COMPLETED:
            raise ValueError(f"Cannot transfer completed task {task_id!r}.")
        if not target_dept or target_dept == task.department_id:
            raise ValueError("Target department must be non-empty and different from current department.")
        if not actor or not clean_reason:
            raise ValueError("initiated_by and reason are required.")

        now = occurred_at_utc or _utc_now_iso()
        source_dept = task.department_id
        history = self._history.setdefault(task_id, [])
        clean_ref = progress_evidence_ref.strip() if progress_evidence_ref else None
        fp = _progress_fingerprint(task, clean_ref)

        # Prevent gaming the boolean flag or replaying a stale evidence ref:
        # genuine progress requires meaningful_progress_recorded=True AND either
        # new coordinator-recorded progress notes since the immediately preceding hop
        # OR a fresh, previously unconsumed evidence reference (>= 4 chars).
        prev_hop_note_count = self._progress_count_at_last_hop.get(task_id, 0)
        has_new_notes = len(task.progress_notes) > prev_hop_note_count
        used_refs = self._used_evidence_refs.setdefault(task_id, set())
        has_fresh_ref = bool(clean_ref) and len(clean_ref) >= 4 and clean_ref not in used_refs
        verified_progress = bool(meaningful_progress_recorded) and (has_new_notes or has_fresh_ref)

        prior_path = self._visit_path(task_id, source_dept)
        revisiting_department = target_dept in prior_path
        is_loop = revisiting_department and not verified_progress

        transfer_seq = len(history) + 1
        transfer_id = f"TRF-{hashlib.sha256(f'{task_id}|{transfer_seq}|{source_dept}|{target_dept}'.encode('utf-8')).hexdigest()[:10].upper()}"

        emitted_events: list[TaskAuditEvent] = []
        if is_loop:
            loop_path = (*prior_path, target_dept)
            record = TransferRecord(
                transfer_id=transfer_id,
                task_id=task_id,
                grievance_id=task.grievance_id,
                from_department_id=source_dept,
                to_department_id=target_dept,
                initiated_by=actor,
                reason=clean_reason,
                meaningful_progress_recorded=False,
                progress_evidence_ref=clean_ref,
                progress_fingerprint=fp,
                occurred_at_utc=now,
                blocked=True,
                loop_detected=True,
            )
            history.append(record)

            task.transfers_locked = True
            task.status = TaskStatus.ESCALATED_LOOP_BLOCKED
            task.responsible_owner_id = senior_officer_id
            task.responsible_owner_role = "SENIOR_OFFICER"
            task.responsible_department_id = senior_department_id
            task.human_intervention_required = True

            alert_id = f"ALT-LOOP-{hashlib.sha256(f'{task_id}|{transfer_id}'.encode('utf-8')).hexdigest()[:10].upper()}"
            alert = LoopInterventionAlert(
                alert_id=alert_id,
                grievance_id=task.grievance_id,
                task_id=task_id,
                loop_path=loop_path,
                blocked_transfer_to_department=target_dept,
                senior_officer_id=senior_officer_id,
                senior_officer_role="SENIOR_OFFICER",
                responsible_department_id=senior_department_id,
                human_intervention_required=True,
                reason=(
                    f"Unchanged hand-off loop detected ({' -> '.join(loop_path)}). "
                    f"Further transfers blocked; escalated to {senior_officer_id}."
                ),
                created_at_utc=now,
            )
            self._alerts.append(alert)

            emitted_events.append(
                self._coordinator.record_audit_event(
                    grievance_id=task.grievance_id,
                    task_id=task_id,
                    event_type="TRANSFER_LOOP_DETECTED",
                    actor_type="AI_SYSTEM",
                    summary_redacted=f"Loop detected on path {' -> '.join(loop_path)} without meaningful progress.",
                    occurred_at_utc=now,
                    metadata={"transfer_id": transfer_id, "loop_path": list(loop_path)},
                )
            )
            emitted_events.append(
                self._coordinator.record_audit_event(
                    grievance_id=task.grievance_id,
                    task_id=task_id,
                    event_type="TRANSFER_BLOCKED",
                    actor_type="AI_SYSTEM",
                    summary_redacted=f"Blocked transfer {source_dept} -> {target_dept}; transfers locked.",
                    occurred_at_utc=now,
                    metadata={"transfer_id": transfer_id, "from": source_dept, "to": target_dept},
                )
            )
            emitted_events.append(
                self._coordinator.record_audit_event(
                    grievance_id=task.grievance_id,
                    task_id=task_id,
                    event_type="SENIOR_OFFICER_ESCALATED",
                    actor_type="AI_SYSTEM",
                    summary_redacted=f"Escalated task to senior officer {senior_officer_id} ({senior_department_id}).",
                    occurred_at_utc=now,
                    metadata={"alert_id": alert_id, "senior_officer_id": senior_officer_id},
                )
            )
            emitted_events.append(
                self._coordinator.record_audit_event(
                    grievance_id=task.grievance_id,
                    task_id=task_id,
                    event_type="RESPONSIBLE_OWNER_ASSIGNED",
                    actor_type="AI_SYSTEM",
                    summary_redacted=(
                        f"Assigned explicit responsible owner {senior_officer_id} "
                        f"({senior_department_id}) for human intervention."
                    ),
                    occurred_at_utc=now,
                    metadata={
                        "responsible_owner_id": senior_officer_id,
                        "responsible_department_id": senior_department_id,
                    },
                )
            )

            return TransferResult(
                accepted=False,
                loop_detected=True,
                transfer_blocked=True,
                record=record,
                intervention_alert=alert,
                responsible_owner_id=senior_officer_id,
                responsible_department_id=senior_department_id,
                audit_events=tuple(emitted_events),
            )

        # Accepted transfer
        self._progress_count_at_last_hop[task_id] = len(task.progress_notes)
        if verified_progress and clean_ref:
            used_refs.add(clean_ref)
        next_owner = (
            new_owner_id.strip()
            if new_owner_id and new_owner_id.strip()
            else f"DUTY-OFFICER-{target_dept}"
        )
        record = TransferRecord(
            transfer_id=transfer_id,
            task_id=task_id,
            grievance_id=task.grievance_id,
            from_department_id=source_dept,
            to_department_id=target_dept,
            initiated_by=actor,
            reason=clean_reason,
            meaningful_progress_recorded=verified_progress,
            progress_evidence_ref=clean_ref,
            progress_fingerprint=fp,
            occurred_at_utc=now,
            blocked=False,
            loop_detected=False,
        )
        history.append(record)
        task.department_id = target_dept
        task.owner_id = next_owner
        task.responsible_owner_id = next_owner
        task.responsible_department_id = target_dept
        emitted_events.append(
            self._coordinator.record_audit_event(
                grievance_id=task.grievance_id,
                task_id=task_id,
                event_type="TRANSFER_RECORDED",
                actor_type="STAFF",
                summary_redacted=f"Task transferred {source_dept} -> {target_dept} by {actor}: {clean_reason}",
                occurred_at_utc=now,
                metadata={
                    "transfer_id": transfer_id,
                    "from": source_dept,
                    "to": target_dept,
                    "meaningful_progress_recorded": verified_progress,
                },
            )
        )
        return TransferResult(
            accepted=True,
            loop_detected=False,
            transfer_blocked=False,
            record=record,
            intervention_alert=None,
            responsible_owner_id=next_owner,
            responsible_department_id=target_dept,
            audit_events=tuple(emitted_events),
        )

    def senior_officer_assign_owner(
        self,
        *,
        task_id: str,
        senior_officer_id: str,
        target_department_id: str,
        new_owner_id: str,
        decision_reason: str,
        occurred_at_utc: str | None = None,
    ) -> DepartmentTask:
        """Allow the designated senior officer to resolve a loop lock and assign an owner."""
        task = self._coordinator.get_task(task_id)
        senior_id = senior_officer_id.strip()
        target_dept = target_department_id.strip()
        owner_id = new_owner_id.strip()
        clean_reason = redact_text(decision_reason)[:240]

        if not senior_id or not target_dept or not owner_id or not clean_reason:
            raise ValueError(
                "senior_officer_id, target_department_id, new_owner_id, and decision_reason are required."
            )
        if task.status == TaskStatus.COMPLETED:
            raise ValueError(f"Cannot reassign completed task {task_id!r}.")
        if (
            task.transfers_locked
            and task.responsible_owner_id
            and senior_id != task.responsible_owner_id
        ):
            raise PermissionError(
                f"Only designated senior officer {task.responsible_owner_id!r} may unlock task {task_id!r}."
            )

        task.department_id = target_dept
        task.owner_id = owner_id
        task.owner_role = "OFFICER"
        task.responsible_owner_id = owner_id
        task.responsible_owner_role = "OFFICER"
        task.responsible_department_id = target_dept
        task.transfers_locked = False
        task.human_intervention_required = False
        self._progress_count_at_last_hop[task_id] = len(task.progress_notes)
        task.status = (
            TaskStatus.BLOCKED
            if self._coordinator.incomplete_prerequisites(task)
            else TaskStatus.READY
        )
        self._coordinator.record_audit_event(
            grievance_id=task.grievance_id,
            task_id=task_id,
            event_type="SENIOR_OFFICER_DECISION",
            actor_type="SENIOR_OFFICER",
            summary_redacted=(
                f"Senior officer {senior_id} assigned {owner_id} "
                f"({target_dept}) and unlocked task to {task.status.value}: {clean_reason}"
            ),
            occurred_at_utc=occurred_at_utc,
            metadata={
                "senior_officer_id": senior_id,
                "new_owner_id": owner_id,
                "target_department_id": target_dept,
                "new_status": task.status.value,
            },
        )
        return task
