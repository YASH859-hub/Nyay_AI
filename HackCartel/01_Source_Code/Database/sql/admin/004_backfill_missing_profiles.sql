-- Phase 4A manual, rerunnable profile backfill.
-- Run only after 004_identity_schema.sql has been reviewed and applied.
-- Creates only missing profiles; never overwrites existing values.
-- Database defaults set platform_role=CITIZEN and is_active=true.
-- Review existing inactive profile expectations before running.

BEGIN TRANSACTION;

DO $$
BEGIN
    IF to_regclass('app.profiles') IS NULL THEN
        RAISE EXCEPTION 'app.profiles is missing; apply 004_identity_schema.sql first';
    END IF;
    IF to_regclass('auth.users') IS NULL THEN
        RAISE EXCEPTION 'auth.users is missing';
    END IF;
END;
$$;

INSERT INTO app.profiles (id)
SELECT u.id
FROM auth.users AS u
LEFT JOIN app.profiles AS p ON p.id = u.id
WHERE p.id IS NULL
ON CONFLICT (id) DO NOTHING;

COMMIT;
