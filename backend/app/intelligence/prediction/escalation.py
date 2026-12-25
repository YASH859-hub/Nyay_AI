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


class SQLiteAlertStore:
    """Local persistent test/development store. Production requires the shared outbox."""
    def __init__(self, connection):
        self.connection = connection
        connection.execute("""CREATE TABLE IF NOT EXISTS sla_alert_claim (
            case_id TEXT NOT NULL, deadline TEXT NOT NULL, threshold TEXT NOT NULL,
            PRIMARY KEY(case_id, deadline, threshold))""")
        connection.commit()

    def claim(self, case_id: str, deadline_iso: str, threshold: str) -> bool:
        with self.connection:
            result = self.connection.execute(
                "INSERT OR IGNORE INTO sla_alert_claim VALUES (?,?,?)",
                (case_id, deadline_iso, threshold))
        return result.rowcount == 1
