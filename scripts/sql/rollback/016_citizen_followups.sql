-- Guarded Rollback for Migration 016: Extension 05 — Citizen Follow-Ups
-- Refuses execution unless caller explicitly sets:
--   SET LOCAL app.allow_e05_rollback = 'YES_DROP_E05_FOLLOWUPS';

BEGIN;

DO $guard$
DECLARE
    confirm_token TEXT;
BEGIN
    confirm_token := COALESCE(
        pg_catalog.current_setting('app.allow_e05_rollback', TRUE),
        ''
    );
    IF confirm_token <> 'YES_DROP_E05_FOLLOWUPS' THEN
        RAISE EXCEPTION 'Unauthorized E05 rollback refused: set app.allow_e05_rollback = YES_DROP_E05_FOLLOWUPS'
            USING ERRCODE = 'P0001';
    END IF;
END;
$guard$;

DROP TABLE IF EXISTS app.citizen_reminder_claims;
DROP TABLE IF EXISTS app.citizen_followup_events;
DROP TABLE IF EXISTS app.citizen_followups;
DROP FUNCTION IF EXISTS app.enforce_citizen_followup_events_append_only();

COMMIT;
