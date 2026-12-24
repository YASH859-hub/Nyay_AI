# Frontend Integration Guide — Phase 5B Workflow

This guide summarizes how the citizen and staff portals consume Phase 5B endpoints cleanly.

## Required Request Headers

- Include `Authorization: Bearer <access_token>` on all endpoints.
- Generate a fresh UUID v4 `Idempotency-Key` header per user action on `POST .../assign`, `.../reassign`, `.../start`, and `.../resolve`. Reuse the exact same `Idempotency-Key` and body only when retrying an interrupted network call.
- Pass `expected_version` from the latest `StaffGrievanceDetail` response on every mutation. Handle `409 GRIEVANCE_VERSION_CONFLICT` by refreshing the grievance detail before prompting again.

## Server-Driven Action Rendering (`allowed_actions` & `workflow_restricted`)

Render action buttons exclusively from `allowed_actions` on `StaffGrievanceDetail` or `StaffGrievanceWorkflowHistoryResponse`:
- If `workflow_restricted` is `true`, display `workflow_restriction_reason` and do not render `Start Work` or `Resolve` controls.
- For `SUPERVISOR`: render **Assign Officer** (`ASSIGN`) from `GET /api/v1/departments/{department_id}/officers` when `SUBMITTED`, or **Reassign** (`REASSIGN`) when `ASSIGNED`/`IN_PROGRESS`.
- For assigned `OFFICER`: render **Start Work** (`START_WORK`) when `ASSIGNED`, and **Resolve** (`RESOLVE`, requiring `public_resolution_summary` >= 20 trimmed chars) when `IN_PROGRESS`.

## Officer Workload Queue & Citizen Resolution Display

- Officer dashboards should call `GET /api/v1/staff/grievances/assigned-to-me` (ordered by `sla_due_at ASC`).
- Citizen detail (`GET /api/v1/grievances/{id}`) and tracking (`GET /api/v1/grievances/track/{tracking_number}`) render `resolution.public_resolution_summary`, `resolution.resolved_at`, and `resolution.resolved_within_sla` when non-null.
