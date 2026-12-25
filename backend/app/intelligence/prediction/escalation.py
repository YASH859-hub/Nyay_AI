"""Deduplicate alert intents through an atomic store supplied by the worker."""
from typing import Protocol
from .deadline import Alert, DeadlineResult


class AlertStore(Protocol):
    def claim(self, case_id: str, deadline_iso: str, threshold: str) -> bool:
        """Atomically insert a unique key. Return False if it already exists."""
        ...


def alert_intent(case_id: str, result: DeadlineResult, store: AlertStore) -> dict | None:
    if not case_id:
        raise ValueError("Case ID required")
    if result.alert == Alert.NONE:
        return None
    deadline = result.deadline.isoformat()
    if not store.claim(case_id, deadline, result.alert.value):
        return None
    return {"case_id": case_id, "deadline": deadline, "threshold": result.alert.value,
            "recipient_alias": "supervisor-demo", "rule_id": "SLA_" + result.alert.value.upper()}
