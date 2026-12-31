from unittest.mock import patch

from backend.app.intelligence.speech.input_handler import prepare_input


def test_voice_preserves_metadata():
    result = {
        "transcript": "पाणी येत नाही",
        "language": "mr-IN",
        "language_fallback_used": True,
        "uncertainty": "provider_confidence_unavailable",
        "editable": True,
        "fallback": None,
    }

    with patch(
        "backend.app.intelligence.speech.transcribe.draft_from_audio",
        return_value=result,
    ):
        prepared = prepare_input(
            audio=b"synthetic",
            locale="mr-IN",
            consent=True,
            client=object(),
        )

    assert prepared["language_fallback_used"] is True
    assert prepared["uncertainty"] == "provider_confidence_unavailable"
    assert prepared["editable"] is True
    assert prepared["needs_review"] is True


def test_provider_failure_preserves_retry_options():
    result = {
        "transcript": None,
        "language": "hi-IN",
        "language_fallback_used": True,
        "uncertainty": "unavailable",
        "editable": True,
        "fallback": "text_or_retry",
    }

    with patch(
        "backend.app.intelligence.speech.transcribe.draft_from_audio",
        return_value=result,
    ):
        prepared = prepare_input(
            audio=b"synthetic",
            locale="hi-IN",
            consent=True,
            client=object(),
        )

    assert prepared["complaint_text"] is None
    assert prepared["uncertainty"] == "unavailable"
    assert prepared["fallback"] == "text_or_retry"
