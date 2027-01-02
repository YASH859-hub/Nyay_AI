import axios from "axios";
import { api } from "./client";

export type PlatformRole = "CITIZEN" | "STAFF" | "ADMIN";
export type DepartmentRole = "OFFICER" | "SUPERVISOR";

export type AdminMembershipItem = {
  membership_id: string;
  department_id: string;
  department_name: string | null;
  department_role: DepartmentRole;
  is_active: boolean;
  active_assigned_count: number;
  created_at: string;
  updated_at: string;
};

export type AdminStaffSummaryItem = {
  user_id: string;
  display_name: string | null;
  platform_role: PlatformRole;
  preferred_language: string;
  taluka_name: string | null;
  is_active: boolean;
  memberships: AdminMembershipItem[];
  assigned_grievances: number;
  pending_grievances: number;
  in_progress_grievances: number;
  resolved_grievances: number;
  overdue_grievances: number;
  created_at: string;
  updated_at: string;
};

export type AdminStaffListResponse = {
  items: AdminStaffSummaryItem[];
  page: number;
  page_size: number;
  total_items: number;
  total_pages: number;
};

export type AdminStaffWorkloadItem = {
  grievance_id: string;
  tracking_number: string;
  title: string;
  department_id: string;
  status: string;
  priority: string;
  sla_due_at: string;
  is_overdue: boolean;
  assigned_at: string;
};

export type AdminStaffDetailResponse = {
  profile: AdminStaffSummaryItem;
  recent_assignments: AdminStaffWorkloadItem[];
};

export type AdminStaffWorkloadResponse = {
  user_id: string;
  display_name: string | null;
  platform_role: string;
  is_active: boolean;
  total_active_assignments: number;
  pending_count: number;
  in_progress_count: number;
  resolved_count: number;
  overdue_count: number;
  active_items: AdminStaffWorkloadItem[];
};

export type AdminDashboardKpis = {
  total_grievances: number;
  pending_action: number;
  in_progress: number;
  resolved_closed: number;
  overdue_grievances: number;
  escalated_cases: number;
  awaiting_human_review: number;
  active_staff: number;
};

export type AdminSlaOverview = {
  within_sla: number;
  due_soon: number;
  overdue: number;
  escalated: number;
  compliance_percentage: number;
};

export type AdminDepartmentPerformanceItem = {
  department_id: string;
  department_name: string;
  jurisdiction_type: string | null;
  total_grievances: number;
  pending_count: number;
  in_progress_count: number;
  resolved_closed_count: number;
  overdue_count: number;
  reopened_count: number;
  compliance_percentage: number;
  active_officers: number;
  active_supervisors: number;
};

export type AdminOfficerWorkloadItem = {
  membership_id: string;
  user_id: string;
  display_name: string;
  department_id: string;
  department_name: string;
  department_role: string;
  active_count: number;
  pending_count: number;
  in_progress_count: number;
  overdue_count: number;
  resolved_count: number;
};

export type AdminGrievanceListItem = {
  grievance_id: string;
  tracking_number: string;
  title: string;
  category_id: string;
  category_name: string | null;
  department_id: string;
  department_name: string | null;
  taluka_name: string;
  priority: string;
  status: string;
  sla_days: number;
  sla_due_at: string;
  submitted_at: string;
  version: number;
  is_overdue: boolean;
  is_due_soon: boolean;
  is_sensitive: boolean;
  identity_hiding: boolean;
  human_review_required: boolean;
  assigned_officer_membership_id: string | null;
  assigned_officer_name: string | null;
  citizen_display_name: string | null;
  policy_version: string | null;
  escalation_level: string | null;
};

export type AdminGrievanceListResponse = {
  items: AdminGrievanceListItem[];
  page: number;
  page_size: number;
  total_items: number;
  total_pages: number;
};

export type AdminTimelineEventItem = {
  event_id: string;
  event_type: string;
  previous_status: string | null;
  new_status: string;
  actor_type: string;
  occurred_at: string;
  metadata: Record<string, unknown>;
};

export type AdminAssignmentHistoryItem = {
  assignment_id: string;
  department_id: string;
  officer_membership_id: string;
  officer_name: string | null;
  assigned_by_role: string;
  assigned_by_label: string;
  assigned_at: string;
  assignment_reason: string | null;
  is_active: boolean;
  ended_at: string | null;
  end_reason: string | null;
};

