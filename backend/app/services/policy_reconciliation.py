"""Durable policy-change reconciliation registry and post-commit delivery dispatcher (FIX-06).

Separates transactional outbox persistence (inside policy activation) from post-commit
consumer delivery for Deven (E03 department coordination) and Raj (E05/E07 reminders & escalations).
Never performs external HTTP calls inside database transactions and never loses work if
a consumer is temporarily unregistered or raises an exception.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import UTC, datetime
import re
import threading

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models.live_policy import PolicyReconciliationDelivery
from ..policies.live.contracts import (
    GrievancePolicyChangedEvent,
    PolicyChangeReconciliationHook,
)

DEVEN_E03_CONSUMER = "e03_department_coordination"
RAJ_E05_E07_CONSUMER = "e05_e07_sla_reminders_escalations"

_CONSUMER_NAME_RE = re.compile(r"^[a-z0-9_]{3,64}$")
_SAFE_ERR_CODE_RE = re.compile(r"[^A-Za-z0-9_]+")


def _sanitize_error_code(exc: Exception) -> str:
    cleaned = _SAFE_ERR_CODE_RE.sub("_", type(exc).__name__).strip("_").upper()
    return (cleaned or "CONSUMER_DELIVERY_ERROR")[:64]


def build_reconciliation_intents(
    event: GrievancePolicyChangedEvent,
    *,
    extra_consumers: tuple[str, ...] = (),
) -> list[tuple[str, str]]:
    """Return deterministic (consumer_name, idempotency_key) intents for an event.

    - Deven's E03 consumer only receives events when ``routing_changed`` is True
      (unchanged routing never triggers unnecessary work orders).
    - Raj's E05/E07 consumer receives events when deadline, follow-up, or review changed.
    """
    consumers: list[str] = []
    if event.routing_changed:
        consumers.append(DEVEN_E03_CONSUMER)
    if event.deadline_changed or event.follow_up_required or event.review_changed:
        consumers.append(RAJ_E05_E07_CONSUMER)
    for name in extra_consumers:
        if name not in consumers and _CONSUMER_NAME_RE.fullmatch(name):
            consumers.append(name)
    return [(cname, f"{cname}:{event.event_id}") for cname in consumers]


@dataclass(frozen=True)
class ReconciliationDispatchSummary:
    scanned: int
    completed: int
    awaiting_consumer: int
    retry_pending: int
    failed: int


class PolicyReconciliationRegistry:
    """Thread-safe DI registry mapping named downstream consumers to reconciliation hooks."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._consumers: dict[str, PolicyChangeReconciliationHook] = {}

    def register(self, consumer_name: str, hook: PolicyChangeReconciliationHook) -> None:
        if not _CONSUMER_NAME_RE.fullmatch(consumer_name):
            raise ValueError(f"Invalid reconciliation consumer name: {consumer_name!r}")
        if not isinstance(hook, PolicyChangeReconciliationHook):
            raise TypeError("hook must implement PolicyChangeReconciliationHook.")
        with self._lock:
            self._consumers[consumer_name] = hook

    def unregister(self, consumer_name: str) -> None:
        with self._lock:
            self._consumers.pop(consumer_name, None)

    def get(self, consumer_name: str) -> PolicyChangeReconciliationHook | None:
        with self._lock:
            return self._consumers.get(consumer_name)

    def registered_names(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._consumers.keys()))


_DEFAULT_REGISTRY = PolicyReconciliationRegistry()


def get_policy_reconciliation_registry() -> PolicyReconciliationRegistry:
    """FastAPI dependency returning the process-wide reconciliation hook registry."""
    return _DEFAULT_REGISTRY


def dispatch_pending_reconciliation_deliveries(
    open_writable_session: Callable[[], AbstractContextManager[Session]],
    registry: PolicyReconciliationRegistry,
    *,
    limit: int = 100,
) -> ReconciliationDispatchSummary:
    """Deliver pending/awaiting reconciliation events strictly post-commit with isolated error handling.

    Each delivery is updated durably so a failure in one consumer never blocks other
    consumers and never drops pending work. Missing consumers are honestly recorded as
    ``AWAITING_CONSUMER`` until Deven/Raj register their services and trigger recovery.
    """
    scanned = 0
    completed = 0
    awaiting_consumer = 0
    retry_pending = 0
    failed = 0

    with open_writable_session() as session:
        rows = (
            session.execute(
                select(PolicyReconciliationDelivery)
                .where(
                    PolicyReconciliationDelivery.delivery_status.in_(
                        ("PENDING", "AWAITING_CONSUMER")
                    )
                )
                .order_by(
                    PolicyReconciliationDelivery.created_at.asc(),
                    PolicyReconciliationDelivery.id.asc(),
                )
                .limit(max(1, min(limit, 500)))
            )
            .scalars()
            .all()
        )
        for row in rows:
            scanned += 1
            hook = registry.get(row.consumer_name)
            if hook is None:
                row.delivery_status = "AWAITING_CONSUMER"
                awaiting_consumer += 1
                continue

            if int(row.attempt_count) >= int(row.max_attempts):
                row.delivery_status = "FAILED"
                failed += 1
                continue

            try:
                event = GrievancePolicyChangedEvent.model_validate(row.payload)
                hook.on_grievance_policy_changed(event)
            except Exception as exc:
                row.attempt_count = int(row.attempt_count) + 1
                row.last_error_code = _sanitize_error_code(exc)
                if row.attempt_count >= int(row.max_attempts):
                    row.delivery_status = "FAILED"
                    failed += 1
                else:
                    row.delivery_status = "PENDING"
                    retry_pending += 1
            else:
                row.attempt_count = int(row.attempt_count) + 1
                row.last_error_code = None
                row.delivery_status = "COMPLETED"
                row.completed_at = datetime.now(UTC)
                completed += 1
        session.flush()

    return ReconciliationDispatchSummary(
        scanned=scanned,
        completed=completed,
        awaiting_consumer=awaiting_consumer,
        retry_pending=retry_pending,
        failed=failed,
    )
