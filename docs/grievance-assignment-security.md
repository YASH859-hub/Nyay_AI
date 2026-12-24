# Phase 5B — Assignment & Resolution Security Model

Phase 5B preserves fail-closed RBAC, department scoping, role-based internal confidentiality, concurrency isolation, and PostgreSQL trigger enforcement across both application and database layers.

## Role & Ownership Separation

- **No Unrestricted `ADMIN` Bypass**: `allow_admin=False` is enforced across all Phase 5B department workflow endpoints. Holding `platform_role = 'ADMIN'` without an active department membership returns `403`.
- **Supervisor Duty Separation**: Only active `SUPERVISOR` members in the grievance's exact `department_id` can view `/officers`, `/workload`, `POST .../assign`, or `POST .../reassign`. Supervisors cannot execute `START_WORK` or `RESOLVE` unless holding a separate `OFFICER` role in another flow — and never on self-assigned grievances (`grievance_assignments_distinct_memberships_check`).
- **Officer Ownership Enforcement**: Only the currently active assigned `OFFICER` (`active_assignment.officer_membership_id == actor_membership_id`) can transition `ASSIGNED -> IN_PROGRESS` or `IN_PROGRESS -> RESOLVED`.
- **Anti-Enumeration**: Accessing grievances in other departments returns `404 GRIEVANCE_NOT_FOUND`.

## Confidentiality & Peer Redaction (`WorkflowVisibilityContext`)

Internal workflow metadata is governed deterministically by `resolve_visibility_context`:
- **`SUPERVISOR`**: Authorized view of full `assignment_history`, `audit_trail`, `internal_reason`, `end_reason`, and `internal_resolution_notes` (strictly masked if `is_sensitive` or `identity_hiding`).
- **`CURRENT_ASSIGNEE`**: Receives active assignment details and initial assignment metadata without supervisor `REASSIGN` `internal_reason`, prior assignees' `end_reason`, or another officer's `internal_resolution_notes`. When `SUPERVISOR` reassigns a grievance, the new assignment row sets `assignment_reason = NULL` so the departing handoff rationale is never exposed to the incoming officer.
- **`RESOLUTION_AUTHOR`**: Former assignee who submitted the resolution retains visibility of their own resolution cycle and their own `internal_resolution_notes`, without prior supervisor handoff reasons.
- **`DEPARTMENT_PEER` (unassigned or former officer without authorship)**: Receives grievance status and sanitized `public_resolution_summary` only; `active_assignment = None`, `internal_resolution_notes = None`, `assignment_history = []`, and `audit_trail = []`.

## Safe Idempotent Replay Protection

`_build_safe_replay_response` cleanly isolates current authorization checks from historical result reconstruction:
- **Current Authorization Revalidation**: Replays re-check active profile, active department membership, current department role, current sensitivity/identity-hiding flags, and action ownership before returning any cached response.
  - Stale `START_WORK` replay after reassignment, resolution, or returning under a *different* assignment (`Officer A -> Officer B -> Officer A`, where current active `assignment_id != result_reference`) fails closed with `403`.
  - Replay after profile/membership deactivation, role change, or sensitive category reclassification fails closed (`403`).
- **Historical Outcome Reconstruction**: Reconstructs `status`, `version`, `updated_at`, `active_assignment` (`is_active = True`, `ended_at = None` as of `ASSIGN`/`REASSIGN`/`START_WORK`), and author `resolution` strictly from `app.grievance_workflow_requests` (`result_status`, `resulting_version`, `result_reference`, `created_at`) and the original referenced record. Subsequent reassignments, termination timestamps/reasons, and later resolution details are never exposed.
- **`allowed_actions` Separation**: Replays always return `allowed_actions = []` so historical version acknowledgements never carry mutable current UI permissions.
- **Database Mutation Invariant & Display-Name Limitation**: Both permitted and denied replays create zero assignments, resolutions, audit entries, timeline events, or idempotency rows. Note that officer/supervisor `display_name` values reflect live `app.profiles` rows because Migration 007 stores role snapshots rather than duplicating personal display-name strings.

## Live Database Revalidation & Concurrency Lock Ordering

All workflow reads query `app.department_memberships` joined with `app.profiles` inside the request. Every write acquires deterministic row-level locks (`lock_authorization_records_for_update`) in fixed order:
1. `app.grievances` (`FOR UPDATE`)
2. `app.profiles` (`ORDER BY id ASC FOR UPDATE`)
3. `app.department_memberships` (`ORDER BY id ASC FOR UPDATE`)
4. `app.grievance_assignments` (active assignment `FOR UPDATE`)

Administrative profile deactivation follows Migration 004 (`app.prevent_incompatible_profile_changes`) using the same lock order: `app.profiles FOR UPDATE`, deactivate active `app.department_memberships`, then set `app.profiles.is_active = false`. Target officers must satisfy `department_id == grievance.department_id`, `department_role == 'OFFICER'`, `department_memberships.is_active IS TRUE`, `profiles.platform_role == 'STAFF'`, and `profiles.is_active IS TRUE`. Concurrent deactivations and workflow transitions serialize deterministically at PostgreSQL row locks with zero deadlocks.

## Sensitive & Identity-Hiding Protection

- Grievances where `is_sensitive IS TRUE` or `identity_hiding IS TRUE` (including current category policy flags via `effective_privacy_flags`) remain strictly masked (`title = None`, `description = None`, `location_description = None`, `content_redacted = True`, `resolution = None`) across list, detail, workflow, and `/assigned-to-me` responses even after assignment.
- `START_WORK` and `RESOLVE` fail closed at the service layer (`403 SENSITIVE_WORKFLOW_RESTRICTED`), report `workflow_restricted = true` and `allowed_actions = []` for officers, and are additionally blocked at PostgreSQL level by `enforce_grievance_resolution_integrity`.

## PostgreSQL Hardening

- Row Level Security (`ENABLE ROW LEVEL SECURITY`) is active on all four Migration 007 tables with zero policies and `REVOKE ALL` from `PUBLIC`, `anon`, and `authenticated`.
- All four trigger functions use `SECURITY INVOKER` and `SET search_path = ''` with `EXECUTE` revoked from `PUBLIC`, `anon`, and `authenticated`.
- Internal notes (`internal_resolution_notes`, `assignment_reason`, `end_reason`, `internal_reason`) and staff UUIDs/display names are never exposed in citizen endpoints (`GET /grievances/{id}`, `/track/{tracking_number}`, `/timeline`).
