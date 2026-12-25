# Phase 5C — Citizen Resolution Accountability, Disputes & Reopening

Phase 5C completes the Nyay Saathi citizen accountability lifecycle on top of Phases 5A (`006_grievance_foundation.sql`) and 5B (`007_grievance_workflow.sql`).

## State Machine

```
SUBMITTED ──▶ ASSIGNED ──▶ IN_PROGRESS ──▶ RESOLVED
                 ▲                            │
                 │            ┌───────────────┴───────────────┐
                 │            ▼                               ▼
                 │        REOPENED                         CLOSED
                 │       (disputed)                      (confirmed)
                 │            ▲                               │
                 └────────────┴───────────reopen──────────────┘
```

- `RESOLVED -> CLOSED`: Explicit confirmation by owning active `CITIZEN` via `POST /api/v1/grievances/{grievance_id}/confirm-resolution`. Records `CONFIRM` in `app.grievance_feedback` and `CLOSED` in `app.grievance_events`. Optional `rating` (`1..5`) and `comment` (`<= 1000` chars).
- `RESOLVED -> REOPENED`: Explicit dispute by owning active `CITIZEN` via `POST /api/v1/grievances/{grievance_id}/dispute`. Inserts `DISPUTE` into `app.grievance_feedback` and `RESOLUTION_DISPUTE` (`previous_status = 'RESOLVED'`, `resulting_status = 'REOPENED'`) into `app.grievance_reopenings` while `app.grievances.status` is still `RESOLVED` (satisfying `enforce_grievance_reopening_integrity()`), then atomically updates `app.grievances` to `REOPENED`, clears `assigned_department_role` / `resolved_at`, increments `version`, and logs `REOPENED` to `app.grievance_events` before recording `app.grievance_feedback_requests`.
- `CLOSED -> REOPENED`: Explicit reopening by owning active `CITIZEN` via `POST /api/v1/grievances/{grievance_id}/reopen`. Permanently preserves the prior `CONFIRM` decision on that `resolution_id` and records `CLOSED_GRIEVANCE_REOPEN` (`resulting_status = 'REOPENED'`) in `app.grievance_reopenings`.
- `REOPENED -> ASSIGNED`: Department `SUPERVISOR` assigns a reopened grievance (`POST /api/v1/staff/grievances/{grievance_id}/assign`) to an active `OFFICER` in the same department, creating a fresh active `app.grievance_assignments` row. Subsequent resolution creates `resolution_cycle = previous + 1` in `app.grievance_resolutions`.

## Preserved Grievance Invariants

Across multiple dispute/confirm/reopen cycles:
- Original `id`, `tracking_number`, `submitted_at`, `sla_days`, `sla_due_at`, and `citizen_id` never change (`sla_due_at = submitted_at + sla_days * 24h` enforced by DB constraints and triggers).
- `version` increments strictly monotonically (`version_new = version_old + 1`) on every transition.
- Prior resolution, feedback, reopening, workflow audit, and timeline event rows are strictly append-only (`UPDATE` and `DELETE` rejected by database triggers).

## Database Schema (`scripts/sql/migrations/008_grievance_feedback.sql`)

- `app.grievance_feedback` — one immutable citizen decision (`CONFIRM` or `DISPUTE`) per `resolution_id` (`grievance_feedback_resolution_id_key`), foreign keys on `grievance_id`, `resolution_id`, and `citizen_id`, plus strict `decision`/`previous_status`/`resulting_status`/`satisfaction_rating`/`confirmation_comment`/`dispute_reason` CHECK constraints.
- `app.grievance_reopenings` — one immutable reopening record per `resolution_id` (`grievance_reopenings_resolution_id_key`), linked to `related_feedback_id` via composite FK `(related_feedback_id, grievance_id, resolution_id, citizen_id)` -> `app.grievance_feedback`, plus DB triggers requiring matching `resolution_cycle`, `related_feedback.decision = 'DISPUTE'` for `RESOLUTION_DISPUTE`, and `related_feedback.decision = 'CONFIRM'` for `CLOSED_GRIEVANCE_REOPEN`.
- `app.grievance_feedback_requests` — per-actor, per-grievance `Idempotency-Key` + SHA-256 `request_fingerprint` lock/replay table for `CONFIRM_RESOLUTION`, `DISPUTE_RESOLUTION`, and `REOPEN_CLOSED_GRIEVANCE`. PostgreSQL insert triggers and service replay validation enforce that `result_reference` strictly matches the persisted feedback/reopening outcome (citizen, grievance, resolution, cycle, transition, and version, plus linked `RESOLUTION_DISPUTE` reopening for disputes and prior earlier-version `CONFIRM` feedback for closed reopenings) without relying on mutable current grievance status, keeping historical replays valid after later transitions.

## Key Backend Files

- Migration / Rollback / Verification SQL:
  - [008_grievance_feedback.sql](file:///c:/Users/YASH/Desktop/nyay-saathi/scripts/sql/migrations/008_grievance_feedback.sql)
  - [008_grievance_feedback.sql (rollback)](file:///c:/Users/YASH/Desktop/nyay-saathi/scripts/sql/rollback/008_grievance_feedback.sql)
  - [phase_5c_grievance_feedback.sql](file:///c:/Users/YASH/Desktop/nyay-saathi/scripts/sql/verification/phase_5c_grievance_feedback.sql)
- Models, Repositories, Policy, Schemas, Services & Routes:
  - [grievance_feedback.py (model)](file:///c:/Users/YASH/Desktop/nyay-saathi/backend/app/models/grievance_feedback.py)
  - [grievance_feedback.py (repository)](file:///c:/Users/YASH/Desktop/nyay-saathi/backend/app/repositories/grievance_feedback.py)
  - [grievance_feedback.py (schemas)](file:///c:/Users/YASH/Desktop/nyay-saathi/backend/app/schemas/grievance_feedback.py)
  - [grievance_feedback_policy.py](file:///c:/Users/YASH/Desktop/nyay-saathi/backend/app/services/grievance_feedback_policy.py)
  - [grievance_feedback.py (service)](file:///c:/Users/YASH/Desktop/nyay-saathi/backend/app/services/grievance_feedback.py)
  - [grievance_feedback.py (API routes)](file:///c:/Users/YASH/Desktop/nyay-saathi/backend/app/api/v1/grievance_feedback.py)