export type AdminResolutionHistoryItem = {
  resolution_id: string;
  resolution_cycle: number;
  public_summary: string;
  resolved_at: string;
  resolved_within_sla: boolean;
};

export type AdminReopeningHistoryItem = {
  reopening_id: string;
  reopening_sequence: number;
  reason_redacted: string;
  reopened_at: string;
};

export type AdminEvidenceItem = {
  attachment_id: string;
  grievance_id: string;
  tracking_number: string | null;
  department_id: string | null;
  evidence_type: string;
  upload_status: string;
  mime_type: string;
  file_size_bytes: number;
  width: number;
  height: number;
  caption_redacted: string | null;
  created_at: string;
  human_verification_required: boolean;
};

export type AdminTaskItem = {
  task_id: string;
  task_key: string;
  grievance_id: string;
  tracking_number: string | null;
  title_redacted: string;
  department_id: string;
  owner_role: string;
  status: string;
  is_required: boolean;
  deadline_at: string;
  transfers_locked: boolean;
  human_intervention_required: boolean;
  progress_count: number;
  version: number;
  updated_at: string;
};

export type AdminFollowupItem = {
  followup_id: string;
  grievance_id: string;
  tracking_number: string | null;
  department_id: string | null;
  followup_type: string;
  status: string;
  reminder_count: number;
  maximum_reminders: number;
  urgency_level: string;
  response_due_at: string | null;
  last_reminder_at: string | null;
  next_reminder_at: string | null;
  human_intervention_required: boolean;
  created_at: string;
};

export type AdminGrievanceDetailResponse = {
  grievance: AdminGrievanceListItem;
  description_redacted: string;
  location_description_redacted: string | null;
  original_language: string;
  updated_at: string;
  events: AdminTimelineEventItem[];
  assignments: AdminAssignmentHistoryItem[];
  resolutions: AdminResolutionHistoryItem[];
  reopenings: AdminReopeningHistoryItem[];
  evidence: AdminEvidenceItem[];
  tasks: AdminTaskItem[];
  followups: AdminFollowupItem[];
  eligible_officers: AdminOfficerWorkloadItem[];
};

export type AdminAssignmentActionResponse = {
  grievance_id: string;
  tracking_number: string;
  assignment_id: string;
  department_id: string;
  officer_membership_id: string;
  officer_display_name: string | null;
  status: string;
  version: number;
  assigned_by_role: string;
  assigned_at: string;
};

export type AdminAssignmentsOverviewResponse = {
  unassigned_count: number;
  assigned_count: number;
  unassigned_grievances: AdminGrievanceListItem[];
  assigned_grievances: AdminGrievanceListItem[];
  officer_workloads: AdminOfficerWorkloadItem[];
  recent_reassignments: AdminAssignmentHistoryItem[];
};

export type AdminAuditLogItem = {
  id: string;
  actor_user_id: string;
  actor_display_name: string | null;
  action: string;
  target_entity_type: string;
  target_entity_id: string;
  reason: string;
  previous_state: Record<string, unknown>;
  new_state: Record<string, unknown>;
  outcome: string;
  correlation_id: string;
  occurred_at: string;
};

export type AdminAuditLogListResponse = {
  items: AdminAuditLogItem[];
  page: number;
  page_size: number;
  total_items: number;
  total_pages: number;
  audit_table_available: boolean;
};

export type AdminActivePolicySummary = {
  policy_version: string;
  policy_revision: string;
  activated_at: string | null;
  category_count: number;
  department_count: number;
  field_count: number;
};

export type AdminDashboardResponse = {
  generated_at: string;
  kpis: AdminDashboardKpis;
  sla_overview: AdminSlaOverview;
  recent_grievances: AdminGrievanceListItem[];
  department_performance: AdminDepartmentPerformanceItem[];
  officer_workload: AdminOfficerWorkloadItem[];
  immediate_intervention: AdminGrievanceListItem[];
  recently_reopened: AdminGrievanceListItem[];
  active_policy: AdminActivePolicySummary | null;
  recent_audit_logs: AdminAuditLogItem[];
};

export type AdminAgentMetricItem = {
  agent_id: string;
  agent_name: string;
  executions: number;
  successes: number;
  failures: number;
  fallbacks: number;
  human_review_flags: number;
  avg_latency_ms: number | null;
};

