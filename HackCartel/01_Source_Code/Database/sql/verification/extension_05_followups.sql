-- Read-Only Verification SQL for Extension 05 (Migration 016)
-- Raises an exception on any missing table, constraint, index, trigger, RLS, or privilege violation.

DO $verify_e05$
DECLARE
    tbl_name TEXT;
    idx_name TEXT;
BEGIN
    -- 1. Required tables exist with RLS enabled
    FOREACH tbl_name IN ARRAY ARRAY[
        'citizen_followups',
        'citizen_followup_events',
        'citizen_reminder_claims'
    ]
    LOOP
        IF NOT EXISTS (
            SELECT 1
            FROM pg_catalog.pg_class c
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'app'
              AND c.relname = tbl_name
              AND c.relkind = 'r'
              AND c.relrowsecurity
        ) THEN
            RAISE EXCEPTION 'E05 verification failed: table app.% missing or RLS disabled', tbl_name;
        END IF;

        IF EXISTS (
            SELECT 1
            FROM pg_catalog.pg_roles r
            WHERE r.rolname IN ('anon', 'authenticated')
              AND (
                  pg_catalog.has_table_privilege(r.rolname, 'app.' || tbl_name, 'SELECT,INSERT,UPDATE,DELETE')
                  OR pg_catalog.has_any_column_privilege(r.rolname, 'app.' || tbl_name, 'SELECT,INSERT,UPDATE')
              )
        ) THEN
            RAISE EXCEPTION 'E05 verification failed: client role has privileges on app.%', tbl_name;
        END IF;
    END LOOP;

    -- 2. Required indexes exist and are valid
    FOREACH idx_name IN ARRAY ARRAY[
        'citizen_followups_active_unique_idx',
        'citizen_followups_due_reminder_idx',
        'citizen_followups_grievance_created_idx',
        'citizen_followups_human_review_idx',
        'citizen_followup_events_followup_occurred_idx',
        'citizen_followup_events_grievance_occurred_idx',
        'citizen_reminder_claims_followup_idx'
    ]
    LOOP
        IF NOT EXISTS (
            SELECT 1
            FROM pg_catalog.pg_class idx
            JOIN pg_catalog.pg_index i ON i.indexrelid = idx.oid
            JOIN pg_catalog.pg_namespace n ON n.oid = idx.relnamespace
            WHERE n.nspname = 'app'
              AND idx.relname = idx_name
              AND i.indisvalid
              AND i.indisready
        ) THEN
            RAISE EXCEPTION 'E05 verification failed: missing or invalid index app.%', idx_name;
        END IF;
    END LOOP;

    -- 3. Append-only triggers & hardened SECURITY INVOKER function
    IF NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_trigger tg
        JOIN pg_catalog.pg_proc p ON p.oid = tg.tgfoid
        JOIN pg_catalog.pg_namespace pn ON pn.oid = p.pronamespace
        WHERE tg.tgrelid = 'app.citizen_followup_events'::regclass
          AND tg.tgname = 'trg_citizen_followup_events_append_only'
          AND NOT tg.tgisinternal
          AND tg.tgenabled <> 'D'
          AND pn.nspname = 'app'
          AND p.proname = 'enforce_citizen_followup_events_append_only'
          AND NOT p.prosecdef
          AND 'search_path=pg_catalog' = ANY (COALESCE(p.proconfig, ARRAY[]::TEXT[]))
    ) THEN
        RAISE EXCEPTION 'E05 verification failed: append-only trigger or hardened function missing';
    END IF;

    -- 4. Notification outbox extended check constraints include E05 values
    IF NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_constraint con
        JOIN pg_catalog.pg_class c ON c.oid = con.conrelid
        JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'app'
          AND c.relname = 'notification_outbox'
          AND con.conname = 'notification_outbox_event_type_check'
          AND pg_catalog.pg_get_constraintdef(con.oid) LIKE '%CITIZEN_REMINDER%'
          AND pg_catalog.pg_get_constraintdef(con.oid) LIKE '%HUMAN_INTERVENTION_REQUIRED%'
    ) THEN
        RAISE EXCEPTION 'E05 verification failed: notification_outbox_event_type_check missing E05 event types';
    END IF;
END;
$verify_e05$;
