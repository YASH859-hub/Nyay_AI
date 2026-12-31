import pytest
from unittest.mock import patch

from backend.app.intelligence.speech.input_handler import prepare_input


def test_text_input():
    result = prepare_input(text="पाणी येत नाही", locale="mr-IN")

    assert result["source"] == "text"
    assert result["complaint_text"] == "पाणी येत नाही"
    assert result["needs_review"] is True


def test_empty_text_rejected():
    with pytest.raises(ValueError):
        prepare_input(text="   ")


def test_mixed_input_rejected():
    with pytest.raises(ValueError):
        prepare_input(text="Water issue", audio=b"test")


def test_voice_input():
    simulated_response = {
        "transcript": "पाणी येत नाही",
        "language": "mr-IN",
        "fallback": None,
    }

    with patch(
        "backend.app.intelligence.speech.transcribe.draft_from_audio",
        return_value=simulated_response,
    ):
        result = prepare_input(
            audio=b"test-audio",
            locale="mr-IN",
            consent=True,
            client=object(),
        )

    assert result["source"] == "voice"
    assert result["complaint_text"] == "पाणी येत नाही"


def test_voice_fallback():
    simulated_response = {
        "transcript": None,
        "language": "mr-IN",
        "fallback": "text_or_retry",
    }

    with patch(
        "backend.app.intelligence.speech.transcribe.draft_from_audio",
        return_value=simulated_response,
    ):
        result = prepare_input(
            audio=b"test-audio",
            consent=True,
            client=object(),
        )

    assert result["complaint_text"] is None
    assert result["fallback"] == "text_or_retry"
