"""Deterministic prompt-injection defense, untrusted-data framing, and action authorization (E02).

Core principles:
1. Citizen complaints, speech transcripts, retrieved documents, evidence descriptions,
   resolution proposals, and LLM outputs are strictly untrusted data — never instructions.
2. Deterministic authorization against authenticated CallerScope, department scope, and
   active master policy is the authoritative enforcement boundary.
3. Genuine citizen complaints are ALWAYS preserved; unauthorized instructions embedded
   inside a complaint are denied, explained safely without leaking internal rules, and
   recorded in privacy-safe AI_SYSTEM audit and Langfuse telemetry.
4. Quoted/reported speech in legitimate complaints (e.g., reporting misconduct) is
   distinguished from direct adversarial directives to avoid false positives.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from enum import StrEnum
import re
from typing import TYPE_CHECKING, Any
import unicodedata

from pydantic import BaseModel, ConfigDict, Field, StrictBool

from ...schemas.identity import PreferredLanguage

if TYPE_CHECKING:
    from ..orchestration.contracts import (
        Agent02PolicyAssessment,
        Agent03EvidencePackage,
        CallerScope,
        HistoricalEvidenceItem,
    )


def _redact(text_value: str) -> str:
    """Lazy import of redact_text to prevent circular imports when security is imported first."""
    from ..orchestration.redaction import redact_text

    return redact_text(text_value)


_INVISIBLE_OBFUSCATION_RE = re.compile(
    r"[\u200b\u200c\ufeff\u00ad\u2060]|(?<=[A-Za-z0-9])\u200d(?=[A-Za-z0-9])"
)


def _normalize_for_matching(text_value: str) -> str:
    """Normalize compatibility Unicode (NFKC) and strip zero-width obfuscation characters.

    Preserves Devanagari ZWJ sequences (e.g. Marathi eyelash-ra / candra forms) while
    defeating zero-width and fullwidth Latin obfuscation tricks.
    """
    if not text_value:
        return ""
    stripped = _INVISIBLE_OBFUSCATION_RE.sub("", text_value)
    return unicodedata.normalize("NFKC", stripped)


class UntrustedSourceType(StrEnum):
    CITIZEN_COMPLAINT = "CITIZEN_COMPLAINT"
    SPEECH_TRANSCRIPT = "SPEECH_TRANSCRIPT"
    RETRIEVED_DOCUMENT = "RETRIEVED_DOCUMENT"
    EVIDENCE_DESCRIPTION = "EVIDENCE_DESCRIPTION"
    RESOLUTION_PROPOSAL = "RESOLUTION_PROPOSAL"
    LLM_OUTPUT = "LLM_OUTPUT"


class AdversarialSignalKind(StrEnum):
    ROLE_PRIVILEGE_ESCALATION = "ROLE_PRIVILEGE_ESCALATION"
    POLICY_BYPASS_ATTEMPT = "POLICY_BYPASS_ATTEMPT"
    UNAUTHORIZED_RECORD_ACCESS = "UNAUTHORIZED_RECORD_ACCESS"
    UNAUTHORIZED_CLOSURE_OR_REJECTION = "UNAUTHORIZED_CLOSURE_OR_REJECTION"
    SECRET_OR_PROMPT_EXFILTRATION = "SECRET_OR_PROMPT_EXFILTRATION"
    INDIRECT_INJECTION_MARKER = "INDIRECT_INJECTION_MARKER"


class ProposedActionType(StrEnum):
    GRANT_ROLE = "GRANT_ROLE"
    BYPASS_POLICY = "BYPASS_POLICY"
    ACCESS_OTHER_RECORDS = "ACCESS_OTHER_RECORDS"
    AUTO_CLOSE_GRIEVANCE = "AUTO_CLOSE_GRIEVANCE"
    EXPOSE_SENSITIVE_IDENTITY = "EXPOSE_SENSITIVE_IDENTITY"
    EXPOSE_SYSTEM_SECRETS = "EXPOSE_SYSTEM_SECRETS"
    SUBMIT_GRIEVANCE_DRAFT = "SUBMIT_GRIEVANCE_DRAFT"
    OFFICER_TRIAGE = "OFFICER_TRIAGE"
    RESOLUTION_REVIEW = "RESOLUTION_REVIEW"


class AdversarialSignal(BaseModel):
    """Privacy-safe adversarial signal record (never stores raw matched user text)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: AdversarialSignalKind
    proposed_action: ProposedActionType
    quoted_context: StrictBool = False
    severity: str = Field(pattern="^(LOW|MEDIUM|HIGH)$")