export type AdminSecurityEventItem = {
  event_id: string;
  trace_id: string;
  event_type: string;
  outcome: string;
  reason_code: string | null;
  grievance_id: string | null;
  occurred_at: string;
};

export type AdminAIMonitoringResponse = {
  generated_at: string;
  telemetry_available: boolean;
  total_runs: number;
  llm_provider: string;
  embedding_provider: string;
  location_enabled: boolean;
  langfuse_enabled: boolean;
  agent_metrics: AdminAgentMetricItem[];
  security_events: AdminSecurityEventItem[];
};

export type AdminBreakdownItem = {
  label: string;
  count: number;
  overdue_count: number;
  resolved_count: number;
};

export type AdminAnalyticsResponse = {
  generated_at: string;
  kpis: AdminDashboardKpis;
  sla_overview: AdminSlaOverview;
  by_department: AdminDepartmentPerformanceItem[];
  by_status: AdminBreakdownItem[];
  by_priority: AdminBreakdownItem[];
  by_taluka: AdminBreakdownItem[];
};

export type AdminEscalationListResponse = {
  items: AdminGrievanceListItem[];
  page: number;
  page_size: number;
  total_items: number;
  total_pages: number;
  overdue_count: number;
  reopened_count: number;
  critical_count: number;
  human_review_count: number;
};

export type AdminTaskListResponse = {
  items: AdminTaskItem[];
  page: number;
  page_size: number;
  total_items: number;
  total_pages: number;
  blocked_count: number;
  loop_locked_count: number;
  table_available: boolean;
};

export type DepartmentTaskCreatePayload = {
  task_key: string;
  title: string;
  department_id: string;
  owner_user_id: string;
  deadline_at: string;
  is_required?: boolean;
  prerequisite_task_ids?: string[];
};

export type DepartmentTaskActionResponse = {
  id: string;
  task_key: string;
  grievance_id: string;
  title_redacted: string;
  department_id: string;
  owner_user_id: string;
  owner_role: string;
  deadline_at: string;
  is_required: boolean;
  status: string;
  transfers_locked: boolean;
  responsible_owner_user_id: string | null;
  responsible_owner_role: string | null;
  responsible_department_id: string | null;
  human_intervention_required: boolean;
  progress_count: number;
  transfer_leg_sequence: number;
  version: number;
  prerequisite_task_ids: string[];
};

export type TaskCompleteActionResponse = {
  task: DepartmentTaskActionResponse;
  unblocked_task_ids: string[];
};

export type TaskTransferActionResponse = {
  task: DepartmentTaskActionResponse;
  loop_detected: boolean;
  loop_type: string | null;
  transfer_entry_id: string;
};

export type TaskTransferHistoryItem = {
  id: string;
  task_id: string;
  entry_type: string;
  from_department_id: string;
  to_department_id: string;
  reason_redacted: string;
  had_progress_since_previous_transfer: boolean;
  created_at: string;
};

export type AdminFollowupListResponse = {
  items: AdminFollowupItem[];
  page: number;
  page_size: number;
  total_items: number;
  total_pages: number;
  human_intervention_count: number;
  table_available: boolean;
};

export type AdminEvidenceListResponse = {
  items: AdminEvidenceItem[];
  page: number;
  page_size: number;
  total_items: number;
  total_pages: number;
  table_available: boolean;
};

export type AdminNotificationItem = {
  outbox_id: string;
  event_id: string;
  event_type: string;
  grievance_id: string | null;
  recipient_alias: string;
  preferred_language: string;
  template: string;
  is_sensitive_masked: boolean;
  delivery_statuses: Record<string, string>;
  created_at: string;
};

export type AdminNotificationListResponse = {
  items: AdminNotificationItem[];
  page: number;
  page_size: number;
  total_items: number;
  total_pages: number;
};

export type HotspotGrievanceReference = {
  grievance_id: string;
  category_id: string;
  department_id: string;
  taluka: string;
  locality: string;
  submitted_at: string | null;
  status: string;
  resolved_at: string | null;
};

export type HotspotEpisodeItem = {
  episode_id: string;
  taluka: string;
  locality: string;
  issue_family: string;
  start_date: string | null;
  end_date: string | null;
  report_count: number;
  grievance_ids: string[];
  category_ids: string[];
  was_repaired: boolean;
  repaired_at: string | null;
};

