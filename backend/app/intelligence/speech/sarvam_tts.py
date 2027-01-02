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
    "chat_analyzing": {
        "en": "Analysing your complaint and preparing your grievance details...",
        "hi": "आपकी शिकायत का विश्लेषण किया जा रहा है और विवरण तैयार हो रहा है...",
        "mr": "तुमच्या तक्रारीचे विश्लेषण करून तपशील तयार केले जात आहेत...",
    },
    "chat_more_detail": {
        "en": "Please explain your problem in a little more detail (at least 20 characters, including locality or issue details).",
        "hi": "कृपया अपनी समस्या का थोड़ा अधिक विवरण दें (कम से कम 20 अक्षर, स्थान या समस्या के विवरण सहित)।",
        "mr": "कृपया तुमची समस्या थोडी अधिक सविस्तर सांगा (किमान 20 अक्षरे, परिसर किंवा समस्येच्या तपशिलासह).",
    },
    "chat_prepared_fallback": {
        "en": "I saved your complaint description, but could not auto-classify everything. Please pick the category and taluka in the form below.",
        "hi": "मैंने आपकी शिकायत का विवरण सहेज लिया है, लेकिन सभी जानकारी अपने आप वर्गीकृत नहीं हो सकी। कृपया नीचे श्रेणी और तालुका चुनें।",
        "mr": "मी तुमचे तक्रार वर्णन जतन केले आहे, पण सर्व तपशील आपोआप वर्गीकृत होऊ शकले नाहीत. कृपया खाली श्रेणी आणि तालुका निवडा.",
    },
    "chat_policy_passed": {
        "en": "All policy questions passed validation. You can now review and confirm your grievance.",
        "hi": "सभी नीति प्रश्न सत्यापित हो गए हैं। अब आप अपनी शिकायत की समीक्षा और पुष्टि कर सकते हैं।",
        "mr": "सर्व धोरण प्रश्न यशस्वीपणे तपासले गेले आहेत. आता तुम्ही तक्रारीचे पुनरावलोकन करून पुष्टी करू शकता.",
    },
    "chat_policy_invalid": {
        "en": "Some required policy answers are missing or invalid. Please check the highlighted questions.",
        "hi": "कुछ आवश्यक नीति उत्तर अधूरे या अमान्य हैं। कृपया चिह्नित प्रश्नों की जाँच करें।",
        "mr": "काही आवश्यक धोरण उत्तरे अपूर्ण किंवा अमान्य आहेत. कृपया चिन्हांकित प्रश्न तपासा.",
    },
    "chat_tracking_loading": {
        "en": "I am retrieving your grievance status...",
        "hi": "मैं आपकी शिकायत की स्थिति प्राप्त कर रहा हूँ...",
        "mr": "मी तुमच्या तक्रारीची स्थिती तपासत आहे...",
    },
    "chat_tracking_not_found": {
        "en": "I could not find that grievance. Please check the tracking number and try again.",
        "hi": "मुझे वह शिकायत नहीं मिली। कृपया ट्रैकिंग नंबर जाँचकर फिर से प्रयास करें।",
        "mr": "मला ती तक्रार सापडली नाही. कृपया ट्रॅकिंग क्रमांक तपासून पुन्हा प्रयत्न करा.",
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


# Display-only Hindi/Marathi category names mirroring frontend/src/i18n/masterLabels.ts.
_CATEGORY_LABELS_LOCALIZED: dict[str, dict[str, str]] = {
    "C001": {"hi": "सड़कें और बुनियादी ढांचा", "mr": "रस्ते आणि पायाभूत सुविधा"},
    "C002": {"hi": "सड़कें और बुनियादी ढांचा", "mr": "रस्ते आणि पायाभूत सुविधा"},
    "C003": {"hi": "जल आपूर्ति", "mr": "पाणीपुरवठा"},
    "C004": {"hi": "जल आपूर्ति", "mr": "पाणीपुरवठा"},
    "C005": {"hi": "जल आपूर्ति", "mr": "पाणीपुरवठा"},
    "C006": {"hi": "स्वच्छता और कचरा प्रबंधन", "mr": "स्वच्छता आणि कचरा व्यवस्थापन"},
    "C007": {"hi": "स्वच्छता और कचरा प्रबंधन", "mr": "स्वच्छता आणि कचरा व्यवस्थापन"},
    "C008": {"hi": "जल निकासी और बाढ़", "mr": "निचरा आणि पूर"},
    "C009": {"hi": "स्ट्रीट लाइट और बिजली", "mr": "पथदिवे आणि वीज"},
    "C010": {"hi": "स्ट्रीट लाइट और बिजली", "mr": "पथदिवे आणि वीज"},
    "C011": {"hi": "सार्वजनिक स्वास्थ्य सेवाएं", "mr": "सार्वजनिक आरोग्य सेवा"},
    "C012": {"hi": "सार्वजनिक स्वास्थ्य सेवाएं", "mr": "सार्वजनिक आरोग्य सेवा"},
    "C013": {"hi": "राजस्व और भूमि अभिलेख", "mr": "महसूल आणि भूमी अभिलेख"},
    "C014": {"hi": "राजस्व और भूमि अभिलेख", "mr": "महसूल आणि भूमी अभिलेख"},
    "C015": {"hi": "ग्रामीण नागरिक सेवाएं", "mr": "ग्रामीण नागरी सेवा"},
    "C016": {"hi": "नगर नागरिक सेवाएं", "mr": "नगर नागरी सेवा"},
    "C019": {"hi": "सामाजिक कल्याण", "mr": "सामाजिक कल्याण"},
    "C020": {"hi": "शिक्षा", "mr": "शिक्षण"},
    "C021": {"hi": "परिवहन", "mr": "वाहतूक"},
    "C022": {"hi": "कृषि", "mr": "कृषी"},
    "C023": {"hi": "कृषि", "mr": "कृषी"},
    "C024": {"hi": "पशुपालन", "mr": "पशुसंवर्धन"},
    "C025": {"hi": "खाद्य और नागरिक आपूर्ति", "mr": "अन्न आणि नागरी पुरवठा"},
    "C027": {"hi": "आपदा प्रबंधन", "mr": "आपत्ती व्यवस्थापन"},
    "C028": {"hi": "जिला समन्वय", "mr": "जिल्हा समन्वय"},
    "C029": {"hi": "जिला समन्वय", "mr": "जिल्हा समन्वय"},
}


def build_draft_summary_text(
    *,
    language: str,
    category_id: str,
    category_name: str,
    department_name: str,
    taluka_name: str | None = None,
) -> str:
    """Build safe spoken draft summary strictly from authoritative master fields.

    Never includes raw citizen title, description, address, or evidence.
    Preserves official department proper nouns and avoids duplicate 'Nanded, Nanded'.
    """
    lang, _ = normalize_tts_language(language)
    localized_cat = _CATEGORY_LABELS_LOCALIZED.get(category_id, {}).get(lang, category_name.strip())
    clean_dept = department_name.strip()
    clean_taluka = taluka_name.strip() if isinstance(taluka_name, str) and taluka_name.strip() else None

    if lang == "mr":
        parts = [
            "मी तुमच्या तक्रारीचे तपशील तयार केले आहेत.",
            f"श्रेणी: {localized_cat} ({clean_dept}).",
        ]
        if clean_taluka:
            loc = "नांदेड जिल्हा" if clean_taluka.casefold() == "nanded" else f"{clean_taluka}, नांदेड जिल्हा"
            parts.append(f"ठिकाण: {loc}.")
        parts.append("कृपया खालील सारांश तपासा, बदल करण्यासाठी संपादित करा निवडा आणि पुढे जाण्यासाठी पुष्टी करा.")
        return " ".join(parts)

    if lang == "hi":
        parts = [
            "मैंने आपकी शिकायत का विवरण तैयार कर दिया है।",
            f"श्रेणी: {localized_cat} ({clean_dept})।",
        ]
        if clean_taluka:
            loc = "नांदेड जिला" if clean_taluka.casefold() == "nanded" else f"{clean_taluka}, नांदेड जिला"
            parts.append(f"स्थान: {loc}।")
        parts.append("कृपया नीचे दिया गया सारांश देखें, बदलने के लिए संपादित करें चुनें और आगे बढ़ने के लिए पुष्टि करें।")
        return " ".join(parts)

    parts = [
        "I have prepared your grievance details.",
        f"Category: {category_name.strip()} ({clean_dept}).",
    ]
    if clean_taluka:
        loc = "Nanded District" if clean_taluka.casefold() == "nanded" else f"{clean_taluka}, Nanded District"
        parts.append(f"Location: {loc}.")
    parts.append("Please review the summary below, click Edit if you want to change anything, and confirm to continue.")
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
