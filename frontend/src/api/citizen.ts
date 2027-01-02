import { api } from "./client";

export type Language = "en" | "hi" | "mr";

export type CitizenProfile = {
  user_id: string;
  display_name?: string | null;
  preferred_language: Language;
  taluka_name?: string | null;
  profile_complete: boolean;
  missing_fields?: ("display_name" | "preferred_language" | "taluka_name")[];
};

export type CategorySummary = {
  category_id: string;
  category: string;
  subcategory: string;
};

export type CategoryDetail = CategorySummary & {
  responsible_department_id: string;
  responsible_department: string;
  sla_days: number;
};

export type TalukaSummary = {
  name: string;
};

export type PaginatedResponse<T> = {
  items: T[];
  page: number;
  page_size: number;
  total_items: number;
  total_pages: number;
  has_next: boolean;
  has_previous: boolean;
};

export type GrievanceStatus =
  | "SUBMITTED"
  | "ASSIGNED"
  | "IN_PROGRESS"
  | "RESOLVED"
  | "CLOSED"
  | "REOPENED";

export type CitizenGrievanceSummary = {
  grievance_id: string;
  tracking_number: string;
  title: string;
  category_id: string;
  category: string;
  subcategory: string;
  department_id: string;
  department_name: string;
  taluka_name: string;
  original_language: Language;
  status: GrievanceStatus;
  priority: "LOW" | "MEDIUM" | "HIGH" | "CRITICAL";
  submitted_at: string;
  sla_days: number;
  sla_due_at: string;
  is_overdue: boolean;
  remaining_seconds: number;
  is_sensitive: boolean;
  identity_hiding: boolean;
};

export type CitizenGrievanceDetail = CitizenGrievanceSummary & {
  description: string;
  location_description?: string | null;
  auto_resolution_allowed: boolean;
  submission_channel: "WEB";
  updated_at: string;
  version: number;
  resolution?: {
    resolution_id: string;
    resolution_cycle: number;
    public_resolution_summary: string;
    resolved_at: string;
    resolved_within_sla: boolean;
  } | null;
  available_actions: (
    | "CONFIRM_RESOLUTION"
    | "DISPUTE_RESOLUTION"
    | "REOPEN_CLOSED_GRIEVANCE"
  )[];
  latest_resolution_cycle?: number | null;
  reopening_count: number;
  has_pending_resolution_review: boolean;
  latest_feedback_decision?: "CONFIRM" | "DISPUTE" | null;
};

export type CitizenTimelineEvent = {
  event_id: string;
  grievance_id: string;
  event_sequence: number;
  event_type:
    | "SUBMITTED"
    | "ROUTED"
    | "ASSIGNED"
    | "IN_PROGRESS"
    | "RESOLVED"
    | "CLOSED"
    | "REOPENED";
  previous_status?: GrievanceStatus | null;
  new_status: GrievanceStatus;
  actor_type: "CITIZEN" | "STAFF" | "ADMIN" | "SYSTEM";
  occurred_at: string;
  metadata: Record<string, string | number | boolean>;
};

export type LocationResolveResponse = {
  resolution_status:
    | "MATCHED"
    | "PARTIAL"
    | "AMBIGUOUS"
    | "OUTSIDE_SERVICE_AREA"
    | "LOW_ACCURACY"
    | "UNRESOLVED";
  location: {
    country_code?: string | null;
    state?: string | null;
    district?: string | null;
    taluka_name?: string | null;
    locality?: string | null;
    postal_code?: string | null;
  };
  supported_district?: boolean | null;
  taluka_valid: boolean;
  requires_confirmation: boolean;
  manual_entry_allowed: boolean;
  reason_code?: string | null;
};

export type AttachmentItem = {
  attachment_id: string;
  grievance_id: string;
  evidence_type: string;
  upload_status: string;
  mime_type: string;
  file_size_bytes: number;
  width: number;
  height: number;
  thumbnail_available: boolean;
  caption?: string | null;
  created_at: string;
  restricted_by_privacy: boolean;
  access_allowed: boolean;
};

export type AttachmentListResponse = {
  items: AttachmentItem[];
  page: number;
  page_size: number;
  total: number;
  has_more: boolean;
};

export type EvidenceAccessResponse = {
  attachment_id: string;
  variant: "thumbnail" | "full";
  access_url: string;
  expires_in_seconds: number;
};

export type ResolutionStepItem = {
  step_number: number;
  title: string;
  detail: string;
  responsible_party: string;
};

export type CitizenAgentStepSummary = {
  agent_id: "A01" | "A02" | "A03" | "A04" | "A05" | "A06";
  label: string;
  status: string;
  summary: string;
};

