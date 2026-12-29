"""Draft-only speech entry point."""
from .sarvam_client import SpeechUnavailable, transcribe


def draft_from_audio(*, audio, mime, locale, consent, api_key, client):
    try:
        result = transcribe(audio, mime, locale, consent, api_key, client)
        return {
            "transcript": result.text,
            "language": result.language,
            "language_probability": result.language_probability,
            "language_detection_method": result.language_detection_method,
            "language_fallback_used": result.language_fallback_used,
            "uncertainty": result.uncertainty,
            "editable": True,
            "fallback": None,
        }
    except SpeechUnavailable:
        return {
            "transcript": None,
            "language": None if locale == "auto" else locale,
            "language_fallback_used": True,
            "uncertainty": "unavailable",
            "editable": True,
            "fallback": "text_or_retry",
            "language_probability": None,
            "language_detection_method": "unavailable",
        }
