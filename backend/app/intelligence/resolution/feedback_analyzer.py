"""Conservative feedback suggestions. Only authenticated actions can change state."""
from dataclasses import dataclass
from typing import Literal
import re


@dataclass(frozen=True)
class Feedback:
    label: Literal["confirm", "dispute", "unclear"]
    evidence: str


def analyze(text: str | None, explicit_action: str | None = None) -> Feedback:
    if explicit_action in ("confirm", "dispute"):
        return Feedback(explicit_action, "authenticated_action")
    normalized = " ".join((text or "").casefold().strip().split())
    # Exact short phrases avoid interpreting mixed or negated statements as confirmation.
    dispute = {"not resolved", "not fixed", "still not fixed", "still not resolved",
               "i disagree", "dispute", "no", "समस्या सुटली नाही", "अजून सुटले नाही",
               "समस्या हल नहीं हुई", "ठीक नहीं हुआ"}
    confirm = {"resolved", "fixed", "confirmed", "yes", "समस्या सुटली", "ठीक हो गया"}
    normalized = re.sub(r"[.!।]+$", "", normalized).strip()
    if normalized in dispute:
        return Feedback("dispute", "matched_dispute_phrase")
    if normalized in confirm:
        return Feedback("confirm", "matched_confirmation_phrase")
    return Feedback("unclear", "no_unambiguous_phrase")
