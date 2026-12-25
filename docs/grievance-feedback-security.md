# Phase 5C — Citizen Accountability & Feedback Security Model

## 1. Ownership & Actor Authorization

- Only an authenticated, active `CITIZEN` (`platform_role = 'CITIZEN'`, `is_active = true`) owning `app.grievances.citizen_id == current_user.user_id` may invoke `/confirm-resolution`, `/dispute`, `/reopen`, or `GET /feedback`.
- Staff (`OFFICER`, `SUPERVISOR`) and `ADMIN` callers are denied citizen accountability endpoints (`403`), enforced both at the FastAPI dependency layer (`require_citizen`) and inside `GrievanceFeedbackService` + `AuthorizationService`.
- Ownership and `is_active` status are re-checked under `FOR UPDATE` locks on `app.grievances` and `app.profiles` **before** honoring idempotent replays (`GrievanceFeedbackRequest`), ensuring deactivated or non-owning callers cannot replay prior responses.

## 2. Privacy & Sensitive Case Isolation

- **Citizen views** (`CitizenGrievanceFeedbackHistoryResponse`) never expose `internal_resolution_notes`, staff `membership_id`s, or assignee identities.
- **Sensitive cases** (`is_sensitive = true` or `hide_citizen_identity = true`):
  - The owning citizen retains explicit post-resolution rights (`CONFIRM_RESOLUTION`, `DISPUTE_RESOLUTION`, `REOPEN_CLOSED_GRIEVANCE` — sensitive grievances are **never** auto-closed or hidden from their owner).
  - Staff detail and workflow history views (`StaffGrievanceDetail`, `StaffGrievanceWorkflowHistoryResponse`) strictly redact `latest_reopening.reason` (`None`) whenever `is_sensitive` is `True` or when viewed by a peer `OFFICER` who is neither a department `SUPERVISOR`, current active assignee, nor the resolution author (`content_redacted = True`).
  - Reopened sensitive cases return to supervisor visibility (`ASSIGN` allowed from `REOPENED`), while `START_WORK` and `RESOLVE` remain strictly blocked (`403 SENSITIVE_WORKFLOW_RESTRICTED`) for sensitive cases.

## 3. PostgreSQL Defense-in-Depth (`008_grievance_feedback.sql`)

- **Row-Level Security & Privileges**: All three new tables enable `ROW LEVEL SECURITY` with zero client policies and explicit `REVOKE ALL` on tables, columns, and trigger functions from `PUBLIC`, `anon`, and `authenticated`.
- **SECURITY INVOKER Functions**: All four trigger functions use `SECURITY INVOKER SET search_path = ''` with schema-qualified references (`app.*`, `pg_catalog.*`).
- **Immutability & Anti-Tamper**:
  - `grievance_feedback`, `grievance_reopenings`, and `grievance_feedback_requests` reject `UPDATE` and `DELETE` via `BEFORE UPDATE OR DELETE` triggers.
  - Cross-table consistency triggers enforce matching `grievance_id`, `resolution_cycle`, `citizen_id`, and `previous_status`/`resulting_status` across `app.grievances`, `app.grievance_resolutions`, `app.grievance_feedback`, and `app.grievance_reopenings`.
  - SLA immutability (`sla_due_at = submitted_at + sla_days * 24h`) and parent `grievances` update invariants remain enforced in PostgreSQL triggers from `006` and `008`.
- **Sanitized Telemetry**: Neither Pydantic `repr`, Python exception diagnostics, nor PostgreSQL triggers leak `dispute_reason`, `reopen_reason`, `confirmation_comment`, tokens, or DSNs.