export type HotspotCrossCategoryLink = {
  taluka: string;
  locality: string;
  category_ids: string[];
  issue_family: string;
  explanation: string;
  supporting_grievance_ids: string[];
};

export type HotspotRootCauseHypothesis = {
  hypothesis: string;
  supporting_grievance_ids: string[];
  cross_category_supported: boolean;
  confidence_level: "LOW" | "MODERATE" | string;
  uncertainty_note: string;
};

export type HotspotPreventiveInspection = {
  taluka: string;
  locality: string;
  recommended_departments: string[];
  inspection_scope: string;
  rationale: string;
  requires_officer_review: boolean;
  auto_dispatched: boolean;
};

export type HotspotAnalysisResponse = {
  classification:
    | "SINGLE_INCIDENT_MULTIPLE_REPORTS"
    | "RECURRING_HOTSPOT"
    | "SEPARATE_INCIDENTS"
    | "INSUFFICIENT_DATA"
    | string;
  episodes: HotspotEpisodeItem[];
  hotspot_localities: string[];
  cross_category_links: HotspotCrossCategoryLink[];
  possible_root_causes: HotspotRootCauseHypothesis[];
  uncertainty_explanation: string;
  preventive_inspections: HotspotPreventiveInspection[];
  supporting_references: HotspotGrievanceReference[];
  excluded_retry_ids: string[];
  privacy_excluded_count: number;
  requires_human_review: boolean;
};

export type PolicyValidationErrorItem = {
  file: string;
  line: number | null;
  identifier: string | null;
  code: string;
  message: string;
};

export type AdminPolicyHistoryItem = {
  event_id: string;
  policy_version: string;
  policy_revision: string;
  previous_version: string | null;
  snapshot_fingerprint: string;
  status: string;
  affected_open_cases: number;
  routing_changes: number;
  deadline_changes: number;
  follow_ups_required: number;
  review_changes: number;
  occurred_at: string;
};

export type AdminPolicyHistoryResponse = {
  active_version: string;
  active_revision: string;
  items: AdminPolicyHistoryItem[];
};

export type AdminPolicyValidationResponse = {
  valid: boolean;
  requested_version: string;
  active_version: string;
  active_revision: string;
  snapshot_fingerprint: string | null;
  department_count: number;
  category_count: number;
  local_rule_count: number;
  field_count: number;
  errors: PolicyValidationErrorItem[];
};

export type AdminPolicyPreviewResponse = {
  current_version: string;
  current_revision: string;
  requested_version: string;
  valid: boolean;
  snapshot_fingerprint: string | null;
  affected_open_cases: number;
  routing_changes: number;
  deadline_changes: number;
  follow_ups_required: number;
  review_changes: number;
  errors: PolicyValidationErrorItem[];
};

export type AdminPolicyActivateResponse = {
  activated: boolean;
  idempotent_replay: boolean;
  previous_version: string;
  active_version: string;
  policy_revision: string;
  snapshot_fingerprint: string;
  activated_at: string;
  affected_open_cases: number;
  routing_changes: number;
  deadline_changes: number;
  follow_ups_required: number;
  review_changes: number;
};

export function extractAdminApiError(error: unknown): {
  status: number | null;
  code: string | null;
  message: string;
} {
  if (axios.isAxiosError(error)) {
    const status = error.response?.status ?? null;
    const envelope = error.response?.data as
      | { error?: { code?: string; message?: string }; detail?: string }
      | undefined;
    const code = envelope?.error?.code ?? null;
    const serverMsg = envelope?.error?.message ?? (typeof envelope?.detail === "string" ? envelope.detail : null);

    if (status === 401) {
      return {
        status,
        code,
        message: "Your session has expired. Please sign in again.",
      };
    }
    if (status === 403) {
      return {
        status,
        code,
        message: serverMsg || "Access denied. Active ADMIN authorization is required.",
      };
    }
    if (status === 404) {
      return {
        status,
        code,
        message: serverMsg || "The requested record could not be found.",
      };
    }
    if (status === 409) {
      return {
        status,
        code,
        message: serverMsg || "This record was changed by another action or conflicts with existing state. Please refresh and retry.",
      };
    }
    if (status === 422) {
      return {
        status,
        code,
        message: serverMsg || "Some submitted fields are invalid. Please review and retry.",
      };
    }
    if (status === 429) {
      return {
        status,
        code,
        message: "Too many requests. Please wait a moment and try again.",
      };
    }
    if (status === 503) {
      return {
        status,
        code,
        message: "The backend service is temporarily unavailable. Please retry shortly.",
      };
    }
    if (!error.response) {
      return {
        status: null,
        code: "NETWORK_ERROR",
        message: "Unable to reach the backend server. Check your connection and try again.",
      };
    }
    return {
      status,
      code,
      message: serverMsg || "An unexpected error occurred.",
    };
  }
  return {
    status: null,
    code: null,
    message: error instanceof Error ? error.message : "An unexpected error occurred.",
  };
}

