import { api } from "./client";

export type Language = "en" | "hi" | "mr";

export type GrievanceStatus =
  | "SUBMITTED"
  | "ASSIGNED"
  | "IN_PROGRESS"
  | "RESOLVED"
  | "CLOSED"
  | "REOPENED";

export type GrievancePriority = "LOW" | "MEDIUM" | "HIGH" | "CRITICAL";

export type WorkflowAction = "ASSIGN" | "REASSIGN" | "START_WORK" | "RESOLVE";

export type EvidenceType =
  | "CITIZEN_INITIAL"
  | "CITIZEN_ADDITIONAL"
  | "OFFICER_RESOLUTION"
  | "CITIZEN_DISPUTE"
  | "CITIZEN_REOPEN";

export type AttachmentUploadStatus =
  | "PENDING"
  | "READY"
  | "LINKED"
  | "FAILED"
  | "DELETE_PENDING"
  | "DELETED"
  | "EXPIRED";

export type EvidenceVariant = "thumbnail" | "full";

export type PaginatedResponse<T> = {
  items: T[];
  page: number;
  page_size: number;
  total_items: number;
  total_pages: number;
  has_next: boolean;
  has_previous: boolean;
};

export type StaffAssignmentSummary = {
  assignment_id: string;
  officer_membership_id: string;
  officer_display_name: string | null;
  assigned_by_membership_id: string;
  assigned_by_display_name: string | null;
  department_id: string;
  assigned_at: string;
  is_active: boolean;
  ended_at: string | null;
};

export type StaffResolutionSummary = {
  resolution_id: string;
  assignment_id: string;
  resolution_cycle: number;
  resolved_by_membership_id: string;
  resolved_by_display_name: string | null;
  public_resolution_summary: string;
  internal_resolution_notes: string | null;
  resolved_at: string;
  resolved_within_sla: boolean;
};

export type StaffReopeningSummary = {
  reopening_id: string;
  resolution_id: string;
  resolution_cycle: number;
  reopening_source: "RESOLUTION_DISPUTE" | "CLOSED_GRIEVANCE_REOPEN";
  reason: string | null;
  previous_status: GrievanceStatus;
  resulting_version: number;
  reopened_at: string;
};

export type StaffGrievanceQueueItem = {
  grievance_id: string;
  tracking_number: string;
  title: string | null;
  content_redacted: boolean;
  category_id: string;
  category: string;
  subcategory: string;
  department_id: string;
  department_name: string;
  taluka_name: string;
  original_language: Language;
  status: GrievanceStatus;
  priority: GrievancePriority;
  submitted_at: string;
  sla_days: number;
  sla_due_at: string;
  is_overdue: boolean;
  remaining_seconds: number;
  is_sensitive: boolean;
  identity_hiding: boolean;
  active_assignment: StaffAssignmentSummary | null;
  is_assigned: boolean;
};

export type StaffGrievanceDetail = StaffGrievanceQueueItem & {
  description: string | null;
  location_description: string | null;
  auto_resolution_allowed: boolean;
  submission_channel: "WEB";
  updated_at: string;
  version: number;
  resolution: StaffResolutionSummary | null;
  allowed_actions: WorkflowAction[];
  workflow_restricted: boolean;
  workflow_restriction_reason: string | null;
  reopening_count: number;
  latest_reopening: StaffReopeningSummary | null;
};

export type StaffWorkflowActionResponse = {
  grievance_id: string;
  tracking_number: string;
  action: WorkflowAction;
  previous_status: GrievanceStatus;
  status: GrievanceStatus;
  version: number;
  department_id: string;
  active_assignment: StaffAssignmentSummary | null;
  resolution: StaffResolutionSummary | null;
  allowed_actions: WorkflowAction[];
  workflow_restricted: boolean;
  idempotent_replay: boolean;
  updated_at: string;
};

