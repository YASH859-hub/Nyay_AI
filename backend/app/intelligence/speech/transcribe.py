"""Draft-only speech entry point. The caller must obtain consent before invoking."""
from .sarvam_client import SpeechUnavailable, transcribe


def draft_from_audio(*, audio, mime, locale, consent, api_key, client):
    try:
        result = transcribe(audio, mime, locale, consent, api_key, client)
        return {"transcript": result.text, "language": result.language,
                "uncertainty": result.uncertainty, "editable": True, "fallback": None}
    except SpeechUnavailable:
        return {"transcript": None, "language": locale, "uncertainty": "unavailable",
                "editable": True, "fallback": "text_or_retry"}
