"""Scheduled deterministic E05 Follow-Up & Reminder Monitor (PostgreSQL-backed, multi-worker safe)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
import threading

from sqlalchemy.orm import Session

from ..core.config import Settings, get_settings
from ..repositories.citizen_followup import CitizenFollowupRepository
from ..services.followup_policy import (
    ReminderScheduleConfig,
    compute_human_review_threshold_at,
    compute_next_reminder_at,
)
from ..services.grievance_policy import Clock, ensure_utc, utc_now
from ..services.notification_outbox import NotificationOutboxService


@dataclass(frozen=True, slots=True)
class FollowupMonitorRunSummary:
    """Privacy-safe summary of one bounded FollowupMonitor.run_once() sweep."""

    scanned: int
    reminders_sent: int
    interventions_flagged: int
    duplicates_skipped: int
    closed_cancelled: int


class FollowupMonitor:
    """Processes due citizen follow-ups and urgent interventions using FOR UPDATE SKIP LOCKED.

    Never executes external HTTP calls inside DB transactions, never extends grievance SLAs,
    and never auto-closes grievances due to citizen silence.
    """

    def __init__(
        self,
        session_factory: Callable[[], Session],
        *,
        settings: Settings | None = None,
        clock: Clock = utc_now,
        enabled: bool | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings or get_settings()
        self._schedule = ReminderScheduleConfig.from_settings(self._settings)
        self._clock = clock
        self._enabled = (
            bool(self._settings.e05_followup_enabled and self._settings.e05_reminders_enabled)
            if enabled is None
            else bool(enabled)
        )
        self._stop_event = threading.Event()

    def stop(self) -> None:
        self._stop_event.set()

    def run_once(self) -> FollowupMonitorRunSummary:
        if not self._enabled:
            return FollowupMonitorRunSummary(
                scanned=0,
                reminders_sent=0,
                interventions_flagged=0,
                duplicates_skipped=0,
                closed_cancelled=0,
            )

        now = ensure_utc(self._clock())
        batch_size = self._settings.e05_monitor_batch_size
        human_review_cutoff = now - timedelta(hours=self._schedule.human_review_after_hours)

        scanned = 0
        reminders_sent = 0
        interventions_flagged = 0
        duplicates_skipped = 0
        closed_cancelled = 0

        session = self._session_factory()
        try:
            repo = CitizenFollowupRepository(session)
            outbox_svc = NotificationOutboxService(
                session,
                enabled=True,
                settings=self._settings,
                clock=self._clock,
            )
            batch = repo.lock_due_followups_batch(
                now=now,
                human_review_cutoff=human_review_cutoff,
                limit=batch_size,
            )

            for joined in batch:
                scanned += 1
                fu = joined.followup
                nested = session.begin_nested()
                try:
                    # Recheck grievance status before dispatching: closed cases cancel obsolete reminders
                    if joined.grievance_status == "CLOSED":
                        fu.status = "CANCELLED"
                        fu.next_reminder_at = None
                        fu.completed_at = now
                        fu.updated_at = now
                        fu.version = int(fu.version) + 1
                        repo.add_event(
                            followup_id=fu.id,
                            grievance_id=fu.grievance_id,
                            event_type="FOLLOWUP_CANCELLED",
                            actor_role="SYSTEM",
                            reason_code="GRIEVANCE_ALREADY_CLOSED",
                            summary_redacted="cancelled_due_to_closed_grievance",
                            policy_revision=fu.policy_revision,
                            occurred_at=now,
                        )
                        nested.commit()
                        closed_cancelled += 1
                        continue

                    masked = bool(
                        fu.is_sensitive_masked
                        or joined.grievance_is_sensitive
                        or joined.grievance_identity_hiding
                    )

                    # 1. Urgent CRITICAL or exhausted human-review threshold -> flag human intervention
                    review_due_at = compute_human_review_threshold_at(
                        original_requested_at=fu.original_requested_at,
                        schedule=self._schedule,
                    )
                    needs_human = (
                        not fu.human_review_required
                        and (fu.urgency_level == "CRITICAL" or now >= review_due_at)
                    )
                    if needs_human:
                        reason = (
                            "CRITICAL_UNANSWERED_IMMEDIATE"
                            if fu.urgency_level == "CRITICAL"
                            else "CITIZEN_UNRESPONSIVE_THRESHOLD_REACHED"
                        )
                        int_key = f"e05:human:{fu.id.hex}:g{fu.request_generation}"
                        outbox = outbox_svc.enqueue_intent(
                            action_key=int_key,
                            grievance_id=fu.grievance_id,
                            source_event_id=None,
                            event_type="HUMAN_INTERVENTION_REQUIRED",
                            recipient_alias="supervisor-demo",
                            preferred_language="en",
                            template="human_intervention_required",
                            is_sensitive_masked=masked,
                            occurred_at=now,
                        )
                        claim = repo.claim_reminder_idempotent(
                            idempotency_key=int_key,
                            followup_id=fu.id,
                            grievance_id=fu.grievance_id,
                            request_generation=int(fu.request_generation),
                            reminder_sequence=0,
                            claim_kind="HUMAN_INTERVENTION",
                            outbox_id=outbox.id if outbox is not None else None,
                            claimed_at=now,
                        )
                        if claim is not None:
                            fu.human_review_required = True
                            fu.human_review_reason = reason
                            fu.status = "HUMAN_REVIEW_REQUIRED"
                            fu.updated_at = now
                            fu.version = int(fu.version) + 1
                            repo.add_event(
                                followup_id=fu.id,
                                grievance_id=fu.grievance_id,
                                event_type="HUMAN_INTERVENTION_FLAGGED",
                                actor_role="SYSTEM",
                                reason_code=reason,
                                summary_redacted=f"flagged_for_human_review; reason={reason}",
                                policy_revision=fu.policy_revision,
                                occurred_at=now,
                            )
                            interventions_flagged += 1
                        else:
                            duplicates_skipped += 1

                    # 2. Due scheduled reminder (bounded by maximum_reminders)
                    if (
                        fu.next_reminder_at is not None
                        and ensure_utc(fu.next_reminder_at) <= now
                        and int(fu.reminder_count) < int(fu.maximum_reminders)
                    ):
                        seq = int(fu.reminder_count) + 1
                        rem_key = f"e05:rem:{fu.id.hex}:g{fu.request_generation}:s{seq}"
                        is_res_confirm = fu.followup_type == "RESOLUTION_CONFIRMATION"
                        event_type = (
                            "RESOLUTION_CONFIRMATION_REMINDER"
                            if is_res_confirm
                            else "CITIZEN_REMINDER"
                        )
                        template = (
                            "resolution_confirmation_reminder"
                            if is_res_confirm
                            else "citizen_reminder"
                        )
                        outbox = outbox_svc.enqueue_intent(
                            action_key=rem_key,
                            grievance_id=fu.grievance_id,
                            source_event_id=None,
                            event_type=event_type,
                            recipient_alias="citizen-demo",
                            preferred_language=joined.preferred_language,
                            template=template,
                            is_sensitive_masked=masked,
                            occurred_at=now,
                        )
                        claim = repo.claim_reminder_idempotent(
                            idempotency_key=rem_key,
                            followup_id=fu.id,
                            grievance_id=fu.grievance_id,
                            request_generation=int(fu.request_generation),
                            reminder_sequence=seq,
                            claim_kind="REMINDER",
                            outbox_id=outbox.id if outbox is not None else None,
                            claimed_at=now,
                        )
                        if claim is not None:
                            fu.reminder_count = seq
                            fu.last_reminder_at = now
                            fu.next_reminder_at = compute_next_reminder_at(
                                original_requested_at=fu.original_requested_at,
                                reminder_count=seq,
                                maximum_reminders=int(fu.maximum_reminders),
                                schedule=self._schedule,
                            )
                            if not fu.human_review_required:
                                fu.status = "REMINDER_SENT"
                            fu.updated_at = now
                            fu.version = int(fu.version) + 1
                            repo.add_event(
                                followup_id=fu.id,
                                grievance_id=fu.grievance_id,
                                event_type="REMINDER_SENT",
                                actor_role="SYSTEM",
                                reason_code=f"REMINDER_SEQ_{seq}",
                                summary_redacted=f"reminder_sent; seq={seq}/{fu.maximum_reminders}",
                                policy_revision=fu.policy_revision,
                                occurred_at=now,
                            )
                            reminders_sent += 1
                        else:
                            duplicates_skipped += 1

                    nested.commit()
                except Exception:
                    nested.rollback()
                    raise

            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

        return FollowupMonitorRunSummary(
            scanned=scanned,
            reminders_sent=reminders_sent,
            interventions_flagged=interventions_flagged,
            duplicates_skipped=duplicates_skipped,
            closed_cancelled=closed_cancelled,
        )

    def run_forever(
        self,
        *,
        interval_seconds: float = 60.0,
        max_cycles: int | None = None,
    ) -> int:
        interval = max(1.0, float(interval_seconds))
        cycles = 0
        while not self._stop_event.is_set():
            self.run_once()
            cycles += 1
            if max_cycles is not None and cycles >= max_cycles:
                break
            self._stop_event.wait(interval)
        return cycles