export type StaffWorkflowAssignmentHistoryItem = {
  assignment_id: string;
  officer_membership_id: string;
  officer_display_name: string | null;
  assigned_by_membership_id: string;
  assigned_by_display_name: string | null;
  department_id: string;
  assigned_at: string;
  assignment_reason: string | null;
  is_active: boolean;
  ended_at: string | null;
  ended_by_membership_id: string | null;
  ended_by_display_name: string | null;
  end_reason: string | null;
};

export type StaffWorkflowAuditItem = {
  audit_id: string;
  action_type: WorkflowAction;
  previous_status: GrievanceStatus;
  new_status: GrievanceStatus;
  actor_membership_id: string;
  actor_display_name: string | null;
  actor_role_snapshot: "OFFICER" | "SUPERVISOR";
  department_id: string;
  target_officer_membership_id: string | null;
  target_officer_display_name: string | null;
  internal_reason: string | null;
  grievance_version: number;
  occurred_at: string;
};

export type StaffGrievanceWorkflowHistoryResponse = {
  grievance_id: string;
  tracking_number: string;
  department_id: string;
  status: GrievanceStatus;
  version: number;
  workflow_restricted: boolean;
  workflow_restriction_reason: string | null;
  active_assignment: StaffAssignmentSummary | null;
  assignment_history: StaffWorkflowAssignmentHistoryItem[];
  resolution: StaffResolutionSummary | null;
  audit_trail: StaffWorkflowAuditItem[];
  allowed_actions: WorkflowAction[];
  reopening_count: number;
  latest_reopening: StaffReopeningSummary | null;
};

export type AttachmentResponse = {
  attachment_id: string;
  grievance_id: string;
  evidence_type: EvidenceType;
  upload_status: AttachmentUploadStatus;
  mime_type: string;
  file_size_bytes: number;
  width: number;
  height: number;
  thumbnail_available: boolean;
  caption: string | null;
  assignment_id: string | null;
  resolution_id: string | null;
  feedback_id: string | null;
  reopening_id: string | null;
  content_sha256: string;
  created_at: string;
  finalized_at: string | null;
  version: number;
  restricted_by_privacy: boolean;
  access_allowed: boolean;
};

export type AttachmentListResponse = {
  items: AttachmentResponse[];
  page: number;
  page_size: number;
  total: number;
  has_more: boolean;
};

export type EvidenceAccessResponse = {
  attachment_id: string;
  variant: EvidenceVariant;
  access_url: string;
  expires_in_seconds: number;
};

export type EvidenceComparisonCycleResponse = {
  resolution_id: string;
  resolution_cycle: number;
  resolved_at: string;
  resolution_evidence: AttachmentResponse[];
  dispute_evidence: AttachmentResponse[];
  reopening_evidence: AttachmentResponse[];
};

export type EvidenceComparisonResponse = {
  grievance_id: string;
  original_evidence: AttachmentResponse[];
  additional_evidence: AttachmentResponse[];
  resolution_cycles: EvidenceComparisonCycleResponse[];
};

export type EvidenceAssessmentPairResponse = {
  before_attachment_id: string;
  after_attachment_id: string;
  assessment: string;
  possible_reuse: boolean;
  location_consistency: string;
  timestamp_consistency: string;
  quality_observations: string[];
  observations: string[];
  repair_proven: boolean;
  officer_note: string | null;
};

export type EvidenceAssessmentResponse = {
  grievance_id: string;
  pairs: EvidenceAssessmentPairResponse[];
};

export type StaffQueueParams = {
  page?: number;
  page_size?: number;
  department_id?: string;
  status?: GrievanceStatus;
  category_id?: string;
  priority?: GrievancePriority;
  overdue?: boolean;
};

export type AttachmentListParams = {
  page?: number;
  page_size?: number;
  evidence_type?: EvidenceType;
  resolution_id?: string;
};

export type StartWorkPayload = {
  expected_version: number;
};

export type ResolvePayload = {
  expected_version: number;
  public_resolution_summary: string;
  internal_resolution_notes?: string | null;
  resolution_attachment_ids?: string[];
};

