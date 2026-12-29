"""Transfer-loop detection and senior officer escalation (Extension 03).

Tracks append-only transfer history per task, requires verified progress notes
or verified evidence attachments before allowing return hand-offs, automatically
blocks unchanged A -> B -> A loops, locks further transfers, enforces
server-verified authorization, records explicit SENIOR_REASSIGNMENT legs, and
emits PII-free redacted audit events.
"""
from __future__ import annotations

import datetime
import hashlib
import itertools
import threading
from collections.abc import Callable
from dataclasses import dataclass

from backend.app.intelligence.coordination.department_tasks import (
    DepartmentTask,
    DepartmentTaskCoordinator,
    TaskAuditEvent,
    TaskStatus,
    TaskTransferLockedError,
    _actor_label,
    _utc_now_iso,
    _validate_utc_timestamp,
)
from backend.app.intelligence.orchestration.redaction import redact_text
from backend.app.schemas.auth import AuthenticatedUserContext


EvidenceVerifier = Callable[[str, str], bool]


@dataclass(frozen=True)
class TransferRecord:
    """Append-only history record of a single department transfer or senior reassignment."""

    transfer_id: str
    task_id: str
    grievance_id: str
    entry_type: str  # "TRANSFER" | "SENIOR_REASSIGNMENT"
    transfer_leg: int
    from_department_id: str
    to_department_id: str
    actor_role: str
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


def _progress_fingerprint(task: DepartmentTask, evidence_ref: str | None) -> str:
    ref_part = evidence_ref.strip() if evidence_ref else ""
    payload = "|".join((*task.progress_notes, ref_part)).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


