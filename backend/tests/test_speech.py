import io
import wave
import httpx
import pytest
from backend.app.intelligence.speech.sarvam_client import transcribe, SpeechUnavailable
from backend.app.intelligence.speech.transcribe import draft_from_audio


def wav(seconds=1):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(16000)
        f.writeframes(b"\0\0" * 16000 * seconds)
    return buf.getvalue()


@pytest.mark.parametrize("locale,phrase", [("mr-IN", "समस्या सुटली नाही"),
                                           ("hi-IN", "ठीक नहीं हुआ"),
                                           ("en-IN", "not resolved")])
def test_editable_transcript(locale, phrase):
    def handler(request):
        assert request.headers["api-subscription-key"] == "test-key"
        return httpx.Response(200, json={"transcript": phrase, "language_code": locale})
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = transcribe(wav(), "audio/wav", locale, True, "test-key", client)
    assert result.text == phrase and result.editable


@pytest.mark.parametrize("mime,consent,seconds", [("audio/webm", True, 1),
                                                  ("audio/wav", False, 1),
                                                  ("audio/wav", True, 31)])
def test_invalid_audio_never_sent(mime, consent, seconds):
    def fail(request):
        pytest.fail("Provider must not be called")
    with httpx.Client(transport=httpx.MockTransport(fail)) as client:
        with pytest.raises(ValueError):
            transcribe(wav(seconds), mime, "en-IN", consent, "test-key", client)


def test_failure_offers_text():
    def handler(request):
        raise httpx.ReadTimeout("timeout", request=request)
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = draft_from_audio(audio=wav(), mime="audio/wav", locale="en-IN",
                                  consent=True, api_key="test-key", client=client)
    assert result["fallback"] == "text_or_retry" and result["transcript"] is None
