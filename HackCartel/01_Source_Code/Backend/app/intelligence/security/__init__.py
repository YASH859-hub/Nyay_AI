"""Extension 02 — Reusable adversarial input, prompt-injection, and action authorization layer.

Deterministic authorization against server-derived CallerScope and active master policy
is the authoritative enforcement boundary. Signal detection provides privacy-safe audit
telemetry and untrusted-data isolation without ever rejecting genuine citizen grievances.
"""

from .guardrails import (
    AdversarialSignal,
    AdversarialSignalKind,
    EvidenceSanitizationResult,
    ProposedActionType,
    SecurityDecision,
    SecurityInspectionResult,
    UntrustedSourceType,
    frame_untrusted_text,
    inspect_untrusted_text,
    localize_security_notices,
    sanitize_llm_text_field,
    sanitize_retrieved_evidence_package,
    validate_proposed_action,
)

__all__ = [
    "AdversarialSignal",
    "AdversarialSignalKind",
    "EvidenceSanitizationResult",
    "ProposedActionType",
    "SecurityDecision",
    "SecurityInspectionResult",
    "UntrustedSourceType",
    "frame_untrusted_text",
    "inspect_untrusted_text",
    "localize_security_notices",
    "sanitize_llm_text_field",
    "sanitize_retrieved_evidence_package",
    "validate_proposed_action",
]
