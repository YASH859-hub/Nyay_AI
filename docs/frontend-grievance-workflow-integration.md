# Frontend Integration Guide — Phase 5B Workflow

This guide summarizes how the citizen and staff portals consume Phase 5B endpoints cleanly.

## Required Request Headers & Idempotent Replay Handling

- Include `Authorization: Bearer <access_token>` on all endpoints.
- Generate a fresh UUID v4 `Idempotency-Key` header per user action on `POST .../assign`, `.../reassign`, `.../start`, and `.../resolve`. Reuse the exact same `Idempotency-Key` and body only when retrying an interrupted network call.
- Pass `expected_version` from the latest `StaffGrievanceDetail` response on every mutation. Handle `409 GRIEVANCE_VERSION_CONFLICT` by refreshing the grievance detail before prompting again.
- **Handling `{"idempotent_replay": true}`**: Replay responses return the original action's historical state (with `"allowed_actions": []` and original assignment lifecycle fields) as an acknowledgement that the original request already completed. The frontend **must not overwrite a newer in-memory grievance state with an older replay response**; instead, acknowledge success to the user and refresh `GET /api/v1/staff/grievances/{grievance_id}` before rendering current status or enabling subsequent workflow buttons. Note that `officer_display_name` / `assigned_by_display_name` reflect current `app.profiles` names rather than historical name snapshots.

## Server-Driven Action Rendering (`allowed_actions` & `workflow_restricted`)

Render action buttons exclusively from `allowed_actions` on `StaffGrievanceDetail` or `StaffGrievanceWorkflowHistoryResponse`:
- If `workflow_restricted` is `true`, display `workflow_restriction_reason` and do not render `Start Work` or `Resolve` controls.
- For `SUPERVISOR`: render **Assign Officer** (`ASSIGN`) from `GET /api/v1/departments/{department_id}/officers` when `SUBMITTED`, or **Reassign** (`REASSIGN`) when `ASSIGNED` or `IN_PROGRESS`.
  - **Mandatory Reassignment Reason**: `POST .../reassign` requires a `reason` between `10` and `500` trimmed characters (supports English, Marathi, and Hindi). Reassignment preserves `IN_PROGRESS` work status and active SLA deadline and does not alter the citizen timeline.
- For assigned `OFFICER`: render **Start Work** (`START_WORK`) when `ASSIGNED`, and **Resolve** (`RESOLVE`, requiring `public_resolution_summary` >= 20 trimmed chars) when `IN_PROGRESS`.

## Role-Scoped Staff Confidentiality & Officer Queue

- Unassigned or former officers (`DEPARTMENT_PEER`) viewing `/staff/grievances/{id}` or `/workflow` receive redacted responses (`active_assignment: null`, `internal_resolution_notes: null`, `assignment_history: []`, `audit_trail: []`) while seeing public resolution status if resolved.
- Currently assigned officers do not receive confidential supervisor reassignment `internal_reason` or another officer's `internal_resolution_notes`.
- Officer dashboards should call `GET /api/v1/staff/grievances/assigned-to-me` (ordered by `sla_due_at ASC`).
- Citizen detail (`GET /api/v1/grievances/{id}`) and tracking (`GET /api/v1/grievances/track/{tracking_number}`) render `resolution.public_resolution_summary`, `resolution.resolved_at`, and `resolution.resolved_within_sla` when non-null.
