"""Server-side Sarvam Text-to-Speech (TTS) adapter.

Official contract (verified against https://docs.sarvam.ai):
- Endpoint: ``POST https://api.sarvam.ai/text-to-speech``
- Auth header: ``api-subscription-key: <SARVAM_API_KEY>`` (backend-only)
- Model: ``bulbul:v3`` (default; lowercase case-sensitive speakers)
- REST JSON fields: ``text`` (<= 2,500 chars), ``language_code`` (BCP-47),
  ``model``, ``speaker``, ``pace`` (0.5-2.0), ``speech_sample_rate``,
  ``output_audio_codec`` (``wav`` default)
- Response JSON: ``{"request_id": "...", "audios": ["<base64>"]}``

Privacy & safety invariants:
- No audio is stored on disk or in the database.
- Raw text, API keys, and audio bytes are never logged or embedded in errors.
- English text is never sent to ``hi-IN`` or ``mr-IN`` synthesis, and
  Devanagari-only text is never sent to ``en-IN`` synthesis.
- Bounded timeout and bounded retries on transient errors only (never 4xx auth/validation).
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Callable
from dataclasses import dataclass
import re
import time

import httpx

SARVAM_TTS_URL = "https://api.sarvam.ai/text-to-speech"
DEFAULT_TTS_MODEL = "bulbul:v3"
DEFAULT_TTS_SAMPLE_RATE = 22050
DEFAULT_TTS_CODEC = "wav"
DEFAULT_TTS_CONTENT_TYPE = "audio/wav"
DEFAULT_TTS_PACE = 1.0
DEFAULT_TIMEOUT_SECONDS = 12.0
DEFAULT_MAX_RETRIES = 1
MAX_TTS_CHARS = 2500
MAX_AUDIO_BYTES = 4 * 1024 * 1024

RETRYABLE_STATUS_CODES = frozenset({429, 502, 503, 504})

LANGUAGE_TO_LOCALE: dict[str, str] = {
    "mr": "mr-IN",
    "hi": "hi-IN",
    "en": "en-IN",
}
LOCALE_TO_LANGUAGE: dict[str, str] = {v: k for k, v in LANGUAGE_TO_LOCALE.items()}
SUPPORTED_TTS_LOCALES = frozenset(LANGUAGE_TO_LOCALE.values())

# Verified lowercase case-sensitive speakers for bulbul:v3 (Sarvam docs).
DEFAULT_SPEAKERS: dict[str, str] = {
    "mr-IN": "priya",
    "hi-IN": "priya",
    "en-IN": "shubh",
}

# Explicit allowlist of static non-sensitive citizen UI messages.
# Prevents arbitrary free-form text or evidence from being sent via ui_message.
SAFE_UI_MESSAGES: dict[str, dict[str, str]] = {
    "saathi_welcome": {
        "en": (
            "Hello! I am Saathi. Describe or speak your problem — I will automatically fill "
            "your grievance title, category, and location so you can simply review and confirm."
        ),
        "hi": (
            "नमस्ते! मैं साथी हूँ। अपनी समस्या लिखें या बोलकर बताएं — मैं शीर्षक, श्रेणी और "
            "स्थान अपने आप भर दूँगा, ताकि आप बस जाँच कर पुष्टि कर सकें।"
        ),
        "mr": (
            "नमस्कार! मी साथी आहे. तुमची समस्या लिहा किंवा बोलून सांगा — मी शीर्षक, श्रेणी "
            "आणि स्थान आपोआप भरेन, म्हणजे तुम्हाला फक्त तपासून पुष्टी करायची आहे."
        ),
    },
    "voice_intake_hint": {
        "en": "Record up to 30 seconds in English, Hindi, or Marathi (PCM WAV, max 2 MiB).",
        "hi": "अंग्रेजी, हिंदी या मराठी में 30 सेकंड तक रिकॉर्ड करें (PCM WAV, अधिकतम 2 MiB)।",
        "mr": "इंग्रजी, हिंदी किंवा मराठीत 30 सेकंदांपर्यंत रेकॉर्ड करा (PCM WAV, कमाल 2 MiB).",
    },
    "resolution_decision_prompt": {
        "en": (
            "Say whether you accept the resolution, want to dispute it, or want to reopen "
            "the grievance. Nothing is submitted until you confirm."
        ),
        "hi": (
            "बताएं कि क्या आप समाधान स्वीकार करते हैं, इस पर आपत्ति जताना चाहते हैं, या "
            "शिकायत फिर से खोलना चाहते हैं। आपकी पुष्टि के बिना कुछ भी जमा नहीं होगा।"
        ),
        "mr": (
            "तुम्हाला समाधान मान्य आहे का, आक्षेप नोंदवायचा आहे का, किंवा तक्रार पुन्हा "
            "उघडायची आहे का ते सांगा. तुमच्या पुष्टीशिवाय काहीही जमा केले जाणार नाही."
        ),
    },
    "voice_captured": {
        "en": "Voice captured. Please review or edit the text below and press Send.",
        "hi": "आवाज़ कैप्चर हो गई। कृपया नीचे दिए गए पाठ की समीक्षा या संपादन करें और भेजें दबाएँ।",
        "mr": "आवाज कॅप्चर झाला. कृपया खालील मजकूर तपासा किंवा संपादित करा आणि पाठवा दाबा.",
    },
    "voice_captured_segment": {
        "en": "Voice captured. 30 second segment recorded. Tap the microphone again to add more, or press Send.",
        "hi": "आवाज़ कैप्चर हो गई। 30 सेकंड का भाग रिकॉर्ड हुआ। और जोड़ने के लिए फिर से माइक दबाएँ, या भेजें दबाएँ।",
        "mr": "आवाज कॅप्चर झाला. 30 सेकंदांचा भाग रेकॉर्ड झाला. आणखी जोडण्यासाठी पुन्हा माईक दाबा, किंवा पाठवा दाबा.",
    },
}

_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_LATIN_LETTER_RE = re.compile(r"[A-Za-z]")

_STATUS_LABELS: dict[str, dict[str, str]] = {
    "SUBMITTED": {"en": "Submitted", "hi": "दर्ज की गई", "mr": "नोंदवली"},
    "ASSIGNED": {"en": "Assigned", "hi": "सौंपी गई", "mr": "नियुक्त"},
    "IN_PROGRESS": {"en": "In Progress", "hi": "प्रगति पर", "mr": "प्रगतीपथावर"},
    "REOPENED": {"en": "Reopened", "hi": "फिर से खोली गई", "mr": "पुन्हा उघडली"},
    "RESOLVED": {"en": "Resolved", "hi": "समाधान हुआ", "mr": "निकाली"},
    "CLOSED": {"en": "Closed", "hi": "बंद", "mr": "बंद"},
}


def build_submission_confirmation_text(
    *,
    language: str,
    tracking_number: str,
    status: str,
    department_name: str | None = None,
    sla_days: int | None = None,
) -> str:
    """Build faithful post-submit spoken confirmation from persisted grievance fields only.

    Never invents status, department, deadline, or resolution outcomes.
    """
    lang, _ = normalize_tts_language(language)
    clean_tracking = tracking_number.strip()
    raw_status = status.strip().upper()
    localized_status = _STATUS_LABELS.get(raw_status, {}).get(lang, status.strip())
    clean_dept = department_name.strip() if isinstance(department_name, str) and department_name.strip() else None
    has_sla = isinstance(sla_days, int) and not isinstance(sla_days, bool) and sla_days > 0

    if lang == "hi":
        parts = [
            f"आपकी शिकायत दर्ज कर ली गई है। ट्रैकिंग नंबर {clean_tracking}।",
            f"स्थिति: {localized_status}।",
        ]
        if clean_dept:
            parts.append(f"विभाग: {clean_dept}।")
        if has_sla:
            parts.append(f"आधिकारिक समय सीमा: {sla_days} दिन।")
        return " ".join(parts)

    if lang == "mr":
        parts = [
            f"तुमची तक्रार नोंदवली गेली आहे. ट्रॅकिंग क्रमांक {clean_tracking}.",
            f"स्थिती: {localized_status}.",
        ]
        if clean_dept:
            parts.append(f"विभाग: {clean_dept}.")
        if has_sla:
            parts.append(f"अधिकृत कालमर्यादा: {sla_days} दिवस.")
        return " ".join(parts)

    parts = [
        f"Your grievance has been submitted. Tracking number {clean_tracking}.",
        f"Status: {localized_status}.",
    ]
    if clean_dept:
        parts.append(f"Department: {clean_dept}.")
    if has_sla:
        parts.append(f"Official SLA target: {sla_days} day(s).")
    return " ".join(parts)


class TTSUnavailable(Exception):
    """Sanitized failure code for unavailable or rejected server-side TTS."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class SynthesizedAudio:
    audio_base64: str
    content_type: str
    language: str
    locale: str
    model: str
    speaker: str
    provider: str = "sarvam"


