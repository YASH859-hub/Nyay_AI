-- Purpose: Read-only preview of staff provisioning or role-change eligibility (Phase 4C).
-- Required operator permissions: PostgreSQL role with SELECT on auth.users and app.* tables.
-- Required inputs (set via SET LOCAL before SELECT; zero operational defaults):
--   app.target_user_id          : UUID of existing Supabase Auth account
--   app.target_department_id    : Target department_id from app.department_directory (e.g. 'D001')
--   app.target_department_role  : 'OFFICER' or 'SUPERVISOR'
-- Safety instructions:
--   Read-only preview; makes zero database modifications.
--   Transaction-local resets prevent stale session-level settings from supplying missing inputs.
-- Expected result: One diagnostic row showing eligibility without exposing personal PII.
-- Transaction behavior: BEGIN TRANSACTION READ ONLY; ... ROLLBACK;

BEGIN TRANSACTION READ ONLY;

-- Step 1: Transaction-local reset (blocks stale session-level settings automatically).
SET LOCAL app.target_user_id = '';
SET LOCAL app.target_department_id = '';
SET LOCAL app.target_department_role = '';

-- Step 2: Explicit operator configuration (uncomment and replace placeholders before running).
-- SET LOCAL app.target_user_id = '11111111-1111-4111-8111-111111111111';
-- SET LOCAL app.target_department_id = 'D001';
-- SET LOCAL app.target_department_role = 'OFFICER';

WITH raw_params AS (
    SELECT
        NULLIF(btrim(pg_catalog.current_setting('app.target_user_id', true)), '') AS raw_user_id,
        NULLIF(btrim(pg_catalog.current_setting('app.target_department_id', true)), '') AS target_department_id,
        NULLIF(btrim(pg_catalog.current_setting('app.target_department_role', true)), '') AS target_department_role
),
parsed AS (
    SELECT
        raw_user_id,
        CASE
            WHEN raw_user_id IS NOT NULL
             AND raw_user_id ~ '^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$'
            THEN raw_user_id::uuid
            ELSE NULL::uuid
        END AS target_user_id,
        (
            raw_user_id IS NOT NULL
            AND raw_user_id ~ '^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$'
        ) AS uuid_well_formed,
        target_department_id,
        target_department_role,
        (
            target_department_role IS NOT NULL
            AND target_department_role IN ('OFFICER', 'SUPERVISOR')
        ) AS requested_role_valid
    FROM raw_params
),
resolved AS (
    SELECT
        p.raw_user_id,
        p.target_user_id,
        p.uuid_well_formed,
        p.target_department_id,
        p.target_department_role,
        p.requested_role_valid,
        (u.id IS NOT NULL) AS auth_user_exists,
        (pr.id IS NOT NULL) AS profile_exists,
        pr.platform_role AS current_platform_role,
        pr.is_active AS profile_is_active,
        (pr.display_name IS NOT NULL) AS profile_has_display_name,
        (d.department_id IS NOT NULL) AS department_exists,
        m.department_role AS existing_membership_role,
        m.is_active AS existing_membership_active
    FROM parsed AS p
    LEFT JOIN auth.users AS u
        ON p.target_user_id IS NOT NULL AND u.id = p.target_user_id
    LEFT JOIN app.profiles AS pr
        ON p.target_user_id IS NOT NULL AND pr.id = p.target_user_id
    LEFT JOIN app.department_directory AS d
        ON p.target_department_id IS NOT NULL AND d.department_id = p.target_department_id
    LEFT JOIN app.department_memberships AS m
        ON p.target_user_id IS NOT NULL
       AND p.target_department_id IS NOT NULL
       AND m.user_id = p.target_user_id
       AND m.department_id = p.target_department_id
)
SELECT
    target_user_id,
    target_department_id,
    target_department_role,
    auth_user_exists,
    profile_exists,
    current_platform_role,
    profile_is_active,
    profile_has_display_name,
    department_exists,
    existing_membership_role,
    existing_membership_active,
    requested_role_valid,
    CASE
        WHEN raw_user_id IS NULL THEN 'REJECTED_MISSING_USER_ID'
        WHEN NOT uuid_well_formed THEN 'REJECTED_MALFORMED_UUID'
        WHEN target_user_id = '00000000-0000-0000-0000-000000000000'::uuid THEN 'REJECTED_PLACEHOLDER_UUID'
        WHEN target_department_id IS NULL THEN 'REJECTED_MISSING_DEPARTMENT_ID'
        WHEN target_department_role IS NULL THEN 'REJECTED_MISSING_ROLE'
        WHEN NOT requested_role_valid THEN 'REJECTED_INVALID_ROLE'
        WHEN NOT auth_user_exists THEN 'REJECTED_MISSING_AUTH_USER'
        WHEN NOT profile_exists THEN 'REJECTED_MISSING_PROFILE'
        WHEN profile_is_active IS NOT TRUE THEN 'REJECTED_INACTIVE_PROFILE'
        WHEN current_platform_role = 'ADMIN' THEN 'REJECTED_ADMIN'
        WHEN NOT department_exists THEN 'REJECTED_UNKNOWN_DEPARTMENT'
        WHEN existing_membership_role IS NOT NULL AND existing_membership_active IS FALSE THEN 'REQUIRES_REACTIVATION'
        WHEN existing_membership_role IS NOT NULL AND existing_membership_role <> target_department_role THEN 'REQUIRES_ROLE_CHANGE'
        WHEN existing_membership_role = target_department_role AND existing_membership_active IS TRUE THEN 'ALREADY_PROVISIONED_SAME_ROLE'
        ELSE 'ELIGIBLE_NEW_MEMBERSHIP'
    END AS eligibility_status
FROM resolved;

ROLLBACK;
