from uuid import UUID

from .submission_mapper import prepare_submission


def build_submission_request(
    *,
    idempotency_key: UUID,
    **fields,
) -> dict:
    if not isinstance(idempotency_key, UUID):
        raise ValueError("A valid UUID is required.")

    payload = prepare_submission(**fields)

    return {
        "method": "POST",
        "path": "/api/v1/grievances",
        "headers": {
            "Content-Type": "application/json",
            "Idempotency-Key": str(idempotency_key),
        },
        "json": payload,
    }