def normalize_tts_language(language_or_locale: str) -> tuple[str, str]:
    """Return ``(language, locale)`` for mr/hi/en or raise ``TTSUnavailable``."""
    raw = language_or_locale.strip().replace("_", "-")
    lowered = raw.casefold()
    if lowered in LANGUAGE_TO_LOCALE:
        return lowered, LANGUAGE_TO_LOCALE[lowered]
    for locale, lang in LOCALE_TO_LANGUAGE.items():
        if lowered == locale.casefold():
            return lang, locale
    raise TTSUnavailable("unsupported_language")


def text_matches_tts_language(text: str, language: str) -> bool:
    """Prevent feeding English text to hi-IN/mr-IN voices or Devanagari-only text to en-IN."""
    dev_count = len(_DEVANAGARI_RE.findall(text))
    latin_count = len(_LATIN_LETTER_RE.findall(text))
    if language in {"mr", "hi"}:
        # Must contain Devanagari (allow minor numbers/acronyms like "PCM WAV" or "2 MiB").
        return dev_count > 0
    if language == "en":
        # Must contain Latin letters and not be primarily Devanagari.
        return latin_count > 0 and dev_count < max(1, latin_count * 0.25)
    return False


def synthesize_speech(
    *,
    text: str,
    language: str,
    api_key: str | None,
    client: httpx.Client,
    model: str = DEFAULT_TTS_MODEL,
    speaker: str | None = None,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    max_retries: int = DEFAULT_MAX_RETRIES,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> SynthesizedAudio:
    """Synthesize speech via Sarvam ``POST /text-to-speech`` without storing audio."""
    lang, locale = normalize_tts_language(language)
    cleaned = text.strip()
    if not cleaned:
        raise TTSUnavailable("empty_text")
    if len(cleaned) > MAX_TTS_CHARS:
        raise TTSUnavailable("text_too_long")
    if not text_matches_tts_language(cleaned, lang):
        raise TTSUnavailable("language_script_mismatch")

    clean_key = (api_key or "").strip()
    if not clean_key:
        raise TTSUnavailable("provider_not_configured")

    chosen_speaker = (speaker or DEFAULT_SPEAKERS[locale]).strip()
    payload = {
        "text": cleaned,
        "language_code": locale,
        "model": model,
        "speaker": chosen_speaker,
        "pace": DEFAULT_TTS_PACE,
        "speech_sample_rate": DEFAULT_TTS_SAMPLE_RATE,
        "output_audio_codec": DEFAULT_TTS_CODEC,
    }
    headers = {
        "api-subscription-key": clean_key,
        "Content-Type": "application/json",
    }

    bounded_retries = max(0, min(max_retries, 2))
    last_reason = "provider_unavailable"

    for attempt in range(bounded_retries + 1):
        try:
            response = client.post(
                SARVAM_TTS_URL,
                headers=headers,
                json=payload,
                timeout=timeout_seconds,
            )
        except httpx.TimeoutException:
            last_reason = "provider_timeout"
            if attempt < bounded_retries:
                sleep_fn(0.25 * (attempt + 1))
                continue
            raise TTSUnavailable(last_reason) from None
        except httpx.HTTPError:
            last_reason = "provider_unavailable"
            if attempt < bounded_retries:
                sleep_fn(0.25 * (attempt + 1))
                continue
            raise TTSUnavailable(last_reason) from None

        if response.status_code in RETRYABLE_STATUS_CODES:
            last_reason = "provider_rate_limited" if response.status_code == 429 else "provider_unavailable"
            if attempt < bounded_retries:
                sleep_fn(0.25 * (attempt + 1))
                continue
            raise TTSUnavailable(last_reason)

        if response.status_code >= 400:
            raise TTSUnavailable("provider_rejected_request")

        try:
            body = response.json()
        except ValueError:
            raise TTSUnavailable("invalid_audio_response") from None

        if not isinstance(body, dict):
            raise TTSUnavailable("invalid_audio_response")

        audios = body.get("audios")
        if not isinstance(audios, list) or not audios or not isinstance(audios[0], str):
            raise TTSUnavailable("invalid_audio_response")

        raw_b64 = "".join(audios[0].split())
        if not raw_b64:
            raise TTSUnavailable("invalid_audio_response")

        try:
            decoded = base64.b64decode(raw_b64, validate=True)
        except (binascii.Error, ValueError):
            raise TTSUnavailable("invalid_audio_response") from None

        if not decoded or len(decoded) > MAX_AUDIO_BYTES:
            raise TTSUnavailable("invalid_audio_response")

        canonical_b64 = base64.b64encode(decoded).decode("ascii")
        return SynthesizedAudio(
            audio_base64=canonical_b64,
            content_type=DEFAULT_TTS_CONTENT_TYPE,
            language=lang,
            locale=locale,
            model=model,
            speaker=chosen_speaker,
        )

    raise TTSUnavailable(last_reason)