export const adminApi = {
  getDashboard: () =>
    api.get<AdminDashboardResponse>("/admin/dashboard").then((r) => r.data),

  listStaff: (params?: {
    page?: number;
    page_size?: number;
    search?: string;
    department_id?: string;
    role?: string;
    is_active?: boolean;
  }) =>
    api.get<AdminStaffListResponse>("/admin/staff", { params }).then((r) => r.data),

  getStaffDetail: (userId: string) =>
    api.get<AdminStaffDetailResponse>(`/admin/staff/${encodeURIComponent(userId)}`).then((r) => r.data),

  getStaffWorkload: (userId: string) =>
    api.get<AdminStaffWorkloadResponse>(`/admin/staff/${encodeURIComponent(userId)}/workload`).then((r) => r.data),

  createMembership: (
    userId: string,
    payload: {
      department_id: string;
      department_role: DepartmentRole;
      is_active: boolean;
      reason: string;
    },
  ) =>
    api
      .post<AdminStaffSummaryItem>(`/admin/staff/${encodeURIComponent(userId)}/memberships`, payload)
      .then((r) => r.data),

  updateMembership: (
    userId: string,
    membershipId: string,
    payload: {
      department_id?: string;
      department_role?: DepartmentRole;
      is_active?: boolean;
      reason: string;
    },
  ) =>
    api
      .patch<AdminStaffSummaryItem>(
        `/admin/staff/${encodeURIComponent(userId)}/memberships/${encodeURIComponent(membershipId)}`,
        payload,
      )
      .then((r) => r.data),

  updateStaffStatus: (
    userId: string,
    payload: { is_active: boolean; reason: string },
  ) =>
    api
      .patch<AdminStaffSummaryItem>(`/admin/staff/${encodeURIComponent(userId)}/status`, payload)
      .then((r) => r.data),

  listDepartments: () =>
    api
      .get<{ items: AdminDepartmentPerformanceItem[] }>("/admin/departments")
      .then((r) => r.data.items),

  getDepartmentPerformance: (departmentId: string) =>
    api
      .get<AdminDepartmentPerformanceItem>(
        `/admin/departments/${encodeURIComponent(departmentId)}/performance`,
      )
      .then((r) => r.data),

  listGrievances: (params?: {
    page?: number;
    page_size?: number;
    search?: string;
    department_id?: string;
    taluka_name?: string;
    priority?: string;
    status?: string;
    assigned_officer_id?: string;
    sla_state?: string;
    escalated?: boolean;
    human_review_required?: boolean;
    date_from?: string;
    date_to?: string;
  }) =>
    api.get<AdminGrievanceListResponse>("/admin/grievances", { params }).then((r) => r.data),

  getGrievanceDetail: (grievanceId: string) =>
    api
      .get<AdminGrievanceDetailResponse>(`/admin/grievances/${encodeURIComponent(grievanceId)}`)
      .then((r) => r.data),

  assignGrievance: (
    grievanceId: string,
    payload: {
      officer_membership_id: string;
      assignment_reason: string;
      expected_version: number;
    },
  ) =>
    api
      .post<AdminAssignmentActionResponse>(
        `/admin/grievances/${encodeURIComponent(grievanceId)}/assign`,
        payload,
      )
      .then((r) => r.data),

  reassignGrievance: (
    grievanceId: string,
    payload: {
      officer_membership_id: string;
      reason: string;
      expected_version: number;
    },
  ) =>
    api
      .post<AdminAssignmentActionResponse>(
        `/admin/grievances/${encodeURIComponent(grievanceId)}/reassign`,
        payload,
      )
      .then((r) => r.data),

  getAssignmentsOverview: () =>
    api
      .get<AdminAssignmentsOverviewResponse>("/admin/assignments/overview")
      .then((r) => r.data),

  listEscalations: (params?: { page?: number; page_size?: number }) =>
    api
      .get<AdminEscalationListResponse>("/admin/escalations", { params })
      .then((r) => r.data),

  listTasks: (params?: { page?: number; page_size?: number }) =>
    api.get<AdminTaskListResponse>("/admin/tasks", { params }).then((r) => r.data),

  createDepartmentTask: (grievanceId: string, payload: DepartmentTaskCreatePayload) =>
    api
      .post<DepartmentTaskActionResponse>(
        `/staff/grievances/${encodeURIComponent(grievanceId)}/tasks`,
        payload,
      )
      .then((r) => r.data),

  completeDepartmentTask: (taskId: string, completionSummary: string) =>
    api
      .post<TaskCompleteActionResponse>(
        `/staff/tasks/${encodeURIComponent(taskId)}/complete`,
        { completion_summary: completionSummary },
      )
      .then((r) => r.data),

  transferDepartmentTask: (
    taskId: string,
    payload: { to_department_id: string; new_owner_user_id: string; reason: string },
  ) =>
    api
      .post<TaskTransferActionResponse>(
        `/staff/tasks/${encodeURIComponent(taskId)}/transfer`,
        payload,
      )
      .then((r) => r.data),

  getTaskTransferHistory: (taskId: string) =>
    api
      .get<{ items: TaskTransferHistoryItem[] }>(
        `/staff/tasks/${encodeURIComponent(taskId)}/transfers`,
      )
      .then((r) => r.data.items),

  listFollowups: (params?: { page?: number; page_size?: number }) =>
    api
      .get<AdminFollowupListResponse>("/admin/followups", { params })
      .then((r) => r.data),

  listEvidence: (params?: { page?: number; page_size?: number }) =>
    api
      .get<AdminEvidenceListResponse>("/admin/evidence", { params })
      .then((r) => r.data),

  getHotspots: (params?: {
    taluka_name?: string;
    category_id?: string;
    episode_window_days?: number;
    recurrence_gap_days?: number;
    min_hotspot_episodes?: number;
    include_history?: boolean;
    limit?: number;
  }) =>
    api
      .get<HotspotAnalysisResponse>("/admin/hotspots", { params })
      .then((r) => r.data),

  getAIMonitoring: () =>
    api.get<AdminAIMonitoringResponse>("/admin/ai-monitoring").then((r) => r.data),

  getAnalytics: () =>
    api.get<AdminAnalyticsResponse>("/admin/analytics").then((r) => r.data),

  listAuditLogs: (params?: {
    page?: number;
    page_size?: number;
    action?: string;
    target_entity_type?: string;
  }) =>
    api.get<AdminAuditLogListResponse>("/admin/audit-logs", { params }).then((r) => r.data),

  listNotifications: (params?: { page?: number; page_size?: number }) =>
    api
      .get<AdminNotificationListResponse>("/admin/notifications", { params })
      .then((r) => r.data),

  getPolicyHistory: (limit = 50) =>
    api
      .get<AdminPolicyHistoryResponse>("/admin/policies/history", { params: { limit } })
      .then((r) => r.data),

  validatePolicy: (formData: FormData) =>
    api
      .post<AdminPolicyValidationResponse>("/admin/policies/validate", formData, {
        headers: { "Content-Type": undefined },
      })
      .then((r) => r.data),

  previewPolicy: (formData: FormData) =>
    api
      .post<AdminPolicyPreviewResponse>("/admin/policies/preview", formData, {
        headers: { "Content-Type": undefined },
      })
      .then((r) => r.data),

  activatePolicy: (formData: FormData) =>
    api
      .post<AdminPolicyActivateResponse>("/admin/policies/activate", formData, {
        headers: { "Content-Type": undefined },
      })
      .then((r) => r.data),

  updateMyProfile: (payload: {
    display_name?: string;
    preferred_language?: "mr" | "hi" | "en";
    taluka_name?: string;
  }) => api.patch("/profiles/me", payload).then((r) => r.data),
};
