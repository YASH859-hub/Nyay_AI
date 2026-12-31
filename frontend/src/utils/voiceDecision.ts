export type ResolutionActionMode =
  | "CONFIRM_RESOLUTION"
  | "DISPUTE_RESOLUTION"
  | "REOPEN_CLOSED_GRIEVANCE";

export const MIN_DISPUTE_REASON_LENGTH = 10;
export const MAX_DISPUTE_REASON_LENGTH = 2000;

export function appendSpokenReason(
  existing: string,
  spoken: string,
  maxLength = MAX_DISPUTE_REASON_LENGTH,
): string {
  const cleanExisting = existing.trim();
  const cleanSpoken = spoken.replace(/\s+/g, " ").trim();
  if (!cleanSpoken) return cleanExisting.slice(0, maxLength);
  const combined = cleanExisting ? `${cleanExisting} ${cleanSpoken}` : cleanSpoken;
  return combined.slice(0, maxLength);
}

export function isReasonLongEnough(
  reason: string,
  minLength = MIN_DISPUTE_REASON_LENGTH,
): boolean {
  return reason.trim().length >= minLength;
}

export type VoiceDecisionResult = {
  decision: ResolutionActionMode | "UNCLEAR";
  confidence: "matched" | "ambiguous";
  reasonText: string;
};

const NEGATIVE_REOPEN_TERMS = [
  "reopen",
  "re-open",
  "open again",
  "पुन्हा उघडा",
  "पुन्हा उघड",
  "परत उघडा",
  "फिर से खोलें",
  "फिर से खोलो",
  "दोबारा खोलें",
  "दोबारा खोलो",
];

const DISPUTE_TERMS = [
  "not resolved",
  "unresolved",
  "not fixed",
  "still broken",
  "still leaking",
  "dispute",
  "reject",
  "do not accept",
  "don't accept",
  "disagree",
  "not satisfied",
  "problem remains",
  "सुटली नाही",
  "सुटलेले नाही",
  "नाही सुटली",
  "अमान्य",
  "अस्वीकार",
  "स्वीकार नाही",
  "तक्रार अजून",
  "बंद करू नका",
  "समाधान नाही",
  "नहीं सुलझी",
  "सुलझी नहीं",
  "ठीक नहीं",
  "असहमति",
  "असहमत",
  "अस्वीकार",
  "विवाद",
  "स्वीकार नहीं",
  "बंद मत करो",
  "बंद न करें",
  "समस्या अभी भी",
];

const ACCEPT_TERMS = [
  "i accept",
  "accept resolution",
  "accept",
  "confirm resolution",
  "confirm",
  "agree",
  "satisfied",
  "problem solved",
  "issue resolved",
  "close complaint",
  "close grievance",
  "resolved",
  "मान्य",
  "स्वीकार आहे",
  "मी स्वीकार",
  "समाधान बरोबर",
  "तक्रार बंद करा",
  "समस्या सुटली",
  "समाधानी",
  "हो बरोबर",
  "सहमति",
  "सहमत",
  "स्वीकार है",
  "मैं स्वीकार",
  "समाधान सही",
  "शिकायत बंद करें",
  "समस्या हल",
  "संतुष्ट",
  "ठीक है बंद",
];

function hasAny(lower: string, terms: readonly string[]): boolean {
  return terms.some((term) => lower.includes(term));
}

/**
 * Deterministically classify a citizen's spoken response for resolution review.
 * Never auto-submits: callers MUST show the parsed choice and require explicit
 * citizen confirmation before calling any mutating backend API.
 */
export function parseVoiceResolutionDecision(
  transcript: string,
  availableActions: readonly ResolutionActionMode[],
): VoiceDecisionResult {
  const cleaned = transcript.replace(/\s+/g, " ").trim();
  if (!cleaned) {
    return { decision: "UNCLEAR", confidence: "ambiguous", reasonText: "" };
  }

  const lower = cleaned.toLowerCase();
  const wantsReopen = hasAny(lower, NEGATIVE_REOPEN_TERMS);
  const wantsDispute = hasAny(lower, DISPUTE_TERMS);
  // Strip negated phrases before checking positive accept cues so "not resolved" never matches "resolved".
  const sanitizedForAccept = DISPUTE_TERMS.reduce(
    (acc, phrase) => acc.split(phrase).join(" "),
    lower,
  );
  const wantsAccept = hasAny(sanitizedForAccept, ACCEPT_TERMS);

  if (wantsReopen && availableActions.includes("REOPEN_CLOSED_GRIEVANCE")) {
    if (wantsAccept) {
      return { decision: "UNCLEAR", confidence: "ambiguous", reasonText: cleaned };
    }
    return {
      decision: "REOPEN_CLOSED_GRIEVANCE",
      confidence: "matched",
      reasonText: cleaned,
    };
  }

  if (wantsDispute && wantsAccept) {
    return { decision: "UNCLEAR", confidence: "ambiguous", reasonText: cleaned };
  }

  if (wantsDispute) {
    if (availableActions.includes("DISPUTE_RESOLUTION")) {
      return {
        decision: "DISPUTE_RESOLUTION",
        confidence: "matched",
        reasonText: cleaned,
      };
    }
    if (availableActions.includes("REOPEN_CLOSED_GRIEVANCE")) {
      return {
        decision: "REOPEN_CLOSED_GRIEVANCE",
        confidence: "matched",
        reasonText: cleaned,
      };
    }
    return { decision: "UNCLEAR", confidence: "ambiguous", reasonText: cleaned };
  }

  if (wantsAccept && availableActions.includes("CONFIRM_RESOLUTION")) {
    return {
      decision: "CONFIRM_RESOLUTION",
      confidence: "matched",
      reasonText: cleaned,
    };
  }

  return { decision: "UNCLEAR", confidence: "ambiguous", reasonText: cleaned };
}
