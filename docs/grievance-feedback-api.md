# Phase 5C — Citizen Accountability & Feedback API Reference

All Phase 5C endpoints require `Authorization: Bearer <supabase_access_token>` for an active `CITIZEN` owning the target grievance (`Private, no-store` cache headers on all responses). All three `POST` mutation endpoints require an `Idempotency-Key` UUID header and reject `?detail=` queries.

## Endpoints

### 1. `POST /api/v1/grievances/{grievance_id}/confirm-resolution`
- **Operation ID**: `confirmGrievanceResolution`
- **Allowed Grievance State**: `RESOLVED` (must have a matching latest `GrievanceResolution`, zero prior feedback on that `resolution_id`)
- **Transition**: `RESOLVED -> CLOSED`
- **Request Body (`GrievanceConfirmResolutionRequest`, `extra="forbid"`)**:
  ```json
  {
    "resolution_id": "UUID",
    "expected_version": 4,
    "rating": 5,
    "comment": "Issue resolved satisfactorily."
  }
  ```
  - `rating` (optional): strict integer `1..5` (rejects booleans, floats, strings).
  - `comment` (optional): trimmed string, `<= 1000` chars; whitespace-only normalizes to `null`.
- **Response (`200 OK`, `CitizenFeedbackActionResponse`)**:
  Includes `grievance_id`, `tracking_number`, `resolution_id`, `resolution_cycle`, `action` (`"CONFIRM_RESOLUTION"`), `previous_status`, `status` (`"CLOSED"`), `version`, `feedback_id`, `reopening_id` (`null`), `decided_at`, `idempotent_replay`. Replays set HTTP header `Idempotency-Replayed: true`.

### 2. `POST /api/v1/grievances/{grievance_id}/dispute`
- **Operation ID**: `disputeGrievanceResolution`
- **Allowed Grievance State**: `RESOLVED` (including sensitive grievances owned by the citizen; no auto-closure)
- **Transition**: `RESOLVED -> REOPENED`
- **Request Body (`GrievanceDisputeResolutionRequest`, `extra="forbid"`)**:
  ```json
  {
    "resolution_id": "UUID",
    "expected_version": 4,
    "reason": "Problem persists after repair visit; open drain remains."
  }
  ```
  - `reason` (required): trimmed string `10..2000` chars without disallowed control characters.
- **Response (`200 OK`, `CitizenFeedbackActionResponse`)**:
  `action = "DISPUTE_RESOLUTION"`, `status = "REOPENED"`, `reopening_id` populated.

### 3. `POST /api/v1/grievances/{grievance_id}/reopen`
- **Operation ID**: `reopenClosedGrievance`
- **Allowed Grievance State**: `CLOSED` (with prior `CONFIRM` decision on the referenced latest `resolution_id`)
- **Transition**: `CLOSED -> REOPENED`
- **Request Body (`GrievanceReopenRequest`, `extra="forbid"`)**:
  Same strict fields as `/dispute` (`resolution_id`, `expected_version`, mandatory `reason` `10..2000` chars).
- **Response (`200 OK`, `CitizenFeedbackActionResponse`)**:
  `action = "REOPEN_CLOSED_GRIEVANCE"`, `previous_status = "CLOSED"`, `status = "REOPENED"`, `feedback_id` points to the preserved `CONFIRM` record, `reopening_id` points to the new `GrievanceReopening`.

### 4. `GET /api/v1/grievances/{grievance_id}/feedback`
- **Operation ID**: `getMyGrievanceFeedbackHistory`
- **Query Params**: `page` (`>= 1`), `page_size` (`1..100`) — unknown query keys rejected with `422`.
- **Response (`200 OK`, `CitizenGrievanceFeedbackHistoryResponse`)**:
  Returns grievance-level metadata (`available_actions`, `latest_resolution_cycle`, `reopening_count`, `has_pending_resolution_review`, `latest_feedback_decision`) computed independently of page boundaries (always accurate even on empty or out-of-range pages and consistent with `/api/v1/grievances/{grievance_id}`), alongside page metadata and bounded `cycles[]` (`CitizenResolutionCycleItem` with `resolved_within_sla`, `feedback`, and `reopening`; never exposes `internal_resolution_notes` or staff/peer private IDs).

Note on Idempotent Replays:
- Valid historical replays remain replayable across subsequent lifecycle transitions (e.g., after later reopening or resolution cycles). If stored outcome rows are missing or inconsistent (including a `DISPUTE_RESOLUTION` request missing its `RESOLUTION_DISPUTE` reopening), the service fails closed with sanitized `ServiceDataIntegrityError` instead of returning `reopening_id = null`.

## Updated Phase 5A / 5B Contracts

- `CitizenGrievanceDetail` (`GET /api/v1/grievances/{id}` & `/track/{tracking_number}`): adds `available_actions`, `latest_resolution_cycle`, `reopening_count`, `has_pending_resolution_review`, `latest_feedback_decision`.
- `POST /api/v1/staff/grievances/{id}/assign`: now accepts both `SUBMITTED` and `REOPENED` statuses; idempotent replay preserves original `previous_status` (`SUBMITTED` vs `REOPENED`) from immutable workflow audit.
- `DepartmentWorkloadSummary`: adds `reopened_count` and `closed_count`.
- `StaffGrievanceDetail` & `StaffGrievanceWorkflowHistoryResponse`: add `reopening_count` and `latest_reopening` (`StaffReopeningSummary`, with `reason` redacted to `null` for sensitive cases or peer officers lacking authorization).

## Error Codes (`backend/app/api/exception_handlers.py`)

| Condition | HTTP Status | Error Code |
| --- | --- | --- |
| Missing/invalid token or unowned/staff caller | `401` / `403` / `404` | Auth errors / `GRIEVANCE_NOT_FOUND` |
| Version mismatch (`expected_version != current.version`) | `409` | `VERSION_CONFLICT` |
| Wrong status (`SUBMITTED`/`ASSIGNED`/`IN_PROGRESS` or already `CLOSED`/`REOPENED`) | `409` | `INVALID_STATUS_TRANSITION` / `GRIEVANCE_ALREADY_REOPENED` |
| Stale `resolution_id` or grievance has no active resolution | `409` | `RESOLUTION_MISMATCH` / `RESOLUTION_NOT_AVAILABLE` |
| Conflicting duplicate feedback / idempotency payload mismatch | `409` | `DUPLICATE_FEEDBACK_DECISION` / `IDEMPOTENCY_CONFLICT` |
