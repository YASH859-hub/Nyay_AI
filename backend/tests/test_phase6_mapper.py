import pytest

from backend.app.intelligence.speech.phase6_mapper import (
    build_reviewed_intake_payload,
)


@pytest.mark.parametrize(
    "language,expected",
    [
        ("mr-IN", "mr"),
        ("hi-IN", "hi"),
        ("en-IN", "en"),
        ("mr", "mr"),
        ("hi", "hi"),
        ("en", "en"),
    ],
)
def test_language_mapping(language, expected):
    payload = build_reviewed_intake_payload(
        reviewed_text="पाणी येत नाही",
        language=language,
        citizen_reviewed=True,
    )

    assert payload == {
        "raw_text": "पाणी येत नाही",
        "locale": expected,
    }


def test_review_required():
    with pytest.raises(ValueError, match="review"):
        build_reviewed_intake_payload(
            reviewed_text="Water supply issue",
            language="en-IN",
            citizen_reviewed=False,
        )


@pytest.mark.parametrize("text", ["", "Hi", "a" * 5001])
def test_invalid_text_rejected(text):
    with pytest.raises(ValueError):
        build_reviewed_intake_payload(
            reviewed_text=text,
            language="en-IN",
            citizen_reviewed=True,
        )


def test_unsupported_language_rejected():
    with pytest.raises(ValueError, match="language"):
        build_reviewed_intake_payload(
            reviewed_text="Water supply issue",
            language="fr",
            citizen_reviewed=True,
        )
