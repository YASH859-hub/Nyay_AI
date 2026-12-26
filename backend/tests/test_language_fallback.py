import io
import wave

import httpx
import pytest

from backend.app.intelligence.speech.sarvam_client import transcribe


def make_wav():
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as clip:
        clip.setnchannels(1)
        clip.setsampwidth(2)
        clip.setframerate(16000)
        clip.writeframes(b"\0\0" * 16000)
    return buffer.getvalue()


@pytest.mark.parametrize("detected", [None, "", "unknown", "fr-IN"])
def test_selected_language_fallback(detected):
    def handler(request):
        return httpx.Response(
            200,
            json={
                "transcript": "पाणी येत नाही",
                "language_code": detected,
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = transcribe(
            make_wav(), "audio/wav", "mr-IN", True, "test-key", client
        )

    assert result.language == "mr-IN"
    assert result.language_fallback_used is True


def test_detected_language_is_preserved():
    def handler(request):
        return httpx.Response(
            200,
            json={
                "transcript": "Water supply issue",
                "language_code": "en-IN",
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = transcribe(
            make_wav(), "audio/wav", "mr-IN", True, "test-key", client
        )

    assert result.language == "en-IN"
    assert result.language_fallback_used is False
