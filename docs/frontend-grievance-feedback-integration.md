# Phase 5C — Frontend Integration Guide (Citizen Accountability & Reopened Queue)

## Citizen Portal Flows

1. **Discovering Available Actions (`GET /api/v1/grievances/{id}` or `/track/{tracking_number}`)**
   - Inspect `available_actions`:
     - `["CONFIRM_RESOLUTION", "DISPUTE_RESOLUTION"]` when `status === "RESOLVED"` and `has_pending_resolution_review === true`.
     - `["REOPEN_CLOSED_GRIEVANCE"]` when `status === "CLOSED"` and `latest_resolution_cycle != null`.
     - `[]` for all other statuses (`SUBMITTED`, `ASSIGNED`, `IN_PROGRESS`, `REOPENED`).
   - Also inspect `reopening_count`, `latest_resolution_cycle`, and `latest_feedback_decision`.

2. **Reading Cycle History (`GET /api/v1/grievances/{id}/feedback?page=1&page_size=20`)**
   - Fetch the latest `resolution_id` from `cycles[cycles.length - 1].resolution_id` (or navigate to the last page using `total_pages`).
   - Display each cycle's `resolution_cycle`, `public_resolution_summary`, `resolved_at`, `resolved_within_sla`, optional `feedback` decision (`CONFIRM` / `DISPUTE`), and optional `reopening` (`RESOLUTION_DISPUTE` / `CLOSED_GRIEVANCE_REOPEN`).

3. **Confirming Resolution (`POST /api/v1/grievances/{id}/confirm-resolution`)**
   - Generate a fresh UUID per user submit attempt for `Idempotency-Key` (reuse the same key only on retry of the exact same payload).
   - Send `{ resolution_id, expected_version, rating, comment }` (`rating` optional integer `1..5`; `comment` optional trimmed string `<= 1000` chars).
   - Handle `409` (`VERSION_CONFLICT`, `RESOLUTION_MISMATCH`, `INVALID_STATUS_TRANSITION`) by refreshing grievance detail and history.

4. **Disputing Resolution (`POST /api/v1/grievances/{id}/dispute`)**
   - Require `reason` of `10..2000` trimmed characters.
   - Immediately transitions grievance to `REOPENED` so the department supervisor can re-assign it.

5. **Reopening a Closed Grievance (`POST /api/v1/grievances/{id}/reopen`)**
   - Only offered when `available_actions.includes("REOPEN_CLOSED_GRIEVANCE")`.
   - Send `{ resolution_id, expected_version, reason }` (`10..2000` trimmed chars).
   - Previous `CONFIRM` decision remains visible on that cycle's `feedback` entry alongside its `reopening` entry.

## Staff & Supervisor Portal Updates

- **Department Workload (`GET /api/v1/departments/{department_id}/workload`)**: renders `reopened_count` alongside `submitted_count` and `closed_count`.
- **Supervisor Queue (`GET /api/v1/staff/grievances?status=REOPENED`) & Assignment**: supervisors assign `REOPENED` cases via `POST /api/v1/staff/grievances/{grievance_id}/assign` using current `version`.
- **Staff Detail (`GET /api/v1/staff/grievances/{id}`) & Workflow (`GET /api/v1/staff/grievances/{id}/workflow`)**: displays `reopening_count` and `latest_reopening`; respect `content_redacted` / `latest_reopening.reason === null` gracefully on confidential or peer-restricted views.
