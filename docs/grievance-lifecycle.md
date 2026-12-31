# Grievance Lifecycle, Routing, SLA & Migration Contract (Phase 5A)

## Lifecycle Statuses & Phase 5B/5C Boundaries

Operational grievances stored in `app.grievances` use the lifecycle vocabulary:

`SUBMITTED` → `ASSIGNED` → `IN_PROGRESS` → `RESOLVED` → `CLOSED` (with `REOPENED` returning to `ASSIGNED` / `IN_PROGRESS` in Phase 5B/5C).

In Phase 5A:
- New submissions enter at `SUBMITTED` (server-controlled; client-supplied status returns `422`).
- Exactly one append-only `SUBMITTED` event (`event_sequence = 1`, `actor_type = 'CITIZEN'`, `citizen_visible = true`) is persisted atomically in the same transaction.
- `status`, `department_id` (department transfer), `priority`, `version`, and `updated_at` remain updatable for controlled Phase 5B/5C workflows; original content, privacy snapshot, and original SLA deadline remain immutable.
- Future SLA extensions (Phase 5B/5C) should use additive columns (`effective_sla_due_at`, `sla_extension_reason`, authorized actor, and append-only audit event) while preserving `sla_days` and `sla_due_at`.

## Tracking Numbers

- Format: `NYAY-{YYYY}-{12_UPPER_ALNUM}` (`^NYAY-[0-9]{4}-[A-Z0-9]{12}$`).
- `{YYYY}` uses `submitted_at` converted to `Asia/Kolkata`.
- Generated server-side with `secrets.choice` over `23456789ABCDEFGHJKLMNPQRSTUVWXYZ`; immutable after creation.

## Exact SLA Semantics

- Fixed elapsed calendar-day rule: `sla_due_at = submitted_at + (sla_days * interval '24 hours')` in UTC (`TIMESTAMPTZ`), independent of PostgreSQL session `TimeZone` or DST transitions, with `pg_catalog.isfinite(submitted_at)` and `pg_catalog.isfinite(sla_due_at)` enforced by `grievances_sla_due_exact_check`.
- Python (`compute_sla_due_at`) adds `timedelta(hours=24 * sla_days)` to the exact authoritative `submitted_at` timestamp persisted on the row.
- Resolved/closed grievances (`RESOLVED`, `CLOSED`) report `is_overdue = false`, `remaining_seconds = 0`.
- Active grievances report `is_overdue = (now > sla_due_at)` (`now == sla_due_at` has `is_overdue = false`, `remaining_seconds = 0`).

In Phase 5B:
- Department `SUPERVISOR` members assign `SUBMITTED` grievances (`ASSIGN` → `ASSIGNED`) and reassign `ASSIGNED` / `IN_PROGRESS` grievances (`REASSIGN` → `ASSIGNED`) to an active `OFFICER` in the exact same department, tracked atomically in `app.grievance_assignments` and `app.grievance_workflow_audit`.
- Assigned `OFFICER` members start work (`START_WORK`: `ASSIGNED` → `IN_PROGRESS`) and formally resolve (`RESOLVE`: `IN_PROGRESS` → `RESOLVED`) via `app.grievance_resolutions`.
- Sensitive and identity-hiding grievances remain content-redacted across all staff projections (`content_redacted = true`) and fail closed (`403 SENSITIVE_WORKFLOW_RESTRICTED` + database resolution trigger) on `START_WORK` and `RESOLVE`.

In Phase 5C:
- Owning active `CITIZEN` confirms (`RESOLVED` → `CLOSED` via `CONFIRM_RESOLUTION`), disputes (`RESOLVED` → `REOPENED` via `DISPUTE_RESOLUTION`), or reopens a previously confirmed grievance (`CLOSED` → `REOPENED` via `REOPEN_CLOSED_GRIEVANCE`), backed by `app.grievance_feedback`, `app.grievance_reopenings`, and `app.grievance_feedback_requests`.
- Reopened grievances (`REOPENED`) return to department supervisor queues (`POST /api/v1/staff/grievances/{grievance_id}/assign` accepts both `SUBMITTED` and `REOPENED`) and create a new `resolution_cycle` upon subsequent officer resolution while preserving original `tracking_number`, `submitted_at`, `sla_days`, `sla_due_at`, and historical resolution/feedback records.

## Migration 006, Migration 007 & Migration 008 Contract & Schema Drift Detection

- `scripts/sql/migrations/006_grievance_foundation.sql`, `007_grievance_workflow.sql`, and `008_grievance_feedback.sql` execute transactionally (`lock_timeout = '10s'`, `statement_timeout = '120s'`) and support idempotent reapplication on a valid schema while failing closed on any schema drift:
  - Exact column types, lengths (`varchar(200)`, `varchar(500)`), nullability, and defaults.
  - Primary keys (`conkey`), foreign keys (`conkey`, `confkey`, `ON DELETE RESTRICT`), and unique constraints (`tracking_number`, `(citizen_id, idempotency_key)`, `(grievance_id, event_sequence)`).
  - Semantic check constraints (rejecting `CHECK (true)`, `OR TRUE`, extra enums, or weak SLA deadlines).
  - Exact B-tree index definitions (`indkey`, `ASC`/`DESC` `indoption`, partial `indpred`, `indisvalid AND indisready`).
  - Trigger contracts and `SECURITY INVOKER` + `search_path = ''` function contracts.
