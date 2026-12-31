"""Server-side Sarvam adapter. No audio is persisted by this client."""
import io
import wave
from dataclasses import dataclass

import httpx

MAX_BYTES = 2 * 1024 * 1024
LANGUAGES = {"mr-IN", "hi-IN", "en-IN"}


@dataclass(frozen=True)
class Transcript:
    text: str
    language: str | None
    uncertainty: str = "provider_confidence_unavailable"
    editable: bool = True
    language_fallback_used: bool = False
    language_probability: float | None = None
    language_detection_method: str = "explicit"


class SpeechUnavailable(Exception):
    """Offer text entry or a retry without creating a grievance."""


def validate_audio(audio: bytes, mime: str, locale: str, consent: bool) -> None:
    if consent is not True:
        raise ValueError("Consent required")
    if locale not in LANGUAGES | {"auto"} or mime not in {"audio/wav", "audio/x-wav"}:
        raise ValueError("Unsupported language or audio format")
    if not audio or len(audio) > MAX_BYTES:
        raise ValueError("Audio size outside limit")
    try:
        with wave.open(io.BytesIO(audio), "rb") as clip:
            if clip.getcomptype() != "NONE" or clip.getframerate() <= 0:
                raise ValueError("Unsupported WAV encoding")
            if clip.getnframes() / clip.getframerate() > 30:
                raise ValueError("Audio exceeds 30 seconds")
            if clip.getnframes() == 0:
                raise ValueError("Empty audio")
            # Reject truncated WAV files.
            expected = clip.getnframes() * clip.getnchannels() * clip.getsampwidth()
            if len(clip.readframes(clip.getnframes())) != expected:
                raise ValueError("Truncated audio")
    except (wave.Error, EOFError) as exc:
        raise ValueError("Invalid WAV") from exc



def transcribe(
    audio: bytes,
    mime: str,
    locale: str,
    consent: bool,
    api_key: str | None,
    client: httpx.Client,
) -> Transcript:
    validate_audio(audio, mime, locale, consent)

    if not api_key:
        raise SpeechUnavailable("Speech unavailable; use text or retry")

    automatic = locale == "auto"
    sarvam_locale = "unknown" if automatic else locale

    try:
        response = client.post(
            "https://api.sarvam.ai/speech-to-text",
            headers={"api-subscription-key": api_key},
            data={
                "model": "saaras:v4",
                "mode": "transcribe",
                "language_code": sarvam_locale,
            },
            files={"file": ("clip.wav", audio, "audio/wav")},
            timeout=15.0,
        )
        response.raise_for_status()
        data = response.json()

        text = data.get("transcript")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("Empty transcript")

        language = data.get("language_code")
        aliases = {"mr": "mr-IN", "hi": "hi-IN", "en": "en-IN"}
        detected = aliases.get(language, language) if isinstance(language, str) else None

        probability = data.get("language_probability")
        if probability is not None:
            if (
                isinstance(probability, bool)
                or not isinstance(probability, (int, float))
                or not 0 <= probability <= 1
            ):
                raise ValueError("Invalid language probability")
            probability = float(probability)

        fallback_used = detected not in LANGUAGES

        return Transcript(
            text=text.strip(),
            language=(
                None if automatic and fallback_used
                else locale if fallback_used
                else detected
            ),
            language_fallback_used=fallback_used,
            language_probability=probability,
            language_detection_method="automatic" if automatic else "explicit",
        )

    except (httpx.HTTPError, ValueError, TypeError, AttributeError) as exc:
        raise SpeechUnavailable(
            "Speech unavailable; use text or retry"
        ) from exc


TTS_MAX_CHARS = 500
TTS_SPEAKER = "anushka"
TTS_MODEL = "bulbul:v2"


@dataclass(frozen=True)
class SynthesizedSpeech:
    audio_base64: str
    mime_type: str = "audio/wav"
    language: str = "en-IN"
    provider: str = "sarvam"


def synthesize_speech(
    text: str,
    locale: str,
    api_key: str | None,
    client: httpx.Client,
) -> SynthesizedSpeech:
    """Synthesize speech audio via Sarvam Bulbul TTS. No audio is persisted."""
    clean_text = " ".join(text.split()).strip()
    if not clean_text:
        raise ValueError("Text must not be empty")
    if locale not in LANGUAGES:
        raise ValueError("Unsupported TTS language")
    if not api_key:
        raise SpeechUnavailable("Text-to-speech unavailable; use browser voice or read on screen")

    bounded_text = clean_text[:TTS_MAX_CHARS]
    try:
        response = client.post(
            "https://api.sarvam.ai/text-to-speech",
            headers={
                "api-subscription-key": api_key,
                "Content-Type": "application/json",
            },
            json={
                "inputs": [bounded_text],
                "target_language_code": locale,
                "speaker": TTS_SPEAKER,
                "model": TTS_MODEL,
                "enable_preprocessing": True,
            },
            timeout=15.0,
        )
        response.raise_for_status()
        data = response.json()
        audios = data.get("audios")
        if not isinstance(audios, list) or not audios or not isinstance(audios[0], str) or not audios[0].strip():
            raise ValueError("Empty TTS audio response")
        return SynthesizedSpeech(
            audio_base64=audios[0].strip(),
            mime_type="audio/wav",
            language=locale,
            provider="sarvam",
        )
    except (httpx.HTTPError, ValueError, TypeError, AttributeError) as exc:
        raise SpeechUnavailable(
            "Text-to-speech unavailable; use browser voice or read on screen"
        ) from exc