export type CitizenAIPredictionSummary = {
  official_sla_days: number;
  predicted_resolution_days: number | null;
  deadline_risk: "none" | "warning" | "overdue" | null;
  risk_level: "LOW" | "MEDIUM" | "HIGH" | "CRITICAL" | null;
  on_time_probability_pct: number | null;
  historical_sample_size: number;
  recommended_queue_lane: string;
  escalation_recommended: boolean;
  prediction_available: boolean;
  prediction_reason: string | null;
};

export type CitizenAIResolutionGuidance = {
  grievance_id: string;
  tracking_number: string;
  status: string;
  guidance_available: boolean;
  is_sensitive: boolean;
  is_advisory_only: true;
  requires_officer_verification: true;
  suggested_resolution: string | null;
  problem_assessment: string | null;
  resolution_steps: ResolutionStepItem[];
  citizen_next_steps: string[];
  preventive_measures: string[];
  estimated_timeline_note: string | null;
  synthesis_mode: "LLM_GROUNDED" | "DETERMINISTIC_PLAYBOOK";
  prediction: CitizenAIPredictionSummary | null;
  historical_precedents_used: number;
  is_recurring_area_issue: boolean;
  related_active_cases_count: number;
  agent_pipeline: CitizenAgentStepSummary[];
  department_name: string;
  expected_sla_days: number;
  advisory_note: string;
};

export type CitizenSpeechSource =
  | {
      kind: "ui_message";
      messageKey:
        | "saathi_welcome"
        | "voice_intake_hint"
        | "resolution_decision_prompt"
        | "voice_captured"
        | "voice_captured_segment"
        | "chat_analyzing"
        | "chat_more_detail"
        | "chat_prepared_fallback"
        | "chat_policy_passed"
        | "chat_policy_invalid"
        | "chat_tracking_loading"
        | "chat_tracking_not_found";
      language: Language;
    }
  | {
      kind: "draft_summary";
      categoryId: string;
      talukaName?: string | null;
      language: Language;
    }
  | {
      kind: "grievance_title";
      grievanceId: string;
      language?: Language;
    }
  | {
      kind: "resolution_summary";
      grievanceId: string;
      language?: Language;
    }
  | {
      kind: "submission_confirmation";
      grievanceId: string;
      language?: Language;
    };

export type CitizenSpeechSynthesizeResponse = {
  available: boolean;
  provider: "sarvam" | "none";
  language: Language;
  locale: "mr-IN" | "hi-IN" | "en-IN";
  audio_base64?: string | null;
  content_type?: string | null;
  model?: string | null;
  speaker?: string | null;
  translated: boolean;
  original_text_preserved: true;
  fallback_reason?: string | null;
};

export type CitizenResolutionSpeechText = {
  grievance_id: string;
  resolution_id: string;
  original_language: Language;
  playback_language: Language;
  playback_text: string;
  translated: boolean;
  translation_available: boolean;
  translation_provider: string;
  original_text_preserved: true;
  fallback_reason: string | null;
};

