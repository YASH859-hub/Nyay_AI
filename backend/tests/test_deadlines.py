from datetime import datetime, timedelta, timezone
import pytest
from backend.app.intelligence.prediction.deadline import Alert, CohortCase, assess
from backend.app.intelligence.prediction.escalation import alert_intent
from backend.app.intelligence.prediction.recurrence import IncidentSignal, assess_recurrence

START = datetime(2025, 1, 1, tzinfo=timezone.utc)


@pytest.mark.parametrize("hours,expected", [(23, Alert.NONE), (24, Alert.WARNING),
                                           (47, Alert.WARNING), (48, Alert.WARNING),
                                           (49, Alert.OVERDUE)])
def test_boundary(hours, expected):
    result = assess(START, 2, START + timedelta(hours=hours))
    assert result.alert == expected
    assert result.remaining == timedelta(hours=48-hours)


def test_cohort_no_future_and_timezone():
    cohort = (CohortCase(START, START + timedelta(days=3), 2),
              CohortCase(START, START + timedelta(days=9), 2))
    result = assess(START, 2, START + timedelta(days=4), cohort)
    assert (result.cohort_size, result.late_fraction, result.median_days) == (1, 1, 3)
    with pytest.raises(ValueError):
        assess(START.replace(tzinfo=None), 2, START)


def test_dedup_and_thresholds():
    class Store:
        keys = set()
        def claim(self, *key):
            if key in self.keys:
                return False
            self.keys.add(key)
            return True
    store = Store()
    warning = assess(START, 2, START + timedelta(days=1))
    overdue = assess(START, 2, START + timedelta(days=2, microseconds=1))
    assert alert_intent("A", warning, store)
    assert alert_intent("A", warning, store) is None
    assert alert_intent("A", overdue, store)
    assert alert_intent("A", overdue, store) is None


def test_recurrence_separates_active_and_resolved():
    current = IncidentSignal("new", "C", "Nanded", START + timedelta(days=4))
    history = (IncidentSignal("old", "C", "Nanded", START, START + timedelta(days=2)),
               IncidentSignal("active", "C", "Nanded", START),
               IncidentSignal("other", "C", "Loha", START),
               IncidentSignal("future", "C", "Nanded", START + timedelta(days=8)))
    result = assess_recurrence(current, history)
    assert result.prior_resolved == ("old",)
    assert result.active_related == ("active",)
    assert result.confidence == "limited"


def test_alert_claim_survives_restart(tmp_path):
    import sqlite3
    from backend.app.intelligence.prediction.escalation import SQLiteAlertStore
    path = tmp_path / "alerts.sqlite"
    warning = assess(START, 2, START + timedelta(days=1))
    with sqlite3.connect(path) as db:
        assert alert_intent("A", warning, SQLiteAlertStore(db))
    with sqlite3.connect(path) as db:
        assert alert_intent("A", warning, SQLiteAlertStore(db)) is None
def test_deadline_matches_shared_policy():
    from backend.app.services.grievance_policy import compute_sla_metrics

    deadline = START + timedelta(days=2)

    for offset, expected in [
        (-1, Alert.WARNING),
        (0, Alert.WARNING),
        (1, Alert.OVERDUE),
    ]:
        now = deadline + timedelta(microseconds=offset)
        result = assess(START, 2, now)

        is_overdue, _ = compute_sla_metrics(
            status="SUBMITTED",
            sla_due_at=deadline,
            now=now,
        )

        assert result.alert == expected
        assert (result.alert == Alert.OVERDUE) == is_overdue
