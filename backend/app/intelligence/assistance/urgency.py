"""Deterministic multilingual urgency and survival-risk signal detector (Phase 6.7).

Supports English, Hindi, and Marathi. Never downgrades an upstream verified
``survival_risk=True`` signal.
"""
from __future__ import annotations

from dataclasses import dataclass

_SURVIVAL_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "food_or_deprivation_risk",
        (
            "no money for food",
            "no food",
            "starving",
            "hungry",
            "cannot afford medicine",
            "no medicine",
            "खाने को पैसे नहीं",
            "भोजन नहीं",
            "राशन बंद",
            "अन्नासाठी पैसे नाहीत",
            "खायला नाही",
            "औषधासाठी पैसे नाहीत",
        ),
    ),
    (
        "life_or_safety_hazard",
        (
            "live wire",
            "electric shock",
            "electrocution",
            "open manhole",
            "building collapse",
            "sewage in drinking water",
            "contaminated water",
            "sick after drinking",
            "बिजली का तार",
            "खुला तार",
            "दूषित पानी",
            "गंदा पानी पीने",
            "उघडी विजेची तार",
            "दूषित पाणी",
            "सांडपाणी मिसळले",
        ),
    ),
    (
        "protection_or_violence_risk",
        (
            "domestic violence",
            "child safety",
            "child abuse",
            "harassment",
            "threat to life",
            "sexual assault",
            "घरेलू हिंसा",
            "बाल सुरक्षा",
            "कौटुंबिक हिंसाचार",
            "बाल सुरक्षा",
            "धमकी",
        ),
    ),
    (
        "medical_emergency_risk",
        (
            "medical emergency",
            "ambulance",
            "life threatening",
            "denied emergency treatment",
            "आपातकालीन इलाज",
            "तातडीचे उपचार",
        ),
    ),
)

_HIGH_URGENCY_KEYWORDS: tuple[str, ...] = (
    "urgent",
    "immediately",
    "stopped for months",
    "stopped for three months",
    "no water for",
    "burst pipeline",
    "pipeline burst",
    "तत्काल",
    "तातडीने",
    "पाइपलाइन फूट",
    "पाइपलाइन फुटली",
)


@dataclass(frozen=True)
class UrgencyAssessment:
    urgent_detected: bool
    survival_risk: bool
    signals: tuple[str, ...]
    recommended_priority: str | None


def detect_urgency(
    text: str,
    *,
    upstream_survival_risk: bool | None = None,
    default_priority: str | None = None,
) -> UrgencyAssessment:
    """Detect deterministic survival and high-urgency cues across EN/HI/MR."""
    lowered = (text or "").casefold()
    signals: list[str] = []
    survival_hit = upstream_survival_risk is True

    if upstream_survival_risk is True:
        signals.append("upstream_survival_risk")

    for label, phrases in _SURVIVAL_PATTERNS:
        if any(phrase in lowered for phrase in phrases):
            signals.append(label)
            survival_hit = True

    high_hit = any(kw in lowered for kw in _HIGH_URGENCY_KEYWORDS)
    if high_hit and not survival_hit:
        signals.append("high_urgency_language")

    if survival_hit:
        recommended: str | None = "CRITICAL"
    elif high_hit:
        recommended = "HIGH" if default_priority in (None, "LOW", "MEDIUM") else default_priority
    else:
        recommended = default_priority

    return UrgencyAssessment(
        urgent_detected=survival_hit or high_hit,
        survival_risk=survival_hit,
        signals=tuple(dict.fromkeys(signals)),
        recommended_priority=recommended,
    )