export const citizenApi = {
  transcribeSpeech: (
    formData: FormData,
    locale: Language | "auto",
    consent: boolean,
  ) => {
    formData.set(
      "locale",
      locale === "auto" ? "auto" : locale === "en" ? "en-IN" : `${locale}-IN`,
    );
    formData.set("consent", String(consent));
    return api.post("/ai/speech/transcribe", formData, {
      headers: { "Content-Type": undefined },
      timeout: 20_000,
    });
  },

  analyzeIntake: (payload: {
    raw_text: string;
    locale: Language;
    title?: string;
    category_id_hint?: string;
    taluka_hint?: string;
    suggested_device_taluka?: string;
    location_description?: string;
  }) => api.post("/ai/intake/analyze", payload),

  confirmIntake: (threadId: string, payload: {
    confirmed: boolean;
    clarifications?: {
      title?: string;
      description?: string;
      category_id?: string;
      taluka_name?: string;
      location_description?: string;
      locale?: Language;
    };
  }) => api.post(`/ai/intake/${encodeURIComponent(threadId)}/confirm`, payload),
  getProfile: () => api.get<CitizenProfile>("/profiles/me"),
  updateProfile: (payload: {
    display_name?: string;
    preferred_language?: Language;
    taluka_name?: string;
  }) => api.patch<CitizenProfile>("/profiles/me", payload),

  getCategories: () => api.get<PaginatedResponse<CategorySummary>>(
    "/categories",
    { params: { page_size: 100 } },
  ),
  getCategory: (categoryId: string) =>
    api.get<CategoryDetail>(`/categories/${encodeURIComponent(categoryId)}`),
  getTalukas: (params?: { page?: number; page_size?: number }) =>
    api.get<PaginatedResponse<TalukaSummary>>("/talukas", { params }),

  getMyGrievances: (params?: {
    page?: number;
    page_size?: number;
    status?: GrievanceStatus;
    category_id?: string;
  }) => api.get<PaginatedResponse<CitizenGrievanceSummary>>(
    "/grievances/me",
    { params },
  ),
  getGrievance: (id: string) =>
    api.get<CitizenGrievanceDetail>(
      `/grievances/${encodeURIComponent(id)}`,
    ),
  getResolutionGuidance: (id: string) =>
    api.get<CitizenAIResolutionGuidance>(
      `/ai/grievances/${encodeURIComponent(id)}/resolution-guidance`,
      { timeout: 35_000 },
    ),
  getResolutionSpeechText: (id: string) =>
    api.get<CitizenResolutionSpeechText>(
      `/ai/grievances/${encodeURIComponent(id)}/resolution-speech-text`,
      { timeout: 35_000 },
    ),
  synthesizeSpeech: (source: CitizenSpeechSource, signal?: AbortSignal) => {
    const payload =
      source.kind === "ui_message"
        ? {
            kind: "ui_message" as const,
            message_key: source.messageKey,
            language: source.language,
          }
        : source.kind === "draft_summary"
          ? {
              kind: "draft_summary" as const,
              category_id: source.categoryId,
              language: source.language,
              ...(source.talukaName ? { taluka_name: source.talukaName } : {}),
            }
          : {
              kind: source.kind,
              grievance_id: source.grievanceId,
              ...(source.language ? { language: source.language } : {}),
            };
    return api.post<CitizenSpeechSynthesizeResponse>(
      "/ai/speech/synthesize",
      payload,
      { timeout: 25_000, signal },
    );
  },
  getTimeline: (id: string, params?: { page?: number; page_size?: number }) =>
    api.get<PaginatedResponse<CitizenTimelineEvent>>(
      `/grievances/${encodeURIComponent(id)}/timeline`,
      { params },
    ),
  trackGrievance: (trackingNumber: string) =>
    api.get<CitizenGrievanceDetail>(
      `/grievances/track/${encodeURIComponent(trackingNumber)}`,
    ),

  submitGrievance: (
    payload: {
      title: string;
      description: string;
      category_id: string;
      taluka_name: string;
      original_language: Language;
      location_description?: string | null;
      policy_revision?: string;
      answers?: Record<string, unknown>;
    },
    idempotencyKey?: string,
  ) =>
    api.post("/grievances", payload, {
      headers: { "Idempotency-Key": idempotencyKey || crypto.randomUUID() },
    }),

  confirmResolution: (
    id: string,
    payload: {
      resolution_id: string;
      expected_version: number;
      rating?: number;
      comment?: string;
    },
    idempotencyKey: string,
  ) =>
    api.post(`/grievances/${encodeURIComponent(id)}/confirm-resolution`, payload, {
      headers: { "Idempotency-Key": idempotencyKey },
    }),
  dispute: (
    id: string,
    payload: {
      resolution_id: string;
      expected_version: number;
      reason: string;
    },
    idempotencyKey: string,
  ) =>
    api.post(`/grievances/${encodeURIComponent(id)}/dispute`, payload, {
      headers: { "Idempotency-Key": idempotencyKey },
    }),
  reopen: (
    id: string,
    payload: {
      resolution_id: string;
      expected_version: number;
      reason: string;
    },
    idempotencyKey: string,
  ) =>
    api.post(`/grievances/${encodeURIComponent(id)}/reopen`, payload, {
      headers: { "Idempotency-Key": idempotencyKey },
    }),

  resolveLocation: (payload: {
    latitude: number;
    longitude: number;
    accuracy_meters?: number | null;
    locale?: Language;
    purpose?: "onboarding" | "profile_edit" | "grievance_intake" | "voice_intake" | "clarification" | "incident_matching";
  }) => api.post<LocationResolveResponse>("/location/resolve", payload),

  uploadAttachment: (
    grievanceId: string,
    file: File,
    idempotencyKey: string,
    options?: { caption?: string; evidence_type?: string },
  ) => {
    const formData = new FormData();
    formData.append("file", file);
    if (options?.caption) formData.append("caption", options.caption);
    if (options?.evidence_type) formData.append("evidence_type", options.evidence_type);
    return api.post<AttachmentItem>(
      `/grievances/${encodeURIComponent(grievanceId)}/attachments`,
      formData,
      {
        headers: {
          "Content-Type": undefined,
          "Idempotency-Key": idempotencyKey,
        },
        timeout: 30_000,
      },
    );
  },

  getAttachments: (grievanceId: string, params?: { page?: number; page_size?: number }) =>
    api.get<AttachmentListResponse>(
      `/grievances/${encodeURIComponent(grievanceId)}/attachments`,
      { params },
    ),

  getAttachmentAccess: (attachmentId: string, variant: "thumbnail" | "full" = "thumbnail") =>
    api.get<EvidenceAccessResponse>(
      `/attachments/${encodeURIComponent(attachmentId)}/access`,
      { params: { variant } },
    ),
  // E01 — Live Policy and Dynamic Intake
  getActivePolicy: () =>
    api.get<ActivePolicyResponse>("/policies/active"),

  getPolicyIntakeSchema: (categoryId: string, talukaName: string) =>
    api.get<PolicyIntakeSchemaResponse>("/policies/intake-schema", {
      params: { category_id: categoryId, taluka_name: talukaName },
    }),

  evaluatePolicy: (payload: {
    category_id: string;
    taluka_name: string;
    answers: Record<string, unknown>;
  }) => api.post<PolicyEvaluateResponse>("/policies/evaluate", payload),

  getGrievancePolicy: (grievanceId: string) =>
    api.get(`/grievances/${encodeURIComponent(grievanceId)}/policy`),

  patchGrievanceAnswers: (
    grievanceId: string,
    payload: {
      policy_revision?: string;
      expected_version: number;
      answers: Record<string, unknown>;
    },
  ) =>
    api.patch<GrievanceAnswersPatchResponse>(
      `/grievances/${encodeURIComponent(grievanceId)}/answers`,
      payload,
    ),
};