export type EligibleOfficerSummary = {
  membership_id: string;
  display_name: string | null;
  department_id: string;
  department_role: "OFFICER";
  is_active: boolean;
  active_assigned_count: number;
  active_in_progress_count: number;
  active_overdue_count: number;
  total_active_count: number;
};

export type EligibleOfficerListResponse = {
  department_id: string;
  items: EligibleOfficerSummary[];
  total: number;
};

export type DepartmentWorkloadSummary = {
  department_id: string;
  department_name: string;
  submitted_count: number;
  assigned_count: number;
  in_progress_count: number;
  resolved_count: number;
  overdue_open_count: number;
  due_within_24_hours_count: number;
  sensitive_open_count: number;
  active_officer_count: number;
  open_total: number;
  reopened_count: number;
  closed_count: number;
};

export type AssignPayload = {
  officer_membership_id: string;
  expected_version: number;
  assignment_reason?: string | null;
};

export type ReassignPayload = {
  officer_membership_id: string;
  expected_version: number;
  reason: string;
};

export type StaffAIResolutionStep = {
  step_number: number;
  title: string;
  detail: string;
  responsible_party: string;
};

export type StaffAICopilotA05 = {
  grievance_id?: string | null;
  sla_days?: number | null;
  effective_review_priority?: string | null;
  recommended_queue_lane?: string | null;
  escalation_recommended?: boolean;
  prediction_available?: boolean;
  deadline_risk?: "none" | "warning" | "overdue" | null;
  risk_level?: "LOW" | "MEDIUM" | "HIGH" | "CRITICAL" | null;
  historical_sample_size?: number;
  late_fraction?: number | null;
  median_resolution_days?: number | null;
};

export type StaffAICopilotA06 = {
  grievance_id?: string | null;
  proposal_status: string;
  proposed_action_redacted: string;
  evidence_refs: string[];
  requires_human_review: boolean;
  requires_citizen_confirmation: boolean;
  can_close: boolean;
  reopening_count: number;
  veto_reasons: string[];
  problem_assessment?: string | null;
  resolution_steps?: StaffAIResolutionStep[];
  citizen_next_steps?: string[];
  preventive_measures?: string[];
  estimated_timeline_note?: string | null;
  synthesis_mode?: "LLM_GROUNDED" | "DETERMINISTIC_PLAYBOOK";
};

export type StaffAICopilotResponse = {
  thread_id: string;
  trace_id: string;
  status: string;
  human_review_required: boolean;
  a04?: {
    is_cluster_candidate?: boolean;
    duplicate_candidates?: unknown[];
    member_grievance_refs?: string[];
    review_recommendation?: string;
  } | null;
  a05?: StaffAICopilotA05 | null;
  a06?: StaffAICopilotA06 | null;
  security_notices?: string[];
};

