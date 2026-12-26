"""Scheduled deterministic SLA monitoring integrating Raj's AlertStore contract with PostgreSQL."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
import threading
import uuid

from sqlalchemy.orm import Session

from ..core.config import Settings, get_settings
from ..intelligence.prediction.deadline import Alert, assess as assess_deadline
from ..intelligence.prediction.escalation import alert_intent
from ..repositories.notification import NotificationRepository, PostgresAlertStore
from ..services.grievance_policy import Clock, ensure_utc, utc_now
from ..services.notification_outbox import NotificationOutboxService


@dataclass(frozen=True, slots=True)
class SlaMonitorRunSummary:
    """Safe, non-PII summary of one scheduled SLA evaluation pass."""

    scanned: int
    claims_created: int
    outbox_enqueued: int
    skipped_duplicates: int
    skipped_ineligible: int


class ScheduledSlaMonitor:
    """Evaluates active grievances in bounded batches using authoritative server clocks."""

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
        self._clock = clock
        self._enabled = (
            self._settings.sla_monitor_enabled if enabled is None else bool(enabled)
        )
        self._stop_event = threading.Event()

    def stop(self) -> None:
        self._stop_event.set()

    def run_once(self) -> SlaMonitorRunSummary:
        if not self._enabled:
            return SlaMonitorRunSummary(
                scanned=0,
                claims_created=0,
                outbox_enqueued=0,
                skipped_duplicates=0,
                skipped_ineligible=0,
            )

        now = ensure_utc(self._clock())
        warning_window = timedelta(hours=self._settings.sla_monitor_warning_hours)
        batch_size = self._settings.sla_monitor_batch_size

        scanned = 0
        claims_created = 0
        outbox_enqueued = 0
        skipped_duplicates = 0
        skipped_ineligible = 0
        after_id: uuid.UUID | None = None

        while True:
            session = self._session_factory()
            try:
                repo = NotificationRepository(session)
                outbox_service = NotificationOutboxService(
                    session,
                    enabled=True,
                    settings=self._settings,
                    clock=self._clock,
                )
                candidates = repo.list_active_grievances_for_sla(
                    limit=batch_size,
                    after_id=after_id,
                )
                if not candidates:
                    session.rollback()
                    break

                for cand in candidates:
                    scanned += 1
                    after_id = cand.grievance_id
                    if cand.status in {"RESOLVED", "CLOSED"} or cand.sla_days <= 0:
                        skipped_ineligible += 1
                        continue

                    result = assess_deadline(
                        submitted_at=ensure_utc(cand.submitted_at),
                        sla_days=cand.sla_days,
                        now=now,
                        warning_window=warning_window,
                    )
                    if result.alert == Alert.NONE:
                        continue

                    # Atomically claim (grievance_id, deadline_at, threshold) + outbox intent
                    # inside a single SAVEPOINT; rollback drops both if claim conflicts.
                    nested = session.begin_nested()
                    try:
                        deadline_epoch = int(result.deadline.timestamp())
                        action_key = (
                            f"sla:{cand.grievance_id.hex}:{deadline_epoch}:{result.alert.value}"
                        )
                        outbox = outbox_service.enqueue_intent(
                            action_key=action_key,
                            grievance_id=cand.grievance_id,
                            source_event_id=None,
                            event_type="SLA_WARNING",
                            recipient_alias="supervisor-demo",
                            preferred_language="en",
                            template="sla_warning",
                            is_sensitive_masked=bool(
                                cand.is_sensitive or cand.identity_hiding
                            ),
                            occurred_at=now,
                        )
                        if outbox is None:
                            nested.rollback()
                            skipped_duplicates += 1
                            continue

                        alert_store = PostgresAlertStore(repo, clock=now)
                        alert_store.bind_outbox_id(
                            str(cand.grievance_id),
                            result.deadline.isoformat(),
                            result.alert.value,
                            outbox.id,
                        )
                        intent = alert_intent(
                            str(cand.grievance_id),
                            result,
                            alert_store,
                        )
                        if intent is None:
                            nested.rollback()
                            skipped_duplicates += 1
                            continue

                        nested.commit()
                        claims_created += 1
                        outbox_enqueued += 1
                    except Exception:
                        nested.rollback()
                        raise

                session.commit()
                if len(candidates) < batch_size:
                    break
            except Exception:
                session.rollback()
                raise
            finally:
                session.close()

        return SlaMonitorRunSummary(
            scanned=scanned,
            claims_created=claims_created,
            outbox_enqueued=outbox_enqueued,
            skipped_duplicates=skipped_duplicates,
            skipped_ineligible=skipped_ineligible,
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
