-- ============================================================
-- NYAY SAATHI
-- PHASE 6.2 — GUARDED ROLLBACK FOR MIGRATION 010 (DISPOSABLE DATABASES ONLY)
--
-- NEVER run on hosted Supabase.
-- Refuses execution unless app.allow_notification_rollback = 'true'
-- and all five notification tables are empty.
-- ============================================================

BEGIN;

SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '60s';
SET LOCAL search_path = pg_catalog;

DO $guard$
DECLARE
    tbl_name text;
    outbox_cnt bigint := 0;
    dlv_cnt bigint := 0;
    att_cnt bigint := 0;
    rcpt_cnt bigint := 0;
    claim_cnt bigint := 0;
BEGIN
    IF pg_catalog.current_setting('app.allow_notification_rollback', true) IS DISTINCT FROM 'true' THEN
        RAISE EXCEPTION 'Rollback blocked: set app.allow_notification_rollback = ''true'' explicitly in a disposable test database.';
    END IF;

    FOREACH tbl_name IN ARRAY ARRAY[
        'sla_alert_claims',
        'notification_callback_receipts',
        'notification_delivery_attempts',
        'notification_deliveries',
        'notification_outbox'
    ]
    LOOP
        IF pg_catalog.to_regclass('app.' || tbl_name) IS NOT NULL THEN
            EXECUTE pg_catalog.format('LOCK TABLE app.%I IN ACCESS EXCLUSIVE MODE', tbl_name);
        END IF;
    END LOOP;

    IF pg_catalog.to_regclass('app.notification_outbox') IS NOT NULL THEN
        SELECT COUNT(*) INTO outbox_cnt FROM app.notification_outbox;
    END IF;
    IF pg_catalog.to_regclass('app.notification_deliveries') IS NOT NULL THEN
        SELECT COUNT(*) INTO dlv_cnt FROM app.notification_deliveries;
    END IF;
    IF pg_catalog.to_regclass('app.notification_delivery_attempts') IS NOT NULL THEN
        SELECT COUNT(*) INTO att_cnt FROM app.notification_delivery_attempts;
    END IF;
    IF pg_catalog.to_regclass('app.notification_callback_receipts') IS NOT NULL THEN
        SELECT COUNT(*) INTO rcpt_cnt FROM app.notification_callback_receipts;
    END IF;
    IF pg_catalog.to_regclass('app.sla_alert_claims') IS NOT NULL THEN
        SELECT COUNT(*) INTO claim_cnt FROM app.sla_alert_claims;
    END IF;

    IF outbox_cnt > 0 OR dlv_cnt > 0 OR att_cnt > 0 OR rcpt_cnt > 0 OR claim_cnt > 0 THEN
        RAISE EXCEPTION 'Rollback blocked: notification outbox/delivery tables contain existing records.';
    END IF;
END;
$guard$;

DROP TRIGGER IF EXISTS trg_notification_delivery_monotonic ON app.notification_deliveries;
DROP TABLE IF EXISTS app.sla_alert_claims;
DROP TABLE IF EXISTS app.notification_callback_receipts;
DROP TABLE IF EXISTS app.notification_delivery_attempts;
DROP TABLE IF EXISTS app.notification_deliveries;
DROP TABLE IF EXISTS app.notification_outbox;
DROP FUNCTION IF EXISTS app.enforce_notification_delivery_monotonic();

COMMIT;