export const staffApi = {
  getStaffQueue: (params?: StaffQueueParams) =>
    api.get<PaginatedResponse<StaffGrievanceQueueItem>>(
      "/staff/grievances",
      { params },
    ),

  getAllStaffQueue: async (
    params?: Omit<StaffQueueParams, "page" | "page_size">,
  ) => {
    const firstResponse = await api.get<PaginatedResponse<StaffGrievanceQueueItem>>(
      "/staff/grievances",
      { params: { ...params, page: 1, page_size: 100 } },
    );
    const items = [...firstResponse.data.items];
    for (let page = 2; page <= firstResponse.data.total_pages; page += 1) {
      const response = await api.get<PaginatedResponse<StaffGrievanceQueueItem>>(
        "/staff/grievances",
        { params: { ...params, page, page_size: 100 } },
      );
      items.push(...response.data.items);
    }
    return { ...firstResponse.data, items };
  },

  getAssignedToMe: (params?: StaffQueueParams) =>
    api.get<PaginatedResponse<StaffGrievanceQueueItem>>(
      "/staff/grievances/assigned-to-me",
      { params },
    ),

  getStaffGrievance: (grievanceId: string) =>
    api.get<StaffGrievanceDetail>(
      `/staff/grievances/${encodeURIComponent(grievanceId)}`,
    ),

  startWork: (
    grievanceId: string,
    payload: StartWorkPayload,
    idempotencyKey: string,
  ) =>
    api.post<StaffWorkflowActionResponse>(
      `/staff/grievances/${encodeURIComponent(grievanceId)}/start`,
      payload,
      { headers: { "Idempotency-Key": idempotencyKey } },
    ),

  resolve: (
    grievanceId: string,
    payload: ResolvePayload,
    idempotencyKey: string,
  ) =>
    api.post<StaffWorkflowActionResponse>(
      `/staff/grievances/${encodeURIComponent(grievanceId)}/resolve`,
      payload,
      { headers: { "Idempotency-Key": idempotencyKey } },
    ),

  getWorkflowHistory: (grievanceId: string) =>
    api.get<StaffGrievanceWorkflowHistoryResponse>(
      `/staff/grievances/${encodeURIComponent(grievanceId)}/workflow`,
    ),

  listAttachments: (
    grievanceId: string,
    params?: AttachmentListParams,
  ) =>
    api.get<AttachmentListResponse>(
      `/grievances/${encodeURIComponent(grievanceId)}/attachments`,
      { params },
    ),

  getEvidenceAccess: (
    attachmentId: string,
    variant: EvidenceVariant = "thumbnail",
  ) =>
    api.get<EvidenceAccessResponse>(
      `/attachments/${encodeURIComponent(attachmentId)}/access`,
      { params: { variant } },
    ),

  getEvidenceComparison: (grievanceId: string) =>
    api.get<EvidenceComparisonResponse>(
      `/grievances/${encodeURIComponent(grievanceId)}/evidence-comparison`,
    ),

  getEvidenceAssessment: (grievanceId: string) =>
    api.get<EvidenceAssessmentResponse>(
      `/staff/grievances/${encodeURIComponent(grievanceId)}/evidence-assessment`,
    ),

  uploadResolutionEvidence: (
    grievanceId: string,
    formData: FormData,
    expectedVersion: number,
    idempotencyKey: string,
    caption?: string,
  ) => {
    formData.set("expected_version", String(expectedVersion));
    if (caption !== undefined) formData.set("caption", caption);

    return api.post<AttachmentResponse>(
      `/staff/grievances/${encodeURIComponent(grievanceId)}/resolution-evidence`,
      formData,
      {
        headers: {
          "Content-Type": undefined,
          "Idempotency-Key": idempotencyKey,
        },
      },
    );
  },

  listDepartmentOfficers: (departmentId: string) =>
    api.get<EligibleOfficerListResponse>(
      `/departments/${encodeURIComponent(departmentId)}/officers`,
    ),

  getDepartmentWorkload: (departmentId: string) =>
    api.get<DepartmentWorkloadSummary>(
      `/departments/${encodeURIComponent(departmentId)}/workload`,
    ),

  assign: (
    grievanceId: string,
    payload: AssignPayload,
    idempotencyKey: string,
  ) =>
    api.post<StaffWorkflowActionResponse>(
      `/staff/grievances/${encodeURIComponent(grievanceId)}/assign`,
      payload,
      { headers: { "Idempotency-Key": idempotencyKey } },
    ),

  reassign: (
    grievanceId: string,
    payload: ReassignPayload,
    idempotencyKey: string,
  ) =>
    api.post<StaffWorkflowActionResponse>(
      `/staff/grievances/${encodeURIComponent(grievanceId)}/reassign`,
      payload,
      { headers: { "Idempotency-Key": idempotencyKey } },
    ),

  analyzeCopilot: (
    grievanceId: string,
    track: "FULL_LIFECYCLE" | "RESOLUTION_REVIEW" | "OFFICER_COPILOT" = "FULL_LIFECYCLE",
  ) =>
    api.post<StaffAICopilotResponse>(
      "/ai/copilot/analyze",
      {
        track,
        existing_grievance_id: grievanceId,
      },
      { timeout: 35_000 },
    ),
};
