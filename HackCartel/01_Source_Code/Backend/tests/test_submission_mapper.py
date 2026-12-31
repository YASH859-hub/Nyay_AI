import pytest

from backend.app.intelligence.speech.submission_mapper import (
    prepare_submission,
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


def test_valid_submission():
    result = prepare_submission(**sample_fields())

    assert result["original_language"] == "mr"
    assert result["title"] == "Water supply issue"
    assert "citizen_confirmed" not in result


def test_confirmation_required():
    fields = sample_fields()
    fields["citizen_confirmed"] = False

    with pytest.raises(ValueError, match="confirmation"):
        prepare_submission(**fields)


def test_empty_category_rejected():
    fields = sample_fields()
    fields["category_id"] = ""

    with pytest.raises(ValueError):
        prepare_submission(**fields)


def test_short_description_rejected():
    fields = sample_fields()
    fields["description"] = "Hi"

    with pytest.raises(ValueError):
        prepare_submission(**fields)


def test_unsupported_language_rejected():
    fields = sample_fields()
    fields["language"] = "unknown"

    with pytest.raises(ValueError):
        prepare_submission(**fields)


@pytest.mark.parametrize(
    "locale,expected",
    [("mr-IN", "mr"), ("hi-IN", "hi"), ("en-IN", "en")],
)
def test_language_mapping(locale, expected):
    fields = sample_fields()
    fields["language"] = locale

    assert prepare_submission(**fields)["original_language"] == expected
