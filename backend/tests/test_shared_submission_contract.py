import pytest
from pydantic import ValidationError

from backend.app.schemas.grievance import GrievanceCreateRequest
from backend.app.intelligence.speech.submission_mapper import (
    prepare_submission,
)


def test_handoff_matches_shared_schema():
    payload = prepare_submission(
        title="Water supply issue",
        description="Our village has no water supply.",
        category_id="C001",
        taluka_name="Nanded",
        language="mr-IN",
        citizen_confirmed=True,
    )

    validated = GrievanceCreateRequest.model_validate(payload)

    assert validated.original_language.value == "mr"
    assert validated.category_id == "C001"


def test_shared_schema_rejects_extra_fields():
    payload = {
        "title": "Water supply issue",
        "description": "Our village has no water supply.",
        "category_id": "C001",
        "taluka_name": "Nanded",
        "original_language": "mr",
        "citizen_confirmed": True,
    }

    with pytest.raises(ValidationError):
        GrievanceCreateRequest.model_validate(payload)
