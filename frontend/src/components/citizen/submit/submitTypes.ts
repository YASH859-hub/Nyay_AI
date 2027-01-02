import type { Language } from "../../../i18n/translations";

export const TITLE_MIN_LENGTH = 5;
export const TITLE_MAX_LENGTH = 150;
export const DESCRIPTION_MIN_LENGTH = 20;
export const DESCRIPTION_MAX_LENGTH = 4000;

export const ACCEPTED_IMAGE_TYPES = [
  "image/jpeg",
  "image/png",
  "image/webp",
] as const;

export const MAX_EVIDENCE_FILE_BYTES = 5 * 1024 * 1024; // 5 MiB
export const MAX_EVIDENCE_FILES = 3;
export const MAX_VOICE_SECONDS = 30;
export const MAX_VOICE_BYTES = 2 * 1024 * 1024; // 2 MiB

export type SubmitStep = "form" | "review" | "receipt";

export type SelectedEvidenceItem = {
  id: string;
  file: File;
  previewUrl: string;
  name: string;
  sizeBytes: number;
  mimeType: string;
};

export type AiClassificationDraft = {
  threadId?: string;
  suggestedTitle?: string;
  categoryId: string;
  category: string;
  subcategory: string;
  departmentId: string;
  departmentName: string;
  slaDays?: number;
  clarificationHint?: string;
};

export type SubmittedReceipt = {
  grievanceId: string;
  trackingNumber: string;
  status: string;
  departmentName?: string;
  originalLanguage?: Language;
  isSensitive?: boolean;
  slaDays?: number;
  slaDueAt?: string;
  uploadedEvidenceCount: number;
  failedEvidenceCount: number;
};

export type LocationStatus =
  | "idle"
  | "locating"
  | "resolved"
  | "permission_denied"
  | "unavailable"
  | "manual";

export type ResolvedLocationState = {
  status: LocationStatus;
  district: string;
  talukaName: string;
  locality: string;
  locationDescription: string;
  confirmed: boolean;
  isPreviewOnly: boolean;
  message?: string;
};

export type SubmitValidationErrors = {
  title?: string;
  description?: string;
  category?: string;
  location?: string;
  confirmation?: string;
};

export type SubmitFormState = {
  title: string;
  description: string;
  language: Language;
  aiDraft: AiClassificationDraft | null;
  evidence: SelectedEvidenceItem[];
  location: ResolvedLocationState;
  confirmed: boolean;
  idempotencyKey: string;
  receipt: SubmittedReceipt | null;
};

export function formatFileSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}
