"""Extension 01 -> Extension 03 policy-change reconciliation consumer."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import UTC

from sqlalchemy.orm import Session

from ..intelligence.coordination.department_tasks import DepartmentTaskCoordinator
from ..models.department_coordination import (
    TaskAuditEventRecord,
    TaskPolicyReconciliation,
)
from ..policies.live import GrievancePolicyChangedEvent, PolicyChangeReconciliationHook
from ..repositories.department_coordination import DepartmentTaskRepository
from .grievance_policy import ensure_utc


class E03PolicyReconciler(PolicyChangeReconciliationHook):
    """Implements DEVEN_E03_CONSUMER ('e03_department_coordination').

    Safety contract:
    - Strictly deduplicates by deterministic event.event_id.
    - When routing_changed is True, flags open tasks in event.previous_department_id
      for supervisor review (human_intervention_required=True).
    - NEVER auto-completes, auto-cancels, or blindly transfers linked tasks.
    - NEVER performs network/HTTP calls inside the reconciliation hook.
    """

    def __init__(
        self,
        *,
        open_writable_session: Callable[[], AbstractContextManager[Session]] | None = None,
        coordinator: DepartmentTaskCoordinator | None = None,
    ) -> None:
        if open_writable_session is None and coordinator is None:
            raise ValueError(
                "E03PolicyReconciler requires open_writable_session or coordinator."
            )
        self._open_session = open_writable_session
        self._coordinator = coordinator

    def on_grievance_policy_changed(self, event: GrievancePolicyChangedEvent) -> None:
        if not event.routing_changed:
            return
        occurred = ensure_utc(event.occurred_at).astimezone(UTC)

        if self._coordinator is not None:
            self._coordinator.flag_routing_change_for_grievance(
                event_id=str(event.event_id),
                grievance_id=str(event.grievance_id),
                previous_department_id=event.previous_department_id,
                effective_department_id=event.effective_department_id,
                policy_version=event.policy_version,
                policy_revision=event.policy_revision,
                occurred_at_utc=occurred.isoformat(),
            )
            return

        assert self._open_session is not None
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        with self._open_session() as session:
            repo = DepartmentTaskRepository(session)
            if not repo.tables_present():
                # FIX-09: Never silently mark reconciliation as completed when E03 schema is absent.
                raise RuntimeError(
                    "E03 coordination schema is unavailable; keeping reconciliation delivery pending."
                )
            # Lock parent grievance first to serialize concurrent deliveries for the same event_id
            grievance = repo.lock_grievance_for_update(event.grievance_id)
            if grievance is None:
                return
            if repo.get_reconciliation(event.event_id) is not None:
                return
            tasks = repo.lock_tasks_for_grievance(event.grievance_id)
            affected = 0
            for task in tasks:
                if task.status == "COMPLETED":
                    continue
                if task.department_id != event.previous_department_id:
                    continue
                task.human_intervention_required = True
                task.version += 1
                task.updated_at = occurred
                affected += 1
                repo.add_and_flush(
                    TaskAuditEventRecord(
                        grievance_id=event.grievance_id,
                        task_id=task.id,
                        event_type="POLICY_ROUTING_CHANGE_FLAGGED",
                        actor_type="AI_SYSTEM",
                        actor_user_id=None,
                        summary_redacted=(
                            f"Policy routing changed {event.previous_department_id} -> "
                            f"{event.effective_department_id} ({event.policy_version}); "
                            "supervisor review required."
                        ),
                        metadata_json={
                            "event_id": str(event.event_id),
                            "previous_department_id": event.previous_department_id,
                            "effective_department_id": event.effective_department_id,
                            "policy_version": event.policy_version,
                            "policy_revision": event.policy_revision,
                        },
                        occurred_at=occurred,
                    )
                )
            stmt = (
                pg_insert(TaskPolicyReconciliation)
                .values(
                    event_id=event.event_id,
                    grievance_id=event.grievance_id,
                    previous_department_id=event.previous_department_id,
                    effective_department_id=event.effective_department_id,
                    policy_version=event.policy_version,
                    policy_revision=event.policy_revision,
                    affected_task_count=affected,
                    reconciled_at=occurred,
                )
                .on_conflict_do_nothing(index_elements=["event_id"])
                .returning(TaskPolicyReconciliation.event_id)
            )
            inserted_id = session.execute(stmt).scalar_one_or_none()
            if inserted_id is None:
                session.rollback()
                return
            repo.commit()
