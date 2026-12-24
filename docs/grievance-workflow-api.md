# Phase 5B — Grievance Workflow API Reference

All Phase 5B endpoints require `Authorization: Bearer <Supabase ES256 JWT>` and set `Cache-Control: no-store`. Write endpoints require `Idempotency-Key: <UUID>` and reject unexpected query parameters or JSON fields with `422 VALIDATION_ERROR`.

## Department Supervisor Endpoints

- **`GET /api/v1/departments/{department_id}/officers`** (`listDepartmentOfficers`)
  - **Access**: Active `STAFF` with active `SUPERVISOR` membership in `{department_id}` (revalidated from PostgreSQL). Returns `403` for citizens, admins, officers, and supervisors of other departments.
  - **Response**: `EligibleOfficerListResponse` listing active `OFFICER`s in the department with live `active_assigned_count`, `active_in_progress_count`, `active_overdue_count`, and `total_active_count`.

- **`GET /api/v1/departments/{department_id}/workload`** (`getDepartmentWorkload`)
  - **Access**: Active `STAFF` with active `SUPERVISOR` membership in `{department_id}`.
  - **Response**: `DepartmentWorkloadSummary` with open/resolved status counts, overdue count, due-within-24-hours count, sensitive open count, and active officer count.

## Officer Queue Endpoint

- **`GET /api/v1/staff/grievances/assigned-to-me`** (`listMyAssignedGrievances`)
  - **Access**: Active `STAFF` holding at least one active `OFFICER` membership.
  - **Filters**: `department_id`, `status`, `category_id`, `priority`, `overdue`, `page`, `page_size`.
  - **Privacy**: Preserves conservative masking (`title: null`, `content_redacted: true`) on sensitive or identity-hiding grievances.

## Workflow Mutation & History Endpoints

- **`POST /api/v1/staff/grievances/{grievance_id}/assign`** (`assignStaffGrievance`)
  - **Access**: Active department `SUPERVISOR` in the grievance's department (`404` for cross-department/missing grievances, `403` for non-supervisors).
  - **Body**: `{"officer_membership_id": UUID, "expected_version": int >= 1, "assignment_reason": str? (<=500)}`.
  - **Errors**: `409 OFFICER_NOT_ELIGIBLE`, `409 GRIEVANCE_VERSION_CONFLICT`, `409 ASSIGNMENT_CONFLICT`, `409 INVALID_STATUS_TRANSITION`, `409 IDEMPOTENCY_CONFLICT`.

- **`POST /api/v1/staff/grievances/{grievance_id}/reassign`** (`reassignStaffGrievance`)
  - **Access**: Active department `SUPERVISOR` in the grievance's department.
  - **Body**: `{"officer_membership_id": UUID, "expected_version": int >= 1, "reason": str (10..500 trimmed chars)}`.
  - **Behavior**: Ends previous active assignment with `end_reason = reason`, creates new active assignment with `assignment_reason = null`, preserves current status (`ASSIGNED` or `IN_PROGRESS`), preserves `sla_due_at`, records an internal audit row without emitting a citizen timeline event, and increments `version`. Rejects missing/short reasons (`422`), reassigning to the same active officer (`409 ASSIGNMENT_CONFLICT`), or unassigned grievances (`409 ASSIGNMENT_REQUIRED`).

- **`POST /api/v1/staff/grievances/{grievance_id}/start`** (`startStaffGrievanceWork`)
  - **Access**: Currently assigned active `OFFICER` for the grievance.
  - **Body**: `{"expected_version": int >= 1}`.
  - **Sensitive Protection**: Fails closed with `403 SENSITIVE_WORKFLOW_RESTRICTED` if `is_sensitive` or `identity_hiding` applies (including current category policy flags).
  - **Replay Protection**: Replaying a previous `START_WORK` key requires currently holding that exact original assignment (`result_reference`); returning to the grievance later under a different assignment (e.g., Officer A -> Officer B -> Officer A), reassignment away, or resolution fails closed with `403 WORKFLOW_ACTION_FORBIDDEN`.

- **`POST /api/v1/staff/grievances/{grievance_id}/resolve`** (`resolveStaffGrievance`)
  - **Access**: Currently assigned active `OFFICER` for the grievance while status is `IN_PROGRESS`.
  - **Body**: `{"expected_version": int >= 1, "public_resolution_summary": str (20..2000), "internal_resolution_notes": str? (<=2000)}`.
  - **Sensitive Protection**: Fails closed with `403 SENSITIVE_WORKFLOW_RESTRICTED`.
  - **Replay Protection**: Preserves `Idempotency-Replayed: true` strictly for the resolution author when sensitivity constraints still allow access, returning the original recorded resolution outcome (`allowed_actions: []`, zero subsequent mutations).

## Consistent Historical Replay Semantics (`Idempotency-Replayed: true`)

- Valid idempotent replays across `ASSIGN`, `REASSIGN`, `START_WORK`, and `RESOLVE` return `HTTP 200`, header `Idempotency-Replayed: true`, and `"idempotent_replay": true`.
- Replays reconstruct the original action's `status`, `version`, `updated_at`, and `active_assignment` (`is_active: true`, `ended_at: null` at the original action time for `ASSIGN`/`REASSIGN`/`START_WORK`; `active_assignment: null` + original `resolution` for `RESOLVE`) without leaking later reassignments, termination timestamps, or subsequent resolution data.
- Replays always return `"allowed_actions": []` as a historical acknowledgement. Frontend callers must refresh `GET /api/v1/staff/grievances/{grievance_id}` before rendering live action buttons or submitting further mutations.
- *Limitation*: Staff `display_name` fields are read from live `app.profiles` rows because historical display-name snapshots are not stored in workflow tables.

- **`GET /api/v1/staff/grievances/{grievance_id}/workflow`** (`getStaffGrievanceWorkflowHistory`)
  - **Access**: Active `STAFF` (`OFFICER` or `SUPERVISOR`) in the grievance's department (`404` otherwise).
  - **Role & Ownership Scoped Projection**:
    - `SUPERVISOR`: full assignment history, internal reasons, and internal resolution notes (redacted when `is_sensitive` or `identity_hiding`).
    - `CURRENT_ASSIGNEE`: current active assignment and own/assign entries; confidential supervisor `internal_reason` / prior `end_reason` and other officers' `internal_resolution_notes` are withheld (`null` / filtered).
    - `RESOLUTION_AUTHOR`: resolved assignment cycle and own `internal_resolution_notes` without supervisor reassignment reasons or prior officers' assignment history.
    - `DEPARTMENT_PEER` (unassigned / former assignee): public `resolution` summary only (`internal_resolution_notes: null`, `active_assignment: null`, `assignment_history: []`, `audit_trail: []`).

## Enriched Citizen & Staff Detail Projections

- `GET /api/v1/grievances/{grievance_id}` and `GET /api/v1/grievances/track/{tracking_number}` include optional `resolution` (`CitizenPublicResolution`: `resolution_id`, `resolution_cycle`, `public_resolution_summary`, `resolved_at`, `resolved_within_sla`) without any internal notes or staff identifiers.
- `GET /api/v1/staff/grievances` includes `active_assignment` and `is_assigned`.
- `GET /api/v1/staff/grievances/{grievance_id}` includes role-scoped `active_assignment`, `is_assigned`, `resolution` (`internal_resolution_notes` stripped for non-supervisors/non-authors), `allowed_actions`, `workflow_restricted`, and `workflow_restriction_reason`.
