"""Deterministic calendar-time SLA monitoring. Call from a scheduled worker."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from statistics import median
from ...services.grievance_policy import compute_sla_due_at


class Alert(str, Enum):
    NONE = "none"
    WARNING = "warning"
    OVERDUE = "overdue"


@dataclass(frozen=True)
class CohortCase:
    submitted_at: datetime
    resolved_at: datetime
    sla_days: int


@dataclass(frozen=True)
class DeadlineResult:
    deadline: datetime
    remaining: timedelta
    alert: Alert
    cohort_size: int
    late_fraction: float | None
    median_days: float | None


def utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Timezone-aware datetime required")
    return value.astimezone(timezone.utc)


def assess(submitted_at: datetime, sla_days: int, now: datetime,
           cohort: tuple[CohortCase, ...] = (),
           warning_window: timedelta = timedelta(hours=24)) -> DeadlineResult:
    if type(sla_days) is not int or sla_days <= 0 or warning_window <= timedelta(0):
        raise ValueError("Positive SLA and warning window required")
    submitted, current = utc(submitted_at), utc(now)
    deadline = compute_sla_due_at(submitted, sla_days)
    remaining = deadline - current
    alert = (Alert.OVERDUE if remaining < timedelta(0) else
             Alert.WARNING if remaining <= warning_window else Alert.NONE)
    durations, late = [], 0
    for case in cohort:
        start, end = utc(case.submitted_at), utc(case.resolved_at)
        # Exclude future results and malformed historical records.
        if end > current or end < start or case.sla_days <= 0:
            continue
        days = (end - start).total_seconds() / 86400
        durations.append(days)
        late += days > case.sla_days
    return DeadlineResult(deadline, remaining, alert, len(durations),
                          late / len(durations) if durations else None,
                          median(durations) if durations else None)
