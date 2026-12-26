"""Agent 05 evidence adapter. The caller owns authorization and durable dispatch."""
from ..prediction.deadline import assess


def predict_deadline(*, submitted_at, sla_days, now, cohort=()):
    return assess(submitted_at, sla_days, now, cohort)
