# Phase 5B — Grievance Assignment and Resolution Workflow

This document describes the Phase 5B database schema, state machine, concurrency model, and transactional invariants implemented in Migration 007 (`scripts/sql/migrations/007_grievance_workflow.sql`).

## Additive Tables

Phase 5B leaves all Phase 5A tables (`app.grievances`, `app.grievance_events`) intact and adds four PostgreSQL tables under `app`:

1. **`app.grievance_assignments`**
   - Records every officer assignment for a grievance (`id`, `grievance_id`, `department_id`, `officer_membership_id`, `assigned_by_membership_id`, `officer_role_snapshot = 'OFFICER'`, `assigned_by_role_snapshot = 'SUPERVISOR'`, `assigned_at`, `assignment_reason`, `is_active`, `ended_at`, `ended_by_membership_id`, `end_reason`).
   - Enforces at most one active assignment per grievance via the partial unique index `grievance_assignments_one_active_per_grievance_idx` (`ON app.grievance_assignments (grievance_id) WHERE is_active IS TRUE`).
   - Preserves historical attribution fields (`grievance_id`, `department_id`, `officer_membership_id`, `assigned_by_membership_id`, `assigned_at`, `assignment_reason`) and prevents `DELETE` / `TRUNCATE` via triggers unless maintenance confirmation is explicitly enabled.

2. **`app.grievance_resolutions`**
   - Stores formal officer resolution cycles (`id`, `grievance_id`, `assignment_id`, `resolved_by_membership_id`, `department_id`, `resolution_cycle`, `public_resolution_summary`, `internal_resolution_notes`, `resolved_at`).
   - Enforces uniqueness per `(assignment_id)` and `(grievance_id, resolution_cycle)`, minimum 20 trimmed characters on `public_resolution_summary`, and append-only immutability via triggers.
   - Database trigger `enforce_grievance_resolution_integrity` rejects any resolution unless the grievance is `IN_PROGRESS` in the matching department, is neither `is_sensitive` nor `identity_hiding`, and is submitted by the active `OFFICER` holding the active assignment.

3. **`app.grievance_workflow_audit`**
   - Append-only internal transition audit trail storing `action_type` (`ASSIGN`, `REASSIGN`, `START_WORK`, `RESOLVE`), `previous_status`, `new_status`, `actor_membership_id`, `actor_role_snapshot`, `target_officer_membership_id`, `internal_reason`, and `grievance_version`.

4. **`app.grievance_workflow_requests`**
   - Append-only per-actor, per-grievance, per-action UUID idempotency log storing SHA-256 `request_fingerprint`, `resulting_version`, `result_status`, and `result_reference`.

## State Machine Transitions

| Action | Actor Role | Previous Status | Next Status | Citizen Timeline Event (`app.grievance_events`) |
| --- | --- | --- | --- | --- |
| `ASSIGN` | Department `SUPERVISOR` | `SUBMITTED` | `ASSIGNED` | `ASSIGNED` (`citizen_visible = true`, sanitized metadata) |
| `REASSIGN` | Department `SUPERVISOR` | `ASSIGNED` or `IN_PROGRESS` | Preserved (`ASSIGNED` or `IN_PROGRESS`) | None (internal officer handoff only; preserves citizen timeline & SLA) |
| `START_WORK` | Assigned `OFFICER` | `ASSIGNED` | `IN_PROGRESS` | `IN_PROGRESS` (`citizen_visible = true`, sanitized metadata) |
| `RESOLVE` | Assigned `OFFICER` | `IN_PROGRESS` | `RESOLVED` | `RESOLVED` (`citizen_visible = true`, sanitized metadata) |

## Reassignment Continuity & Confidentiality

- `REASSIGN` requires a trimmed non-empty `reason` of `10..500` Unicode characters (supporting English, Marathi, and Hindi without control characters).
- The mandatory reason is recorded on `active_assignment.end_reason` and `grievance_workflow_audit.internal_reason`; the incoming `new_assignment.assignment_reason` is set to `None` so confidential supervisor handoff reasons never leak to the new officer.
- `REASSIGN` preserves active `IN_PROGRESS` work (keeping status `IN_PROGRESS` and retaining `sla_due_at`), increments `app.grievances.version` once, and does not append a duplicate citizen-facing `app.grievance_events` row.

## Transaction, Locking & Safe Historical Replay Guarantees

- Every write endpoint acquires deterministic `FOR UPDATE` locks in deadlock-free parent-to-child order via `lock_authorization_records_for_update`:
  1. `app.grievances` (`FOR UPDATE`)
  2. `app.profiles` (`ORDER BY id ASC FOR UPDATE` for actor + target officer when applicable)
  3. `app.department_memberships` (`ORDER BY id ASC FOR UPDATE` for actor + target officer when applicable)
  4. `app.grievance_assignments` (active assignment `FOR UPDATE`)
- Administrative profile deactivation follows the Migration 004 contract (`app.prevent_incompatible_profile_changes`) using the same lock hierarchy: acquire `app.profiles FOR UPDATE`, deactivate active `app.department_memberships`, then deactivate `app.profiles`.
- `Idempotency-Key` lookup executes inside the lock transaction prior to `expected_version` validation.
- Safe historical replay (`_build_safe_replay_response`) separates **current authorization revalidation** from **original outcome reconstruction**:
  - Revalidates active profile, active membership, current department role, current sensitivity/identity-hiding flags, and action ownership (`START_WORK` requires holding the exact original `result_reference` assignment; `RESOLVE` requires resolution authorship) before returning a replay.
  - Reconstructs historical outcome fields strictly from `grievance_workflow_requests` (`result_status`, `resulting_version`, `result_reference`, `created_at`) and the original referenced assignment or resolution row. For `ASSIGN`, `REASSIGN`, and `START_WORK` replays, `active_assignment` represents the assignment as active at that action time (`is_active = true`, `ended_at = null`) without exposing subsequent reassignment, termination, or resolution details.
  - Always returns `allowed_actions = []` on replay so clients treat replays as historical acknowledgements and fetch `GET /api/v1/staff/grievances/{grievance_id}` for live actionable state.
  - *Database limitation*: Officer and supervisor `display_name` values join live `app.profiles` rows because Migration 007 records role snapshots without duplicating PII display-name snapshots; all structural state, versions, and references reflect the original action.
- Optimistic concurrency (`expected_version`) rejects stale requests with `409 GRIEVANCE_VERSION_CONFLICT`.
- During resolution, `app.grievance_resolutions` is inserted and flushed while the grievance is `IN_PROGRESS` and the assignment is active (satisfying `enforce_grievance_resolution_integrity`), then the assignment is ended and the grievance transitions to `RESOLVED`.