type PageLoader<T> = (
  params: { page: number; page_size: number },
) => Promise<{ data: PaginatedResponse<T> }>;

async function fetchAllPages<T>(
  loadPage: PageLoader<T>,
): Promise<{ items: T[]; total_items: number }> {
  const pageSize = 100;
  const firstPage = await loadPage({ page: 1, page_size: pageSize });
  const { total_items: totalItems, total_pages: totalPages } = firstPage.data;

  if (
    firstPage.data.page !== 1 ||
    firstPage.data.page_size !== pageSize ||
    !Number.isSafeInteger(totalItems) ||
    totalItems < 0 ||
    !Number.isSafeInteger(totalPages) ||
    totalPages < 0 ||
    !Array.isArray(firstPage.data.items)
  ) {
    throw new Error("The backend returned invalid pagination metadata.");
  }

  const items = [...firstPage.data.items];

  for (let page = 2; page <= totalPages; page += 1) {
    const response = await loadPage({ page, page_size: pageSize });
    if (
      response.data.page !== page ||
      response.data.page_size !== pageSize ||
      response.data.total_items !== totalItems ||
      response.data.total_pages !== totalPages ||
      !Array.isArray(response.data.items)
    ) {
      throw new Error("Pagination metadata changed while loading records.");
    }
    items.push(...response.data.items);
  }

  if (items.length !== totalItems) {
    throw new Error("The backend returned an incomplete paginated result.");
  }

  return { items, total_items: totalItems };
}

export function getAllMyGrievances() {
  return fetchAllPages(({ page, page_size }) =>
    citizenApi.getMyGrievances({ page, page_size }),
  );
}

export function getAllTalukas() {
  return fetchAllPages(({ page, page_size }) =>
    citizenApi.getTalukas({ page, page_size }),
  );
}


export type DynamicFieldType = "text" | "integer" | "boolean" | "enum";

export type DynamicFieldDefinition = {
  field_id: string;
  prompt: string;
  type: DynamicFieldType;
  required: boolean;
  minimum?: number | null;
  maximum?: number | null;
  options?: string[];
};

export type ActivePolicyResponse = {
  policy_version: string;
  policy_revision: string;
  activated_at: string;
  category_count: number;
  department_count: number;
  field_count: number;
};

export type PolicyIntakeSchemaResponse = {
  policy_version: string;
  policy_revision: string;
  category_id: string;
  taluka_name: string;
  department_id: string;
  department_name: string;
  sla_days: number;
  human_review_required: boolean;
  requires_citizen_confirmation: boolean;
  fields: DynamicFieldDefinition[];
};

export type FieldValidationIssue = {
  field_id: string;
  code: string;
  message: string;
};

export type PolicyEvaluateResponse = {
  policy_version: string;
  policy_revision: string;
  category_id: string;
  taluka_name: string;
  department_id: string;
  department_name: string;
  sla_days: number;
  requires_follow_up: boolean;
  missing_fields: string[];
  invalid_fields: FieldValidationIssue[];
  human_review_required: boolean;
  requires_citizen_confirmation: boolean;
};

export type GrievanceAnswersPatchResponse = {
  grievance_id: string;
  policy_version: string;
  policy_revision: string;
  grievance_version: number;
  submitted_answers: Record<string, unknown>;
  missing_fields: string[];
  invalid_fields: FieldValidationIssue[];
  requires_follow_up: boolean;
};