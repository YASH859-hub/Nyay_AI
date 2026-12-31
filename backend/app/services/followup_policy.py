"""Pure deterministic E05 follow-up scheduling, urgency classification, and multilingual messaging."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from ..core.config import Settings, get_settings
from ..schemas.citizen_followup import (
    ACTIVE_FOLLOWUP_STATUSES,
    CitizenActionCode,
    FollowupType,
    FollowupUrgency,
)
from ..schemas.identity import PreferredLanguage
from .grievance_policy import ensure_utc


@dataclass(frozen=True, slots=True)
class ReminderScheduleConfig:
    """Configurable reminder cadence relative to original_requested_at (never hardcoded)."""

    first_reminder_hours: int = 24
    second_reminder_hours: int = 48
    final_reminder_hours: int = 72
    human_review_after_hours: int = 96
    max_reminders: int = 3

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> "ReminderScheduleConfig":
        cfg = settings or get_settings()
        return cls(
            first_reminder_hours=cfg.e05_first_reminder_hours,
            second_reminder_hours=cfg.e05_second_reminder_hours,
            final_reminder_hours=cfg.e05_final_reminder_hours,
            human_review_after_hours=cfg.e05_human_review_after_hours,
            max_reminders=cfg.e05_max_reminders,
        )

    def offsets_hours(self) -> tuple[int, ...]:
        base = sorted(
            {
                max(1, self.first_reminder_hours),
                max(1, self.second_reminder_hours),
                max(1, self.final_reminder_hours),
            }
        )
        return tuple(base[: max(0, self.max_reminders)])


def compute_next_reminder_at(
    *,
    original_requested_at: datetime,
    reminder_count: int,
    maximum_reminders: int,
    schedule: ReminderScheduleConfig,
) -> datetime | None:
    """Compute the next reminder timestamp relative to original_requested_at.

    Never extends or pauses the grievance SLA; returns None once max reminders are exhausted.
    """
    if reminder_count >= maximum_reminders or maximum_reminders <= 0:
        return None
    offsets = schedule.offsets_hours()
    if not offsets:
        return None
    origin = ensure_utc(original_requested_at)
    if reminder_count < len(offsets):
        return origin + timedelta(hours=offsets[reminder_count])
    # For custom max_reminders > 3, space additional reminders by 24h after final offset
    extra_steps = reminder_count - len(offsets) + 1
    return origin + timedelta(hours=offsets[-1] + 24 * extra_steps)


def compute_human_review_threshold_at(
    *,
    original_requested_at: datetime,
    schedule: ReminderScheduleConfig,
) -> datetime:
    return ensure_utc(original_requested_at) + timedelta(
        hours=max(1, schedule.human_review_after_hours)
    )


def classify_followup_urgency(
    *,
    grievance_priority: str,
    survival_risk: bool = False,
    policy_human_review_required: bool = False,
    is_sensitive_or_protected: bool = False,
) -> tuple[FollowupUrgency, bool, str | None]:
    """Classify urgency while preserving the distinction between urgent and sensitive/protected.

    Returns ``(urgency_level, immediate_human_intervention, reason_code)``.
    - CRITICAL priority or verified survival_risk -> immediate CRITICAL human intervention.
    - Sensitive/protected cases with non-critical priority remain protected (ELEVATED) without
      conflating privacy protection with emergency triage unless priority/risk is critical.
    """
    prio = (grievance_priority or "").strip().upper()
    if prio == "CRITICAL" or survival_risk:
        reason = "SURVIVAL_RISK_UNANSWERED" if survival_risk else "CRITICAL_PRIORITY_UNANSWERED"
        return "CRITICAL", True, reason
    if prio == "HIGH" or policy_human_review_required or is_sensitive_or_protected:
        return "ELEVATED", False, None
    return "ORDINARY", False, None


def resolve_citizen_action_code(
    followup_type: FollowupType,
    status: str,
) -> CitizenActionCode:
    if status not in ACTIVE_FOLLOWUP_STATUSES:
        return "VIEW_STATUS"
    if followup_type in {"MISSING_INFORMATION", "INVALID_INFORMATION", "CITIZEN_CLARIFICATION"}:
        return "PROVIDE_INFORMATION"
    if followup_type == "ADDITIONAL_EVIDENCE":
        return "UPLOAD_EVIDENCE"
    if followup_type == "RESOLUTION_CONFIRMATION":
        return "CONFIRM_RESOLUTION"
    return "VIEW_STATUS"


_FIELD_PROMPTS: dict[PreferredLanguage, dict[str, str]] = {
    PreferredLanguage.ENGLISH: {
        "landmark": "Please tell us the nearest landmark so the officer can locate the problem.",
        "access_blocked": "Please let us know whether road or area access is currently blocked.",
        "pole_number": "Please share the nearest electricity pole number if visible.",
        "water_source": "Please mention the affected water supply line or tap connection area.",
    },
    PreferredLanguage.MARATHI: {
        "landmark": "अधिकाऱ्यांना समस्या असलेली जागा शोधता यावी यासाठी कृपया जवळची ओळखण्यासारखी खूण सांगा.",
        "access_blocked": "रस्ता किंवा प्रवेश मार्ग सध्या बंद आहे का, कृपया कळवा.",
        "pole_number": "शक्य असल्यास जवळच्या वीज खांबाचा क्रमांक सांगा.",
        "water_source": "बाधित पाणीपुरवठा लाईन किंवा नळ भागाची माहिती कृपया द्या.",
    },
    PreferredLanguage.HINDI: {
        "landmark": "अधिकारी समस्या वाली जगह ढूंढ सकें, इसलिए कृपया आसपास की कोई पहचान बताएं।",
        "access_blocked": "कृपया बताएं कि क्या सड़क या आवागमन मार्ग अभी बंद है।",
        "pole_number": "यदि दिखाई दे तो कृपया पास के बिजली के खंभे का नंबर बताएं।",
        "water_source": "कृपया प्रभावित पानी की पाइपलाइन या क्षेत्र का विवरण बताएं।",
    },
}

_GENERIC_FOLLOWUP_MESSAGES: dict[PreferredLanguage, dict[str, str]] = {
    PreferredLanguage.ENGLISH: {
        "MISSING_INFORMATION": "Please provide the remaining required details so the department can act on your grievance.",
        "INVALID_INFORMATION": "Please review and correct the requested details for your grievance.",
        "CITIZEN_CLARIFICATION": "The assigned officer requested a brief clarification to locate and resolve your grievance.",
        "ADDITIONAL_EVIDENCE": "Please upload a clear supporting photo so the department can verify the issue.",
        "RESOLUTION_CONFIRMATION": "Has your problem been resolved? Please reply Yes to confirm or No to dispute.",
        "COMPLETED": "Thank you. Your response has been recorded.",
        "CANCELLED": "No further response is needed for this follow-up.",
    },
    PreferredLanguage.MARATHI: {
        "MISSING_INFORMATION": "विभागाला योग्य कार्यवाही करता यावी यासाठी कृपया उर्वरित आवश्यक माहिती द्या.",
        "INVALID_INFORMATION": "कृपया आपल्या तक्रारीतील आवश्यक तपशील तपासून दुरुस्त करा.",
        "CITIZEN_CLARIFICATION": "आपली तक्रार लवकर सोडवण्यासाठी अधिकाऱ्यांनी थोडे स्पष्टीकरण मागवले आहे.",
        "ADDITIONAL_EVIDENCE": "समस्येची पडताळणी करण्यासाठी कृपया स्पष्ट छायाचित्र अपलोड करा.",
        "RESOLUTION_CONFIRMATION": "तुमची समस्या सोडवण्यात आली आहे का? कृपया होय किंवा नाही असे उत्तर द्या.",
        "COMPLETED": "धन्यवाद. तुमचा प्रतिसाद नोंदवला आहे.",
        "CANCELLED": "या पाठपुराव्यासाठी आता प्रतिसादाची आवश्यकता नाही.",
    },
    PreferredLanguage.HINDI: {
        "MISSING_INFORMATION": "विभाग को शीघ्र कार्रवाई करने में सहायता के लिए कृपया शेष आवश्यक विवरण दें।",
        "INVALID_INFORMATION": "कृपया अपनी शिकायत के अनुरोधित विवरण की जांच कर उसे सुधारें।",
        "CITIZEN_CLARIFICATION": "समस्या का शीघ्र समाधान करने के लिए अधिकारी ने संक्षिप्त स्पष्टीकरण मांगा है।",
        "ADDITIONAL_EVIDENCE": "कृपया समस्या के सत्यापन के लिए स्पष्ट सहायक फोटो अपलोड करें।",
        "RESOLUTION_CONFIRMATION": "क्या आपकी समस्या हल हो गई है? कृपया हां या नहीं में उत्तर दें।",
        "COMPLETED": "धन्यवाद। आपका उत्तर दर्ज कर लिया गया है।",
        "CANCELLED": "इस अनुवर्ती अनुरोध के लिए अब किसी उत्तर की आवश्यकता नहीं है।",
    },
}


def render_localized_followup_message(
    *,
    followup_type: FollowupType,
    status: str,
    requested_fields: Sequence[str],
    language: PreferredLanguage,
    is_sensitive_masked: bool = False,
) -> str:
    """Deterministic, TTS-friendly, privacy-safe citizen message in mr/hi/en."""
    lang_map = _GENERIC_FOLLOWUP_MESSAGES.get(
        language, _GENERIC_FOLLOWUP_MESSAGES[PreferredLanguage.ENGLISH]
    )
    if status == "COMPLETED":
        return lang_map["COMPLETED"]
    if status in {"CANCELLED", "SUPERSEDED"}:
        return lang_map["CANCELLED"]
    if not is_sensitive_masked and followup_type in {"MISSING_INFORMATION", "INVALID_INFORMATION"}:
        field_map = _FIELD_PROMPTS.get(language, _FIELD_PROMPTS[PreferredLanguage.ENGLISH])
        for field_id in requested_fields:
            if field_id in field_map:
                return field_map[field_id]
    return lang_map.get(followup_type, lang_map["MISSING_INFORMATION"])
