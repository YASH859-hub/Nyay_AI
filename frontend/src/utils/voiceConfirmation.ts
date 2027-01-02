import { translations, type Language } from "../i18n/translations";

export type VoiceCapturedMessageKey = "voice_captured" | "voice_captured_segment";

export type VoiceCapturedConfirmation = {
  text: string;
  language: Language;
  messageKey: VoiceCapturedMessageKey;
};

export function normalizeDetectedVoiceLanguage(rawLanguage?: string | null): Language | undefined {
  const normalized = rawLanguage?.trim().replace(/_/g, "-").toLowerCase();
  if (!normalized) return undefined;
  if (normalized === "mr" || normalized.startsWith("mr-")) return "mr";
  if (normalized === "hi" || normalized.startsWith("hi-")) return "hi";
  if (normalized === "en" || normalized.startsWith("en-")) return "en";
  return undefined;
}

/**
 * Build the localized "Voice captured..." assistant confirmation in the detected
 * language (hi, mr, or en) when supported, otherwise in the citizen's preferred
 * language. Guarantees the returned `language` metadata always matches the actual
 * language of `text` so SpeakButton never mislabels English as Hindi/Marathi.
 */
export function buildVoiceCapturedConfirmation(params: {
  detectedLanguage?: string | null;
  languageProbability?: number | null;
  languageFallbackUsed?: boolean;
  preferredLanguage: Language;
  stopReason?: "manual" | "silence" | "max_duration" | "no_speech";
}): VoiceCapturedConfirmation {
  const detectedLangCode = normalizeDetectedVoiceLanguage(params.detectedLanguage);
  const confirmationLanguage: Language = detectedLangCode ?? params.preferredLanguage;
  const copy = translations[confirmationLanguage];
  const safeLangLabel = params.detectedLanguage?.trim() || "";

  let langNote = "";
  if (safeLangLabel) {
    if (
      typeof params.languageProbability === "number" &&
      Number.isFinite(params.languageProbability)
    ) {
      const pct = Math.round(params.languageProbability * 100);
      langNote = ` ${copy.voiceCapturedDetectedWithProb
        .replace("{language}", safeLangLabel)
        .replace("{percent}", String(pct))}`;
    } else {
      langNote = ` ${copy.voiceCapturedDetected.replace("{language}", safeLangLabel)}`;
    }
  } else if (params.languageFallbackUsed) {
    langNote = ` ${copy.voiceCapturedFallback}`;
  }

  const isSegment = params.stopReason === "max_duration";
  const suffix = isSegment
    ? ` ${copy.voiceCapturedSegmentSuffix}`
    : ` ${copy.voiceCapturedReviewSuffix}`;

  return {
    text: `${copy.voiceCapturedBase}${langNote}${suffix}`,
    language: confirmationLanguage,
    messageKey: isSegment ? "voice_captured_segment" : "voice_captured",
  };
}

export function localizeStatusLabel(status: string, language: Language): string {
  const copy = translations[language];
  const normalized = status.trim().toUpperCase();
  switch (normalized) {
    case "SUBMITTED":
      return copy.statusSubmitted;
    case "ASSIGNED":
      return copy.statusAssigned;
    case "IN_PROGRESS":
      return copy.statusInProgress;
    case "REOPENED":
      return copy.statusReopened;
    case "RESOLVED":
      return copy.statusResolved;
    case "CLOSED":
      return copy.statusClosed;
    default:
      return status.replaceAll("_", " ");
  }
}

/**
 * Build faithful post-submit spoken confirmation text from actual backend receipt
 * fields only. Never invents status, department, deadline, or resolution outcomes.
 */
export function buildSubmissionConfirmationText(params: {
  language: Language;
  trackingNumber: string;
  status: string;
  departmentName?: string | null;
  slaDays?: number | null;
}): { text: string; language: Language } {
  const lang = params.language;
  const copy = translations[lang];
  const localizedStatus = localizeStatusLabel(params.status, lang);
  const parts = [
    copy.submissionConfirmedBase
      .replace("{tracking}", params.trackingNumber.trim())
      .replace("{status}", localizedStatus),
  ];

  const cleanDept = params.departmentName?.trim();
  if (cleanDept) {
    parts.push(copy.submissionDeptClause.replace("{department}", cleanDept));
  }

  if (typeof params.slaDays === "number" && Number.isFinite(params.slaDays) && params.slaDays > 0) {
    parts.push(copy.submissionSlaClause.replace("{days}", String(params.slaDays)));
  }

  return { text: parts.join(" "), language: lang };
}
