from uuid import uuid4

import pytest

from backend.app.intelligence.speech.handoff_request import (
    build_submission_request,
)


def sample_fields():
    return {
        "title": "Water supply issue",
        "description": "Our village has no water supply.",
        "category_id": "C001",
        "taluka_name": "Nanded",
        "language": "mr-IN",
        "citizen_confirmed": True,
    }


def test_retry_reuses_same_key():
    key = uuid4()

    first = build_submission_request(
        idempotency_key=key,
        **sample_fields(),
    )

    retry = build_submission_request(
        idempotency_key=key,
        **sample_fields(),
    )

    assert first == retry
    assert first["headers"]["Idempotency-Key"] == str(key)


def test_new_submission_uses_new_key():
    first = build_submission_request(
        idempotency_key=uuid4(),
        **sample_fields(),
    )

    second = build_submission_request(
        idempotency_key=uuid4(),
        **sample_fields(),
    )

    assert first["headers"] != second["headers"]


def test_invalid_key_rejected():
    with pytest.raises(ValueError):
        build_submission_request(
            idempotency_key="invalid",
            **sample_fields(),
        )


def test_unconfirmed_submission_rejected():
    fields = sample_fields()
    fields["citizen_confirmed"] = False

    with pytest.raises(ValueError):
        build_submission_request(
            idempotency_key=uuid4(),
            **fields,
        )
