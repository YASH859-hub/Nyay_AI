"""Evidence-only recurrence signals; individual grievance references remain separate."""
from dataclasses import dataclass
from datetime import datetime
from .deadline import utc


@dataclass(frozen=True)
class IncidentSignal:
    case_id: str
    category_id: str
    taluka: str
    submitted_at: datetime
    resolved_at: datetime | None = None


@dataclass(frozen=True)
class Recurrence:
    prior_resolved: tuple[str, ...]
    active_related: tuple[str, ...]
    confidence: str


def assess_recurrence(current: IncidentSignal, history: tuple[IncidentSignal, ...]) -> Recurrence:
    at = utc(current.submitted_at)
    resolved, active = set(), set()
    for case in history:
        if case.case_id == current.case_id or case.category_id != current.category_id or case.taluka != current.taluka:
            continue
        start = utc(case.submitted_at)
        if start > at:
            continue
        if case.resolved_at is not None:
            end = utc(case.resolved_at)
            if end < start:
                continue
            if end <= at:
                resolved.add(case.case_id)
                continue
        active.add(case.case_id)
    return Recurrence(tuple(sorted(resolved)), tuple(sorted(active - resolved)),
                      "limited" if len(resolved) < 5 else "historical_signal")
