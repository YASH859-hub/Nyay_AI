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
  - **Body**: `{"officer_membership_id": UUID, "expected_version": int >= 1, "assignment_reason": str?}`.
  - **Errors**: `409 OFFICER_NOT_ELIGIBLE`, `409 GRIEVANCE_VERSION_CONFLICT`, `409 ASSIGNMENT_CONFLICT`, `409 INVALID_STATUS_TRANSITION`, `409 IDEMPOTENCY_CONFLICT`.

- **`POST /api/v1/staff/grievances/{grievance_id}/reassign`** (`reassignStaffGrievance`)
  - **Access**: Active department `SUPERVISOR` in the grievance's department.
  - **Body**: `{"officer_membership_id": UUID, "expected_version": int >= 1, "reason": str?}`.
  - **Behavior**: Ends previous active assignment, creates new active assignment, resets status to `ASSIGNED`, increments `version`. Rejects reassigning to the same active officer (`409 ASSIGNMENT_CONFLICT`) or unassigned grievance (`409 ASSIGNMENT_REQUIRED`).

- **`POST /api/v1/staff/grievances/{grievance_id}/start`** (`startStaffGrievanceWork`)
  - **Access**: Currently assigned active `OFFICER` for the grievance.
  - **Body**: `{"expected_version": int >= 1}`.
  - **Sensitive Protection**: Fails closed with `403 SENSITIVE_WORKFLOW_RESTRICTED` if `is_sensitive` or `identity_hiding` applies (including current category policy flags).

- **`POST /api/v1/staff/grievances/{grievance_id}/resolve`** (`resolveStaffGrievance`)
  - **Access**: Currently assigned active `OFFICER` for the grievance while status is `IN_PROGRESS`.
  - **Body**: `{"expected_version": int >= 1, "public_resolution_summary": str (20..2000), "internal_resolution_notes": str? (<=2000)}`.
  - **Sensitive Protection**: Fails closed with `403 SENSITIVE_WORKFLOW_RESTRICTED`.

- **`GET /api/v1/staff/grievances/{grievance_id}/workflow`** (`getStaffGrievanceWorkflowHistory`)
  - **Access**: Active `STAFF` (`OFFICER` or `SUPERVISOR`) in the grievance's department (`404` otherwise).
  - **Response**: `StaffGrievanceWorkflowHistoryResponse` with `assignment_history`, `resolution`, `audit_trail`, `active_assignment`, `allowed_actions`, and `workflow_restricted`.

## Enriched Citizen & Staff Detail Projections

- `GET /api/v1/grievances/{grievance_id}` and `GET /api/v1/grievances/track/{tracking_number}` include optional `resolution` (`CitizenPublicResolution`: `resolution_id`, `resolution_cycle`, `public_resolution_summary`, `resolved_at`, `resolved_within_sla`) without any internal notes or staff identifiers.
- `GET /api/v1/staff/grievances` includes `active_assignment` and `is_assigned`.
- `GET /api/v1/staff/grievances/{grievance_id}` includes `active_assignment`, `is_assigned`, `resolution`, `allowed_actions`, `workflow_restricted`, and `workflow_restriction_reason`.
