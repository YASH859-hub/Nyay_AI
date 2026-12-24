# Phase 5B — Assignment & Resolution Security Model

Phase 5B preserves fail-closed RBAC, department scoping, sensitive content redaction, and PostgreSQL trigger enforcement across both application and database layers.

## Role & Ownership Separation

- **No Unrestricted `ADMIN` Bypass**: `allow_admin=False` is enforced across all Phase 5B department workflow endpoints. Holding `platform_role = 'ADMIN'` without an active department membership returns `403`.
- **Supervisor Duty Separation**: Only active `SUPERVISOR` members in the grievance's exact `department_id` can view `/officers`, `/workload`, `POST .../assign`, or `POST .../reassign`. Supervisors cannot execute `START_WORK` or `RESOLVE` unless holding a separate `OFFICER` role in another flow — and never on self-assigned grievances (`grievance_assignments_distinct_memberships_check`).
- **Officer Ownership Enforcement**: Only the currently active assigned `OFFICER` (`active_assignment.officer_membership_id == actor_membership_id`) can transition `ASSIGNED -> IN_PROGRESS` or `IN_PROGRESS -> RESOLVED`.
- **Anti-Enumeration**: Accessing grievances in other departments returns `404 GRIEVANCE_NOT_FOUND`.

## Live Database Revalidation

All workflow reads and writes query `app.department_memberships` joined with `app.profiles` inside the request (and inside the `FOR UPDATE` transaction for mutations) instead of trusting stale token metadata alone. Target officers must have:
- `department_id == grievance.department_id`
- `department_role == 'OFFICER'`
- `department_memberships.is_active IS TRUE`
- `profiles.platform_role == 'STAFF'`
- `profiles.is_active IS TRUE`

## Sensitive & Identity-Hiding Protection

- Grievances where `is_sensitive IS TRUE` or `identity_hiding IS TRUE` (including current category policy flags via `effective_privacy_flags`) remain strictly masked (`title = None`, `description = None`, `location_description = None`, `content_redacted = True`) across list, detail, and `/assigned-to-me` responses even after assignment.
- `START_WORK` and `RESOLVE` fail closed at the service layer (`403 SENSITIVE_WORKFLOW_RESTRICTED`), report `workflow_restricted = true` and `allowed_actions = []` for officers, and are additionally blocked at PostgreSQL level by `enforce_grievance_resolution_integrity`.

## PostgreSQL Hardening

- Row Level Security (`ENABLE ROW LEVEL SECURITY`) is active on all four Migration 007 tables with zero policies and `REVOKE ALL` from `PUBLIC`, `anon`, and `authenticated`.
- All four trigger functions use `SECURITY INVOKER` and `SET search_path = ''` with `EXECUTE` revoked from `PUBLIC`, `anon`, and `authenticated`.
- Internal notes (`internal_resolution_notes`, `assignment_reason`, `end_reason`, `internal_reason`) and staff UUIDs/display names are never exposed in citizen endpoints (`GET /grievances/{id}`, `/track/{tracking_number}`, `/timeline`).