class HandoffLoopDetector:
    """Thread-safe tracker of department transfer legs and unchanged hand-off loops."""

    def __init__(
        self,
        coordinator: DepartmentTaskCoordinator,
        *,
        evidence_verifier: EvidenceVerifier | None = None,
    ) -> None:
        self._coordinator = coordinator
        self._evidence_verifier = evidence_verifier
        self._lock = threading.RLock()
        self._history: dict[str, list[TransferRecord]] = {}
        self._alerts: list[LoopInterventionAlert] = []
        self._progress_count_at_last_hop: dict[str, int] = {}
        self._used_evidence_refs: dict[str, set[str]] = {}
        self._transfer_seq = itertools.count(1)

    @property
    def alerts(self) -> tuple[LoopInterventionAlert, ...]:
        with self._lock:
            return tuple(self._alerts)

    def get_transfer_history(self, task_id: str) -> tuple[TransferRecord, ...]:
        with self._lock:
            return tuple(self._history.get(task_id, []))

    def _visit_path_unlocked(
        self,
        task_id: str,
        current_department_id: str,
        transfer_leg: int,
    ) -> tuple[str, ...]:
        records = self._history.get(task_id, [])
        accepted_in_leg = [
            r
            for r in records
            if r.transfer_leg == transfer_leg
            and r.entry_type == "TRANSFER"
            and not r.blocked
        ]
        if not accepted_in_leg:
            return (current_department_id,)
        path = [accepted_in_leg[0].from_department_id]
        for rec in accepted_in_leg:
            path.append(rec.to_department_id)
        return tuple(path)

    def transfer_task(
        self,
        *,
        task_id: str,
        to_department_id: str,
        actor: AuthenticatedUserContext,
        reason: str,
        meaningful_progress_recorded: bool = False,
        progress_evidence_ref: str | None = None,
        new_owner_id: str | None = None,
        senior_officer_id: str = "SENIOR-D020",
        senior_department_id: str = "D020",
        occurred_at_utc: str | None = None,
    ) -> TransferResult:
        ts = (
            _validate_utc_timestamp(occurred_at_utc, field_name="occurred_at_utc")
            if occurred_at_utc is not None
            else _utc_now_iso()
        )
        clean_reason = redact_text(reason).strip()[:240]
        if not clean_reason:
            raise ValueError("reason is required.")

        with self._lock, self._coordinator._lock:
            record_state = self._coordinator._get_record(task_id)
            task = record_state.to_snapshot()
            self._coordinator._require_staff_member_or_admin(actor, task.department_id)
            target_dept = self._coordinator._validate_department(
                to_department_id,
                field_name="to_department_id",
            )
            esc_dept = self._coordinator._validate_department(
                senior_department_id,
                field_name="senior_department_id",
            )

            if task.transfers_locked or task.status == TaskStatus.ESCALATED_LOOP_BLOCKED:
                raise TaskTransferLockedError(
                    f"Transfers for task {task_id!r} are locked pending senior officer decision."
                )
            if task.status == TaskStatus.COMPLETED:
                raise ValueError(f"Cannot transfer completed task {task_id!r}.")
            if target_dept == task.department_id:
                raise ValueError(
                    "Target department must be non-empty and different from current department."
                )

            source_dept = task.department_id
            actor_type, role_label = _actor_label(actor, source_dept)
            history = self._history.setdefault(task_id, [])
            clean_ref = (
                progress_evidence_ref.strip()
                if progress_evidence_ref and progress_evidence_ref.strip()
                else None
            )
            fp = _progress_fingerprint(task, clean_ref)

            # Strict anti-gaming verification:
            # - A bare boolean meaningful_progress_recorded=True is NEVER sufficient.
            # - Arbitrary unverified strings (e.g. "xxxx") are NEVER sufficient.
            # Verified progress requires EITHER a real progress note recorded since
            # the immediately preceding hop OR a fresh evidence reference verified by
            # the trusted evidence_verifier callback (e.g., DB attachment lookup).
            prev_hop_note_count = self._progress_count_at_last_hop.get(task_id, 0)
            has_new_notes = len(task.progress_notes) > prev_hop_note_count
            used_refs = self._used_evidence_refs.setdefault(task_id, set())
            has_verified_ref = (
                clean_ref is not None
                and clean_ref not in used_refs
                and self._evidence_verifier is not None
                and bool(self._evidence_verifier(task.grievance_id, clean_ref))
            )
            verified_progress = bool(has_new_notes or has_verified_ref)

            prior_path = self._visit_path_unlocked(task_id, source_dept, task.transfer_leg)
            revisiting_department = target_dept in prior_path
            is_loop = revisiting_department and not verified_progress

            seq = next(self._transfer_seq)
            transfer_id = (
                f"TRF-{hashlib.sha256(f'{task_id}|{seq}|{source_dept}|{target_dept}'.encode('utf-8')).hexdigest()[:10].upper()}"
            )

            emitted_events: list[TaskAuditEvent] = []
            if is_loop:
                loop_path = (*prior_path, target_dept)
                record = TransferRecord(
                    transfer_id=transfer_id,
                    task_id=task_id,
                    grievance_id=task.grievance_id,
                    entry_type="TRANSFER",
                    transfer_leg=task.transfer_leg,
                    from_department_id=source_dept,
                    to_department_id=target_dept,
                    actor_role=role_label,
                    reason=clean_reason,
                    meaningful_progress_recorded=False,
                    progress_evidence_ref=None,
                    progress_fingerprint=fp,
                    occurred_at_utc=ts,
                    blocked=True,
                    loop_detected=True,
                )
                history.append(record)

                self._coordinator._escalate_loop_lock_unlocked(
                    task_id=task_id,
                    senior_owner_id=senior_officer_id.strip() or f"SUPERVISOR-{esc_dept}",
                    senior_department_id=esc_dept,
                )

                alert_id = (
                    f"ALT-LOOP-{hashlib.sha256(f'{task_id}|{transfer_id}'.encode('utf-8')).hexdigest()[:10].upper()}"
                )
                alert = LoopInterventionAlert(
                    alert_id=alert_id,
                    grievance_id=task.grievance_id,
                    task_id=task_id,
                    loop_path=loop_path,
                    blocked_transfer_to_department=target_dept,
                    senior_officer_id=senior_officer_id.strip() or f"SUPERVISOR-{esc_dept}",
                    senior_officer_role="SUPERVISOR",
                    responsible_department_id=esc_dept,
                    human_intervention_required=True,
                    reason=(
                        f"Unchanged hand-off loop detected ({' -> '.join(loop_path)}). "
                        f"Further transfers blocked; escalated for SUPERVISOR intervention in {esc_dept}."
                    ),
                    created_at_utc=ts,
                )
                self._alerts.append(alert)

                emitted_events.append(
                    self._coordinator._record_audit_event_unlocked(
                        grievance_id=task.grievance_id,
                        task_id=task_id,
                        event_type="TRANSFER_LOOP_DETECTED",
                        actor_type="AI_SYSTEM",
                        summary_redacted=(
                            f"Loop detected on path {' -> '.join(loop_path)} "
                            f"without verified progress."
                        ),
                        occurred_at_utc=ts,
                        metadata={"transfer_id": transfer_id, "loop_path": list(loop_path)},
                    )
                )
                emitted_events.append(
                    self._coordinator._record_audit_event_unlocked(
                        grievance_id=task.grievance_id,
                        task_id=task_id,
                        event_type="TRANSFER_BLOCKED",
                        actor_type="AI_SYSTEM",
                        summary_redacted=(
                            f"Blocked transfer {source_dept} -> {target_dept}; transfers locked."
                        ),
                        occurred_at_utc=ts,
                        metadata={
                            "transfer_id": transfer_id,
                            "from_department_id": source_dept,
                            "to_department_id": target_dept,
                            "actor_role": role_label,
                        },
                    )
                )
                emitted_events.append(
                    self._coordinator._record_audit_event_unlocked(
                        grievance_id=task.grievance_id,
                        task_id=task_id,
                        event_type="SENIOR_OFFICER_ESCALATED",
                        actor_type="AI_SYSTEM",
                        summary_redacted=(
                            f"Escalated task for SUPERVISOR intervention in {esc_dept}."
                        ),
                        occurred_at_utc=ts,
                        metadata={
                            "alert_id": alert_id,
                            "responsible_department_id": esc_dept,
                            "responsible_role": "SUPERVISOR",
                        },
                    )
                )
                emitted_events.append(
                    self._coordinator._record_audit_event_unlocked(
                        grievance_id=task.grievance_id,
                        task_id=task_id,
                        event_type="RESPONSIBLE_OWNER_ASSIGNED",
                        actor_type="AI_SYSTEM",
                        summary_redacted=(
                            f"Assigned explicit responsible SUPERVISOR in {esc_dept} "
                            f"for human intervention."
                        ),
                        occurred_at_utc=ts,
                        metadata={
                            "responsible_department_id": esc_dept,
                            "responsible_role": "SUPERVISOR",
                        },
                    )
                )

                return TransferResult(
                    accepted=False,
                    loop_detected=True,
                    transfer_blocked=True,
                    record=record,
                    intervention_alert=alert,
                    responsible_owner_id=alert.senior_officer_id,
                    responsible_department_id=esc_dept,
                    audit_events=tuple(emitted_events),
                )

            # Accepted transfer
            self._progress_count_at_last_hop[task_id] = len(task.progress_notes)
            if has_verified_ref and clean_ref is not None:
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
                entry_type="TRANSFER",
                transfer_leg=task.transfer_leg,
                from_department_id=source_dept,
                to_department_id=target_dept,
                actor_role=role_label,
                reason=clean_reason,
                meaningful_progress_recorded=verified_progress,
                progress_evidence_ref=clean_ref if has_verified_ref else None,
                progress_fingerprint=fp,
                occurred_at_utc=ts,
                blocked=False,
                loop_detected=False,
            )
            history.append(record)
            self._coordinator._apply_transfer_update_unlocked(
                task_id=task_id,
                target_department_id=target_dept,
                new_owner_id=next_owner,
                new_owner_role="OFFICER",
            )
            emitted_events.append(
                self._coordinator._record_audit_event_unlocked(
                    grievance_id=task.grievance_id,
                    task_id=task_id,
                    event_type="TRANSFER_RECORDED",
                    actor_type=actor_type,
                    summary_redacted=(
                        f"Task transferred {source_dept} -> {target_dept} by {role_label}: {clean_reason}"
                    ),
                    occurred_at_utc=ts,
                    metadata={
                        "transfer_id": transfer_id,
                        "from_department_id": source_dept,
                        "to_department_id": target_dept,
                        "actor_role": role_label,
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
        actor: AuthenticatedUserContext,
        target_department_id: str,
        new_owner_id: str,
        decision_reason: str,
        occurred_at_utc: str | None = None,
    ) -> DepartmentTask:
        """Allow an authorized SUPERVISOR/ADMIN to unlock a loop-locked task and start a new leg."""
        ts = (
            _validate_utc_timestamp(occurred_at_utc, field_name="occurred_at_utc")
            if occurred_at_utc is not None
            else _utc_now_iso()
        )
        owner_id = new_owner_id.strip() if isinstance(new_owner_id, str) else ""
        clean_reason = redact_text(decision_reason).strip()[:240]
        if not owner_id or not clean_reason:
            raise ValueError("new_owner_id and decision_reason are required.")

        with self._lock, self._coordinator._lock:
            record_state = self._coordinator._get_record(task_id)
            task = record_state.to_snapshot()
            if task.status == TaskStatus.COMPLETED:
                raise ValueError(f"Cannot reassign completed task {task_id!r}.")
            if not task.transfers_locked or task.status != TaskStatus.ESCALATED_LOOP_BLOCKED:
                raise ValueError(
                    f"senior_officer_assign_owner is only permitted on loop-locked tasks "
                    f"(task {task_id!r} status is {task.status.value})."
                )

            auth_dept = task.responsible_department_id or task.department_id
            self._coordinator._require_supervisor_or_admin(actor, auth_dept)
            target_dept = self._coordinator._validate_department(
                target_department_id,
                field_name="target_department_id",
            )

            actor_type, role_label = _actor_label(actor, auth_dept)
            previous_dept = task.department_id
            new_status = (
                TaskStatus.BLOCKED
                if self._coordinator._incomplete_prerequisites_unlocked(record_state)
                else TaskStatus.READY
            )
            seq = next(self._transfer_seq)
            transfer_id = (
                f"TRF-SNR-{hashlib.sha256(f'{task_id}|{seq}|{previous_dept}|{target_dept}'.encode('utf-8')).hexdigest()[:8].upper()}"
            )

            history = self._history.setdefault(task_id, [])
            history.append(
                TransferRecord(
                    transfer_id=transfer_id,
                    task_id=task_id,
                    grievance_id=task.grievance_id,
                    entry_type="SENIOR_REASSIGNMENT",
                    transfer_leg=task.transfer_leg,
                    from_department_id=previous_dept,
                    to_department_id=target_dept,
                    actor_role=role_label,
                    reason=clean_reason,
                    meaningful_progress_recorded=False,
                    progress_evidence_ref=None,
                    progress_fingerprint=_progress_fingerprint(task, None),
                    occurred_at_utc=ts,
                    blocked=False,
                    loop_detected=False,
                )
            )
            updated = self._coordinator._apply_transfer_update_unlocked(
                task_id=task_id,
                target_department_id=target_dept,
                new_owner_id=owner_id,
                new_owner_role="OFFICER",
                transfers_locked=False,
                status=new_status,
                human_intervention_required=False,
                increment_transfer_leg=True,
            )
            self._progress_count_at_last_hop[task_id] = len(updated.progress_notes)
            self._coordinator._record_audit_event_unlocked(
                grievance_id=task.grievance_id,
                task_id=task_id,
                event_type="SENIOR_OFFICER_DECISION",
                actor_type=actor_type,
                summary_redacted=(
                    f"{role_label} reassigned task {previous_dept} -> {target_dept} "
                    f"and unlocked to {updated.status.value}: {clean_reason}"
                ),
                occurred_at_utc=ts,
                metadata={
                    "transfer_id": transfer_id,
                    "from_department_id": previous_dept,
                    "target_department_id": target_dept,
                    "actor_role": role_label,
                    "new_status": updated.status.value,
                    "new_transfer_leg": updated.transfer_leg,
                },
            )
            return updated
