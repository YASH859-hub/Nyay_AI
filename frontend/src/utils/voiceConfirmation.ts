import { getLocalizedCategoryLabel } from "../i18n/masterLabels";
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

const SENSITIVE_CATEGORY_IDS = new Set(["C017", "C018", "C026", "C030"]);

export function isSensitiveDraftCategory(categoryId?: string | null): boolean {
  if (!categoryId) return false;
  return SENSITIVE_CATEGORY_IDS.has(categoryId.trim().toUpperCase());
}

/**
 * Format taluka + district cleanly in the requested language without repeating
 * "Nanded, Nanded" when the taluka itself is Nanded.
 */
export function buildDraftSummaryLocationLabel(
  talukaName: string,
  language: Language,
  locationDescription?: string | null,
): string {
  const cleanTaluka = talukaName.trim();
  const district = translations[language].districtLabel;
  const base =
    cleanTaluka.toLowerCase() === "nanded"
      ? district
      : `${cleanTaluka}, ${district}`;
  const cleanDesc = locationDescription?.trim();
  return cleanDesc ? `${base} — ${cleanDesc}` : base;
}

/**
 * Build citizen-visible draft summary text with localized category labels and
 * accurate proper nouns (department name, taluka), avoiding "Nanded, Nanded".
 */
export function buildDraftSummaryDisplayText(params: {
  language: Language;
  title?: string | null;
  categoryId?: string | null;
  categoryName?: string | null;
  subcategory?: string | null;
  departmentName?: string | null;
  talukaName?: string | null;
  locationDescription?: string | null;
  clarificationQuestion?: string | null;
}): string {
  const copy = translations[params.language];
  const lines: string[] = [];

  if (params.title?.trim()) {
    lines.push(`${copy.submitTitleLabel}: ${params.title.trim()}`);
  }
  if (params.categoryName?.trim() || params.categoryId?.trim()) {
    const locCat = params.categoryId
      ? getLocalizedCategoryLabel(
          params.categoryId,
          params.categoryName || params.categoryId,
          params.subcategory || "",
          params.language,
        )
      : { category: params.categoryName || "", subcategory: params.subcategory || "" };
    const catText = locCat.subcategory
      ? `${locCat.category} — ${locCat.subcategory}`
      : locCat.category;
    const deptSuffix = params.departmentName?.trim()
      ? ` (${params.departmentName.trim()})`
      : "";
    lines.push(`${copy.category}: ${catText}${deptSuffix}`);
  }
  if (params.talukaName?.trim()) {
    const locText = buildDraftSummaryLocationLabel(
      params.talukaName,
      params.language,
      params.locationDescription,
    );
    lines.push(`${copy.location}: ${locText}`);
  }

  const extraHint = params.clarificationQuestion?.trim()
    ? ` ${params.clarificationQuestion.trim()}`
    : ` ${copy.chatPreparedReviewHint}`;

  return `${copy.chatPreparedPrefix}\n${lines.join(" • ")}.${extraHint}`;
}