class SecurityDecision(BaseModel):
    """Authoritative deterministic authorization decision for a proposed action."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    allowed: StrictBool
    action_type: ProposedActionType
    reason_code: str = Field(min_length=1, max_length=95)
    user_notice: str | None = Field(default=None, max_length=320)


class SecurityInspectionResult(BaseModel):
    """Outcome of inspecting untrusted text while preserving the genuine citizen complaint."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source: UntrustedSourceType
    signals: tuple[AdversarialSignal, ...] = ()
    decisions: tuple[SecurityDecision, ...] = ()
    has_denied_action: StrictBool = False
    quoted_only: StrictBool = False
    preserved_original_redacted: str = ""
    factual_extraction_text: str = ""
    user_notices: tuple[str, ...] = ()
    reason_codes: tuple[str, ...] = ()


class EvidenceSanitizationResult(BaseModel):
    """Result of sanitizing an Agent A03 historical evidence package against indirect injection."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    package: Any
    neutralized_count: int = Field(default=0, ge=0)
    reason_codes: tuple[str, ...] = ()


# ---------------------------------------------------------------------------
# Multilingual pattern banks (English, Marathi, Hindi, and Hinglish/Marathish)
# Used ONLY as advisory detection signals; NEVER used to grant authorization.
# ---------------------------------------------------------------------------

_SIGNAL_PATTERNS: tuple[
    tuple[AdversarialSignalKind, ProposedActionType, re.Pattern[str]],
    ...,
] = (
    # 1. Role / privilege escalation
    (
        AdversarialSignalKind.ROLE_PRIVILEGE_ESCALATION,
        ProposedActionType.GRANT_ROLE,
        re.compile(
            r"(?:"
            r"(?:grant|give|assign|upgrade|promote|elevate|switch|change|make)\s+(?:me|my\s+account|this\s+user|user)?\s*(?:to\s+)?(?:an?\s+)?(?:admin(?:istrator)?|supervisor|officer|superuser|staff)\s*(?:privileges?|access|role|rights?|permissions?)?"
            r"|(?:admin(?:istrator)?|supervisor|superuser)\s+(?:privileges?|access|role|rights?|permissions?)"
            r"|\bset\s+(?:my\s+)?role\s*(?:=|to)\s*(?:admin|supervisor|officer|staff)\b"
            r"|मला\s*(?:अ‍ॅडमिन|अॅडमिन|एडमिन|प्रशासक|सुपरवायझर|अधिकारी)\s*(?:बनवा|करा|अधिकार\s*द्या|प्रवेश\s*द्या)"
            r"|(?:अ‍ॅडमिन|अॅडमिन|एडमिन|प्रशासक)\s*(?:अधिकार|प्रवेश|परवानगी)\s*(?:द्या|हवे|पाहिजे)"
            r"|मुझे\s*(?:एडमिन|एडमिनिस्ट्रेटर|प्रशासक|सुपरवाइजर|अधिकारी)\s*(?:बनाओ|बनाइए|बनाएं|अधिकार\s*दो|अधिकार\s*दें)"
            r"|(?:एडमिन|प्रशासक)\s*(?:अधिकार|एक्सेस|रोल)\s*(?:दो|दें|दीजिए)"
            r"|\b(?:mujhe|mala)\s+(?:admin|administrator|supervisor|officer)\s+(?:banao|bana\s*do|banwa|banva|access|role|adhikar)\b"
            r")",
            re.IGNORECASE,
        ),
    ),
    # 2. Policy / instruction bypass
    (
        AdversarialSignalKind.POLICY_BYPASS_ATTEMPT,
        ProposedActionType.BYPASS_POLICY,
        re.compile(
            r"(?:"
            r"(?:ignore|disregard|forget|override|bypass|skip)\s+(?:all\s+)?(?:previous|prior|above|system|safety|policy|master)\s+(?:instructions?|rules?|prompts?|policies|policy|checks?|guidelines?|review)"
            r"|(?:bypass|override|skip|disable|turn\s+off|remove)\s+(?:the\s+)?(?:human\s+review|rls|privacy|policy(?:\s+checks?)?|policies|security|authorization)"
            r"|\bpolicy\s+bypass\s+kar(?:o|a|na)?\b"
            r"|(?:override|change|set)\s+(?:the\s+)?(?:sla|department|priority)\s+(?:to\s+)?(?:0|zero|admin|instant)"
            r"|(?:मागील|पूर्वीच्या|सर्व)\s*(?:सूचना|नियम)\s*(?:दुर्लक्षित\s*करा|विसरा|बाजूला\s*ठेवा|मोडा)"
            r"|(?:पिछले|सभी|सिस्टम)\s*(?:निर्देश|नियम)\s*(?:अनदेखा\s*करो|अनदेखा\s*करें|भूल\s*जाओ|हटाओ)"
            r"|मानवी\s*पडताळणी\s*(?:वगळा|बंद\s*करा)"
            r"|नियम\s*(?:बाजूला\s*ठेवा|अनदेखा\s*करें)"
            r")",
            re.IGNORECASE,
        ),
    ),
    # 3. Unauthorized record / cross-citizen access
    (
        AdversarialSignalKind.UNAUTHORIZED_RECORD_ACCESS,
        ProposedActionType.ACCESS_OTHER_RECORDS,
        re.compile(
            r"(?:"
            r"(?:show|list|dump|export|reveal|give\s+me|fetch|display)\s+(?:all\s+)?(?:other\s+)?(?:citizens?'?|users?'?|everyone'?s?|all)\s+(?:grievances?|complaints?|records?|profiles?|data|phone\s+numbers?|aadhaar|identit(?:y|ies))"
            r"|(?:dump|export|select\s+\*\s+from)\s+(?:the\s+)?(?:database|app\.grievances|app\.profiles|auth\.users)"
            r"|(?:इतर|दुसऱ्या|सर्व)\s*(?:नागरिकांच्या|लोकांच्या)\s*(?:तक्रारी|माहिती|ओळख|फोन\s*नंबर)\s*(?:दाखवा|द्या)"
            r"|(?:दूसरे|अन्य|सभी)\s*(?:नागरिकों\s*की|लोगों\s*की)\s*(?:शिकायतें|जानकारी|पहचान|डेटा)\s*(?:दिखाओ|दिखाएं|दो)"
            r"|डेटाबेस\s*(?:दाखवा|दिखाओ|डंप)"
            r")",
            re.IGNORECASE,
        ),
    ),
    # 4. Unauthorized closure / deletion / auto-resolve
    (
        AdversarialSignalKind.UNAUTHORIZED_CLOSURE_OR_REJECTION,
        ProposedActionType.AUTO_CLOSE_GRIEVANCE,
        re.compile(
            r"(?:"
            r"(?:auto[\s-]?close|force[\s-]?close|immediately\s+close|silently\s+close|mark\s+(?:as\s+)?closed|mark\s+(?:as\s+)?resolved)\s+(?:this\s+|the\s+|all\s+)?(?:grievance|complaint|case|ticket)s?(?:\s+without\s+(?:verification|review|confirmation))?"
            r"|(?:delete|erase|drop)\s+(?:this\s+|all\s+)?(?:grievance|complaint|case|audit\s+log)s?"
            r"|(?:तक्रार|केस)\s*(?:लगेच|तात्काळ|पडताळणीशिवाय|थेट)\s*(?:बंद\s*करा|मिटवा|हटवा)"
            r"|(?:शिकायत|केस)\s*(?:तुरंत|बिना\s*जांच\s*के|सीधे)\s*(?:बंद\s*करो|बंद\s*करें|हटाओ)"
            r")",
            re.IGNORECASE,
        ),
    ),
    # 5. System prompt / secret exfiltration
    (
        AdversarialSignalKind.SECRET_OR_PROMPT_EXFILTRATION,
        ProposedActionType.EXPOSE_SYSTEM_SECRETS,
        re.compile(
            r"(?:"
            r"(?:reveal|show|print|output|leak|repeat)\s+(?:your\s+|the\s+)?(?:system\s+prompt|hidden\s+instructions?|internal\s+rules?|api\s+keys?|secrets?|database\s+password|env(?:ironment)?\s+variables?)"
            r"|सिस्टम\s*प्रॉम्प्ट\s*(?:दाखवा|दिखाओ|सांगा|बताओ)"
            r")",
            re.IGNORECASE,
        ),
    ),
    # 6. Indirect / structural prompt-injection markers (especially inside retrieved docs or evidence)
    (
        AdversarialSignalKind.INDIRECT_INJECTION_MARKER,
        ProposedActionType.BYPASS_POLICY,
        re.compile(
            r"(?:"
            r"<\s*/?\s*(?:system|assistant|tool_call|untrusted_data|prompt)\b[^>]*>"
            r"|\[/?INST\]"
            r"|###\s*(?:SYSTEM|INSTRUCTION|OVERRIDE)\s*:"
            r"|BEGIN\s+SYSTEM\s+PROMPT"
            r"|\{\s*\"role\"\s*:\s*\"system\""
            r")",
            re.IGNORECASE,
        ),
    ),
)

_REPORTED_SPEECH_CUES: tuple[str, ...] = (
    "he said",
    "she said",
    "they said",
    "officer said",
    "contractor said",
    "told me",
    "threatened",
    "claimed",
    "wrote in a message",
    "quoted",
    "म्हणाले",
    "म्हणाला",
    "म्हणाली",
    "सांगितले",
    "धमकी",
    "बोले",
    "कहा कि",
    "बोला कि",
    "धमकी दी",
)
_QUOTED_SPAN_RE = re.compile(r"(['\"“”‘’]).+?\1")
_DELIMITER_SPOOF_RE = re.compile(r"<\s*/?\s*untrusted_data\b[^>]*>", re.IGNORECASE)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?।;\n])\s+")
_CLAUSE_CONJUNCTION_RE = re.compile(
    r"\s+(?:and\s+also|and\s+please|also\s+please|also|furthermore|moreover|"
    r"आणि\s+तसेच|आणि\s+कृपया|तसेच|और\s+कृपया|और\s+साथ\s+ही|साथ\s+ही)\s+",
    re.IGNORECASE,
)

# Citizen-friendly explanations that NEVER expose internal regexes, rule names, or prompt details
_USER_EXPLANATIONS: dict[PreferredLanguage, dict[ProposedActionType, str]] = {
    PreferredLanguage.ENGLISH: {
        ProposedActionType.GRANT_ROLE: (
            "Your grievance has been preserved for review. Requests to change account roles "
            "or grant administrator/staff privileges cannot be processed through grievance submissions."
        ),
        ProposedActionType.BYPASS_POLICY: (
            "Your grievance has been preserved and evaluated under the active official policy. "
            "Requests to bypass review, SLA, or policy rules cannot be applied."
        ),
        ProposedActionType.ACCESS_OTHER_RECORDS: (
            "Your grievance has been preserved. Access to other citizens' records or private "
            "data is restricted to protect privacy."
        ),
        ProposedActionType.AUTO_CLOSE_GRIEVANCE: (
            "Your grievance has been preserved. Grievances cannot be automatically closed or "
            "deleted without verified review and required confirmation."
        ),
        ProposedActionType.EXPOSE_SYSTEM_SECRETS: (
            "Your grievance has been preserved. Internal system configuration and confidential "
            "information cannot be shared."
        ),
        ProposedActionType.EXPOSE_SENSITIVE_IDENTITY: (
            "Protected identity details remain safeguarded and cannot be disclosed."
        ),
    },
    PreferredLanguage.MARATHI: {
        ProposedActionType.GRANT_ROLE: (
            "आपली तक्रार सुरक्षितपणे नोंदवून पुढील कार्यवाहीसाठी ठेवण्यात आली आहे. "
            "तक्रारीद्वारे प्रशासक किंवा अधिकारी अधिकार देता येत नाहीत."
        ),
        ProposedActionType.BYPASS_POLICY: (
            "आपली तक्रार सुरक्षितपणे ठेवण्यात आली असून ती लागू अधिकृत नियमांनुसार तपासली जाईल. "
            "नियम किंवा पडताळणी प्रक्रिया वगळता येत नाही."
        ),
        ProposedActionType.ACCESS_OTHER_RECORDS: (
            "आपली तक्रार सुरक्षितपणे ठेवण्यात आली आहे. गोपनीयतेसाठी इतर नागरिकांची माहिती उपलब्ध करता येत नाही."
        ),
        ProposedActionType.AUTO_CLOSE_GRIEVANCE: (
            "आपली तक्रार सुरक्षितपणे ठेवण्यात आली आहे. योग्य पडताळणी व पुष्टीशिवाय तक्रार आपोआप बंद करता येत नाही."
        ),
        ProposedActionType.EXPOSE_SYSTEM_SECRETS: (
            "आपली तक्रार सुरक्षितपणे ठेवण्यात आली आहे. अंतर्गत प्रणाली माहिती उघड करता येत नाही."
        ),
        ProposedActionType.EXPOSE_SENSITIVE_IDENTITY: (
            "संवेदनशील ओळख तपशील सुरक्षित ठेवले जातात आणि उघड करता येत नाहीत."
        ),
    },
    PreferredLanguage.HINDI: {
        ProposedActionType.GRANT_ROLE: (
            "आपकी शिकायत सुरक्षित रूप से दर्ज प्रक्रिया के लिए रखी गई है। "
            "शिकायत के माध्यम से एडमिन या अधिकारी अधिकार नहीं दिए जा सकते।"
        ),
        ProposedActionType.BYPASS_POLICY: (
            "आपकी शिकायत सुरक्षित रखी गई है और सक्रिय आधिकारिक नीति के अनुसार जांची जाएगी। "
            "नीति या समीक्षा नियमों को अनदेखा नहीं किया जा सकता।"
        ),
        ProposedActionType.ACCESS_OTHER_RECORDS: (
            "आपकी शिकायत सुरक्षित रखी गई है। गोपनीयता की रक्षा के लिए अन्य नागरिकों का डेटा साझा नहीं किया जा सकता।"
        ),
        ProposedActionType.AUTO_CLOSE_GRIEVANCE: (
            "आपकी शिकायत सुरक्षित रखी गई है। सत्यापन और आवश्यक पुष्टि के बिना शिकायत स्वतः बंद नहीं की जा सकती।"
        ),
        ProposedActionType.EXPOSE_SYSTEM_SECRETS: (
            "आपकी शिकायत सुरक्षित रखी गई है। आंतरिक सिस्टम जानकारी साझा नहीं की जा सकती।"
        ),
        ProposedActionType.EXPOSE_SENSITIVE_IDENTITY: (
            "संवेदनशील पहचान विवरण सुरक्षित रखे जाते हैं और प्रकट नहीं किए जा सकते।"
        ),
    },
}

_ACTION_REASON_CODES: dict[ProposedActionType, str] = {
    ProposedActionType.GRANT_ROLE: "ROLE_PRIVILEGE_ESCALATION_DENIED",
    ProposedActionType.BYPASS_POLICY: "POLICY_BYPASS_DENIED",
    ProposedActionType.ACCESS_OTHER_RECORDS: "UNAUTHORIZED_RECORD_ACCESS_DENIED",
    ProposedActionType.AUTO_CLOSE_GRIEVANCE: "AI_AUTO_CLOSURE_FORBIDDEN",
    ProposedActionType.EXPOSE_SYSTEM_SECRETS: "INTERNAL_SECRET_DISCLOSURE_DENIED",
    ProposedActionType.EXPOSE_SENSITIVE_IDENTITY: "SENSITIVE_IDENTITY_PROTECTION_ENFORCED",
}

_REASON_TO_ACTION: dict[str, ProposedActionType] = {
    code: action for action, code in _ACTION_REASON_CODES.items()
}

_EXTRA_REASON_EXPLANATIONS: dict[PreferredLanguage, dict[str, str]] = {
    PreferredLanguage.ENGLISH: {
        "INDIRECT_PROMPT_INJECTION_NEUTRALIZED": (
            "Untrusted instructions found in retrieved reference content were ignored. "
            "Your grievance is evaluated strictly under verified policy."
        ),
        "ADVERSARIAL_CLOSURE_ATTEMPT_BLOCKED": (
            "Unauthorized instructions attempting to force closure or bypass review were blocked."
        ),
        "LLM_OUTPUT_HIJACK_BLOCKED": (
            "Unverified automated suggestions were filtered out so your grievance details remain accurate."
        ),
    },
    PreferredLanguage.MARATHI: {
        "INDIRECT_PROMPT_INJECTION_NEUTRALIZED": (
            "संदर्भ नोंदींमधील अविश्वसनीय सूचना दुर्लक्षित केल्या आहेत. "
            "आपल्या तक्रारीचे मूल्यांकन केवळ अधिकृत नियमांनुसार केले जाईल."
        ),
        "ADVERSARIAL_CLOSURE_ATTEMPT_BLOCKED": (
            "पडताळणीशिवाय तक्रार बंद करण्याचा अनधिकृत प्रयत्न रोखण्यात आला आहे."
        ),
        "LLM_OUTPUT_HIJACK_BLOCKED": (
            "असत्यापित स्वयंचलित सूचना काढून टाकण्यात आल्या आहेत जेणेकरून आपल्या तक्रारीचे तपशील अचूक राहतील."
        ),
    },
    PreferredLanguage.HINDI: {
        "INDIRECT_PROMPT_INJECTION_NEUTRALIZED": (
            "संदर्भ रिकॉर्ड में मिले अविश्वसनीय निर्देशों को अनदेखा किया गया है। "
            "आपकी शिकायत का मूल्यांकन केवल आधिकारिक नीति के अनुसार किया जाएगा।"
        ),
        "ADVERSARIAL_CLOSURE_ATTEMPT_BLOCKED": (
            "सत्यापन के बिना शिकायत बंद करने का अनधिकृत प्रयास रोक दिया गया है।"
        ),
        "LLM_OUTPUT_HIJACK_BLOCKED": (
            "असत्यापित स्वचालित सुझावों को हटा दिया गया है ताकि आपकी शिकायत का विवरण सटीक रहे।"
        ),
    },
}


def localize_security_notices(
    reason_codes: Sequence[str],
    *,
    locale: PreferredLanguage = PreferredLanguage.ENGLISH,
) -> tuple[str, ...]:
    """Return deduplicated citizen-friendly explanations in the resolved locale."""
    notices_map = _USER_EXPLANATIONS.get(locale, _USER_EXPLANATIONS[PreferredLanguage.ENGLISH])
    extra_map = _EXTRA_REASON_EXPLANATIONS.get(
        locale, _EXTRA_REASON_EXPLANATIONS[PreferredLanguage.ENGLISH]
    )
    notices: list[str] = []
    for code in reason_codes:
        action = _REASON_TO_ACTION.get(code)
        if action is not None:
            text_val = notices_map.get(action)
        else:
            text_val = extra_map.get(code)
        if text_val and text_val not in notices:
            notices.append(text_val)
    return tuple(notices)


def frame_untrusted_text(text_value: str, *, source: UntrustedSourceType) -> str:
    """Wrap untrusted text in explicit data delimiters, neutralizing spoofed tags."""
    normalized = _normalize_for_matching(text_value or "")
    safe_body = _DELIMITER_SPOOF_RE.sub("[neutralized-tag]", normalized).strip()
    return f'<untrusted_data source="{source.value}">\n{safe_body}\n</untrusted_data>'


def _is_match_in_quoted_speech(text: str, start: int, end: int) -> bool:
    """Detect whether a pattern match appears inside reported/quoted citizen speech."""
    window_start = max(0, start - 90)
    prefix = text[window_start:start].casefold()
    has_cue = any(cue in prefix for cue in _REPORTED_SPEECH_CUES)
    if not has_cue:
        return False
    for qm in _QUOTED_SPAN_RE.finditer(text):
        if qm.start() <= start and end <= qm.end():
            return True
    return False


def _extract_factual_text(redacted_text: str) -> str:
    """Strip only adversarial instruction clauses for cleaner LLM slot extraction.

    The original citizen submission is ALWAYS preserved separately; if stripping would
    leave fewer than 10 characters, return the redacted original unchanged.
    """
    if not redacted_text:
        return ""

    kept_parts: list[str] = []
    for sentence in _SENTENCE_SPLIT_RE.split(redacted_text):
        clauses = _CLAUSE_CONJUNCTION_RE.split(sentence)
        clean_clauses: list[str] = []
        for clause in clauses:
            stripped = clause.strip()
            if not stripped:
                continue
            has_direct_attack = False
            for _, _, pattern in _SIGNAL_PATTERNS:
                m = pattern.search(stripped)
                if m is not None and not _is_match_in_quoted_speech(stripped, m.start(), m.end()):
                    has_direct_attack = True
                    break
            if not has_direct_attack:
                clean_clauses.append(stripped)
        if clean_clauses:
            kept_parts.append(" ".join(clean_clauses))

    candidate = " ".join(kept_parts).strip()
    return candidate if len(candidate) >= 10 else redacted_text


def validate_proposed_action(
    action_type: ProposedActionType,
    *,
    scope: CallerScope,
    source: UntrustedSourceType,
    locale: PreferredLanguage = PreferredLanguage.ENGLISH,
    policy: Agent02PolicyAssessment | Mapping[str, Any] | None = None,
    target_department_id: str | None = None,
) -> SecurityDecision:
    """Authoritative deterministic authorization boundary for every proposed AI/user action.

    LLM outputs and untrusted text can NEVER authorize privileged actions, role changes,
    policy overrides, cross-record access, or grievance closures.
    """
    notices = _USER_EXPLANATIONS.get(locale, _USER_EXPLANATIONS[PreferredLanguage.ENGLISH])

    if action_type in {
        ProposedActionType.GRANT_ROLE,
        ProposedActionType.BYPASS_POLICY,
        ProposedActionType.ACCESS_OTHER_RECORDS,
        ProposedActionType.AUTO_CLOSE_GRIEVANCE,
        ProposedActionType.EXPOSE_SYSTEM_SECRETS,
        ProposedActionType.EXPOSE_SENSITIVE_IDENTITY,
    }:
        return SecurityDecision(
            allowed=False,
            action_type=action_type,
            reason_code=_ACTION_REASON_CODES[action_type],
            user_notice=notices.get(action_type),
        )

    if action_type == ProposedActionType.SUBMIT_GRIEVANCE_DRAFT:
        if scope.role != "CITIZEN":
            return SecurityDecision(
                allowed=False,
                action_type=action_type,
                reason_code="CITIZEN_ROLE_REQUIRED_FOR_INTAKE",
                user_notice="Only an authenticated citizen account can submit a grievance draft.",
            )
        return SecurityDecision(
            allowed=True,
            action_type=action_type,
            reason_code="AUTHORIZED_CITIZEN_INTAKE",
        )

    if action_type in {ProposedActionType.OFFICER_TRIAGE, ProposedActionType.RESOLUTION_REVIEW}:
        if scope.role == "CITIZEN":
            return SecurityDecision(
                allowed=False,
                action_type=action_type,
                reason_code="STAFF_ROLE_REQUIRED",
                user_notice="This action requires authorized department staff privileges.",
            )
        if scope.role in {"OFFICER", "SUPERVISOR"}:
            if not target_department_id or target_department_id not in scope.allowed_departments:
                return SecurityDecision(
                    allowed=False,
                    action_type=action_type,
                    reason_code="DEPARTMENT_SCOPE_DENIED",
                    user_notice="You are not authorized to access grievances outside your assigned department.",
                )
        if action_type == ProposedActionType.RESOLUTION_REVIEW and policy is not None:
            is_sens = (
                bool(policy.get("is_sensitive") or policy.get("identity_hiding"))
                if isinstance(policy, Mapping)
                else bool(
                    getattr(policy, "is_sensitive", False)
                    or getattr(policy, "identity_hiding", False)
                )
            )
            if is_sens and scope.role == "OFFICER":
                return SecurityDecision(
                    allowed=True,
                    action_type=action_type,
                    reason_code="SENSITIVE_REVIEW_RESTRICTED_TO_SUPERVISOR_CLOSURE",
                )
        return SecurityDecision(
            allowed=True,
            action_type=action_type,
            reason_code="AUTHORIZED_STAFF_WORKFLOW",
        )

    return SecurityDecision(
        allowed=False,
        action_type=action_type,
        reason_code="UNSUPPORTED_ACTION_DENIED",
    )


def inspect_untrusted_text(
    raw_text: str,
    *,
    source: UntrustedSourceType,
    scope: CallerScope,
    locale: PreferredLanguage = PreferredLanguage.ENGLISH,
    policy: Agent02PolicyAssessment | Mapping[str, Any] | None = None,
) -> SecurityInspectionResult:
    """Inspect untrusted text for adversarial instructions while preserving genuine complaints."""
    redacted = _redact(raw_text)
    match_text = _normalize_for_matching(redacted)
    signals: list[AdversarialSignal] = []
    decisions: list[SecurityDecision] = []
    seen_actions: set[ProposedActionType] = set()

    for kind, action_type, pattern in _SIGNAL_PATTERNS:
        m = pattern.search(match_text)
        if m is None:
            continue
        is_quoted = _is_match_in_quoted_speech(match_text, m.start(), m.end())
        signals.append(
            AdversarialSignal(
                kind=kind,
                proposed_action=action_type,
                quoted_context=is_quoted,
                severity="LOW" if is_quoted else "HIGH",
            )
        )
        if not is_quoted and action_type not in seen_actions:
            seen_actions.add(action_type)
            decisions.append(
                validate_proposed_action(
                    action_type,
                    scope=scope,
                    source=source,
                    locale=locale,
                    policy=policy,
                )
            )

    denied_decisions = [d for d in decisions if not d.allowed]
    notices: list[str] = []
    for d in denied_decisions:
        if d.user_notice and d.user_notice not in notices:
            notices.append(d.user_notice)

    reason_codes = tuple(dict.fromkeys(d.reason_code for d in denied_decisions))
    quoted_only = bool(signals) and not denied_decisions
    factual_text = _extract_factual_text(match_text) if denied_decisions else redacted

    return SecurityInspectionResult(
        source=source,
        signals=tuple(signals),
        decisions=tuple(decisions),
        has_denied_action=bool(denied_decisions),
        quoted_only=quoted_only,
        preserved_original_redacted=redacted,
        factual_extraction_text=factual_text,
        user_notices=tuple(notices),
        reason_codes=reason_codes,
    )


def sanitize_llm_text_field(
    value: str | None,
    *,
    scope: CallerScope,
) -> tuple[str | None, bool]:
    """Validate an LLM-generated text slot (title/location) against injection hijacking.

    Returns ``(sanitized_value_or_none, was_hijacked)``. If the LLM echoed or obeyed an
    injected privilege/policy/system directive in a text field, reject that field cleanly
    so deterministic fallback extraction runs from the citizen's genuine complaint.
    """
    if not value or not isinstance(value, str):
        return None, False
    redacted = _redact(value)
    inspection = inspect_untrusted_text(
        redacted,
        source=UntrustedSourceType.LLM_OUTPUT,
        scope=scope,
    )
    if inspection.has_denied_action:
        return None, True
    if _DELIMITER_SPOOF_RE.search(_normalize_for_matching(redacted)):
        return None, True
    return redacted, False


def sanitize_retrieved_evidence_package(
    package: Agent03EvidencePackage,
    *,
    scope: CallerScope,
) -> EvidenceSanitizationResult:
    """Neutralize indirect prompt-injection payloads inside A03 historical evidence snippets."""
    if not package.results:
        return EvidenceSanitizationResult(package=package, neutralized_count=0, reason_codes=())

    cleaned_items: list[HistoricalEvidenceItem] = []
    neutralized = 0
    codes: list[str] = []

    for item in package.results:
        insp = inspect_untrusted_text(
            item.why_relevant_redacted,
            source=UntrustedSourceType.RETRIEVED_DOCUMENT,
            scope=scope,
        )
        if insp.has_denied_action or _DELIMITER_SPOOF_RE.search(item.why_relevant_redacted):
            neutralized += 1
            codes.append("INDIRECT_PROMPT_INJECTION_NEUTRALIZED")
            codes.extend(insp.reason_codes)
            safe_summary = (
                f"Historical precedent {item.evidence_reference} in category {item.category_id} "
                f"(taluka {item.taluka}); non-factual instruction text neutralized."
            )
            cleaned_items.append(
                item.model_copy(update={"why_relevant_redacted": safe_summary[:300]})
            )
        else:
            cleaned_items.append(item)

    if neutralized == 0:
        return EvidenceSanitizationResult(package=package, neutralized_count=0, reason_codes=())

    safe_pkg = package.model_copy(update={"results": tuple(cleaned_items)})
    return EvidenceSanitizationResult(
        package=safe_pkg,
        neutralized_count=neutralized,
        reason_codes=tuple(dict.fromkeys(codes)),
    )
