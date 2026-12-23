# Controlled Staff Provisioning Runbook (Phase 4C)

Staff (`OFFICER`, `SUPERVISOR`) accounts share Supabase Auth + `app.profiles` with **zero public staff signup/promotion endpoints** and **zero service-role keys in FastAPI**. All provisioning mutations execute via fail-closed SQL transactions run by a privileged PostgreSQL operator in the Supabase SQL Editor.

Note on authorization vs. safety guards: custom `app.*` transaction-local configuration settings (`app.allow_staff_provisioning`, `app.target_*`) are **operator safety confirmations** designed to block accidental or stale execution. Actual authorization comes strictly from restricted database role privileges (`postgres` / SQL Editor operator role vs. revoked `PUBLIC`/`anon`/`authenticated`).

## Preventing a Temporary Citizen Window

1. Create the Auth account in Supabase Dashboard (**Authentication → Users**) without releasing login credentials yet.
2. Confirm Phase 4A trigger `provision_app_profile_after_auth_user` created `app.profiles` (`CITIZEN`, `mr`, `is_active = true`).
3. Copy `auth.users.id` carefully. Never elevate an existing genuine citizen account without explicit authorization.

## Operator Input Mechanism (`BEGIN;` + `SET LOCAL` + `DO $$`)

Every script in `scripts/sql/admin/` starts by resetting all `app.*` settings transaction-locally inside `BEGIN;` (`SET LOCAL app.allow_staff_provisioning = 'false';`, `SET LOCAL app.target_* = '';`). Even if stale session-level settings exist in a reused SQL session, running an unedited script performs **zero** mutations and fails closed.

Before running a script in Supabase SQL Editor, edit **Step 2** inside the transaction block using `SET LOCAL` before entering `DO $$`:

### 1. Preview (`scripts/sql/admin/phase_4c_preview_staff.sql`)
```sql
BEGIN TRANSACTION READ ONLY;
-- (Step 1 resets run first)
SET LOCAL app.target_user_id = '11111111-1111-4111-8111-111111111111';
SET LOCAL app.target_department_id = 'D001';
SET LOCAL app.target_department_role = 'OFFICER';
-- Confirm eligibility_status = 'ELIGIBLE_NEW_MEMBERSHIP' before mutating.
```

### 2. Provision Officer / Supervisor + Optional Initial Display Name (`scripts/sql/admin/phase_4c_provision_staff.sql`)
```sql
BEGIN;
-- (Step 1 resets run first)
SET LOCAL app.allow_staff_provisioning = 'true';
SET LOCAL app.target_user_id = '11111111-1111-4111-8111-111111111111';
SET LOCAL app.target_department_id = 'D001';
SET LOCAL app.target_department_role = 'OFFICER';
SET LOCAL app.target_display_name = 'संजय पाटील'; -- optional; omit or leave '' to keep NULL
-- Executes DO $$ ... COMMIT;
```
- **No implicit defaults**: `target_department_id` and `target_department_role` (`OFFICER` or `SUPERVISOR`) are always required.
- **Controlled `display_name` behavior**: Accepts valid trimmed Unicode (Marathi/Hindi/English, `2..120` chars, no control chars). Sets `app.profiles.display_name` only when currently `NULL`; matching values remain idempotent without timestamp churn, and differing existing names fail closed instead of silently overwriting.
- **`/api/v1/auth/me` contract**: `CurrentUserResponse` already returns `display_name: str | None` verbatim, so no API contract change is required for frontend display.

### 3. Change Department Role (`scripts/sql/admin/phase_4c_change_department_role.sql`)
```sql
BEGIN;
SET LOCAL app.allow_staff_provisioning = 'true';
SET LOCAL app.target_user_id = '11111111-1111-4111-8111-111111111111';
SET LOCAL app.target_department_id = 'D001';
SET LOCAL app.expected_current_role = 'OFFICER';
SET LOCAL app.requested_new_role = 'SUPERVISOR';
```

### 4. Deactivate Membership (`scripts/sql/admin/phase_4c_deactivate_membership.sql`)
```sql
BEGIN;
SET LOCAL app.allow_staff_provisioning = 'true';
SET LOCAL app.target_user_id = '11111111-1111-4111-8111-111111111111';
SET LOCAL app.target_department_id = 'D001';
```
- Deactivates only that single membership (`is_active = false`), preserving profile, `STAFF` role, `auth.users`, and other departments.

### 5. Reactivate Membership (`scripts/sql/admin/phase_4c_reactivate_membership.sql`)
```sql
BEGIN;
SET LOCAL app.allow_staff_provisioning = 'true';
SET LOCAL app.target_user_id = '11111111-1111-4111-8111-111111111111';
SET LOCAL app.target_department_id = 'D001';
SET LOCAL app.expected_department_role = 'SUPERVISOR';
```
- Requires an active `STAFF` profile and exact `expected_department_role` match. Does not reactivate disabled profiles automatically.

## Verification Before Releasing Access

Run read-only [phase_4c_profiles.sql](file:///c:/Users/YASH/Desktop/nyay-saathi/scripts/sql/verification/phase_4c_profiles.sql), then release login credentials and confirm `GET /api/v1/auth/me` returns `platform_role = "STAFF"`, `display_name`, and active `department_memberships` while `GET /api/v1/profiles/me` returns `403`.
