-- ============================================================
-- NYAY SAATHI
-- PHASE 6.2 — NOTIFICATION OUTBOX, DELIVERY TRACKING, CALLBACK
-- RECEIPTS & SLA ALERT CLAIMS (MIGRATION 010)
--
-- Additive transactional migration inside the isolated `app` schema
-- with RLS enabled and zero `PUBLIC`, `anon`, or `authenticated`
-- table or column privileges.
-- ============================================================

BEGIN;

SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '60s';
SET LOCAL search_path = pg_catalog;

DO $prereq$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_namespace WHERE nspname = 'app'
    ) THEN
        RAISE EXCEPTION 'Required schema app is missing.';
    END IF;
    IF pg_catalog.to_regclass('app.grievances') IS NULL THEN
        RAISE EXCEPTION 'Required operational table app.grievances is missing (apply migration 006 first).';
    END IF;
    IF pg_catalog.to_regclass('app.grievance_events') IS NULL THEN
        RAISE EXCEPTION 'Required table app.grievance_events is missing (apply migration 006 first).';
    END IF;
END;
$prereq$;

-- ------------------------------------------------------------
-- E1. app.notification_outbox — Authorized notification intents
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS app.notification_outbox (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    event_id text NOT NULL,
    action_key text NOT NULL,
    grievance_id uuid NULL,
    source_event_id uuid NULL,
    event_type text NOT NULL,
    recipient_alias text NOT NULL,
    preferred_language text NOT NULL,
    template text NOT NULL,
    trace_id text NOT NULL,
    is_sensitive_masked boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT notification_outbox_event_id_key UNIQUE (event_id),
    CONSTRAINT notification_outbox_action_key_key UNIQUE (action_key),
    CONSTRAINT notification_outbox_grievance_id_fkey
        FOREIGN KEY (grievance_id) REFERENCES app.grievances(id)
        ON DELETE RESTRICT ON UPDATE NO ACTION,
    CONSTRAINT notification_outbox_source_event_id_fkey
        FOREIGN KEY (source_event_id) REFERENCES app.grievance_events(id)
        ON DELETE RESTRICT ON UPDATE NO ACTION,
    CONSTRAINT notification_outbox_event_id_check
        CHECK (length(trim(event_id)) BETWEEN 1 AND 100 AND event_id = trim(event_id)),
    CONSTRAINT notification_outbox_action_key_check
        CHECK (length(trim(action_key)) BETWEEN 1 AND 100 AND action_key = trim(action_key)),
    CONSTRAINT notification_outbox_event_type_check
        CHECK (
            event_type IN (
                'GRIEVANCE_REGISTERED',
                'GRIEVANCE_ASSIGNED',
                'SLA_WARNING',
                'RESOLUTION_PROPOSED',
                'GRIEVANCE_REOPENED'
            )
        ),
    CONSTRAINT notification_outbox_recipient_alias_check
        CHECK (recipient_alias IN ('citizen-demo', 'supervisor-demo', 'department-demo')),
    CONSTRAINT notification_outbox_preferred_language_check
        CHECK (preferred_language IN ('mr', 'hi', 'en')),
    CONSTRAINT notification_outbox_template_check
        CHECK (
            template IN (
                'grievance_registered',
                'grievance_assigned',
                'sla_warning',
                'resolution_proposed',
                'grievance_reopened'
            )
        ),
    CONSTRAINT notification_outbox_trace_id_check
        CHECK (length(trim(trace_id)) BETWEEN 1 AND 100 AND trace_id = trim(trace_id)),
    CONSTRAINT notification_outbox_updated_after_created_check
        CHECK (updated_at >= created_at)
);

-- ------------------------------------------------------------
-- E2. app.notification_deliveries — Independent per-channel state
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS app.notification_deliveries (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    delivery_id text NOT NULL,
    outbox_id uuid NOT NULL,
    channel text NOT NULL,
    canonical_payload text NOT NULL,
    payload_hash text NOT NULL,
    status text NOT NULL DEFAULT 'PENDING',
    attempt_count integer NOT NULL DEFAULT 0,
    max_attempts integer NOT NULL DEFAULT 5,
    next_attempt_at timestamptz NULL,
    last_attempt_at timestamptz NULL,
    lease_owner text NULL,
    lease_expires_at timestamptz NULL,
    delivered_at timestamptz NULL,
    last_error_code text NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT notification_deliveries_delivery_id_key UNIQUE (delivery_id),
    CONSTRAINT notification_deliveries_outbox_channel_key UNIQUE (outbox_id, channel),
    CONSTRAINT notification_deliveries_outbox_id_fkey
        FOREIGN KEY (outbox_id) REFERENCES app.notification_outbox(id)
        ON DELETE RESTRICT ON UPDATE NO ACTION,
    CONSTRAINT notification_deliveries_delivery_id_check
        CHECK (length(trim(delivery_id)) BETWEEN 1 AND 100 AND delivery_id = trim(delivery_id)),
    CONSTRAINT notification_deliveries_channel_check
        CHECK (channel IN ('email', 'sms', 'whatsapp')),
    CONSTRAINT notification_deliveries_payload_nonempty_check
        CHECK (length(canonical_payload) BETWEEN 2 AND 4096),
    CONSTRAINT notification_deliveries_payload_hash_check
        CHECK (payload_hash ~ '^[0-9a-f]{64}$'),
    CONSTRAINT notification_deliveries_status_check
        CHECK (
            status IN (
                'PENDING',
                'PROCESSING',
                'AWAITING_CALLBACK',
                'RETRY_PENDING',
                'DELIVERED',
                'FAILED',
                'RECONCILIATION_REQUIRED',
                'DEAD_LETTER'
            )
        ),
    CONSTRAINT notification_deliveries_max_attempts_check
        CHECK (max_attempts BETWEEN 1 AND 20),
    CONSTRAINT notification_deliveries_attempt_count_check
        CHECK (attempt_count >= 0 AND attempt_count <= max_attempts),
    CONSTRAINT notification_deliveries_last_error_code_check
        CHECK (
            last_error_code IS NULL
            OR (length(trim(last_error_code)) BETWEEN 1 AND 64 AND last_error_code = trim(last_error_code))
        ),
    CONSTRAINT notification_deliveries_lease_pair_check
        CHECK (
            (lease_owner IS NULL AND lease_expires_at IS NULL)
            OR (
                lease_owner IS NOT NULL
                AND length(trim(lease_owner)) BETWEEN 1 AND 128
                AND lease_expires_at IS NOT NULL
            )
        ),
    CONSTRAINT notification_deliveries_delivered_consistency_check
        CHECK (
            (status = 'DELIVERED' AND delivered_at IS NOT NULL)
            OR (status <> 'DELIVERED' AND delivered_at IS NULL)
        ),
    CONSTRAINT notification_deliveries_attempt_ts_check
        CHECK (last_attempt_at IS NULL OR last_attempt_at >= created_at),
    CONSTRAINT notification_deliveries_updated_after_created_check
        CHECK (updated_at >= created_at)
);

-- Monotonic safeguard: once DELIVERED, status and delivered_at cannot regress.
CREATE OR REPLACE FUNCTION app.enforce_notification_delivery_monotonic()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $mono$
BEGIN
    IF OLD.status = 'DELIVERED' THEN
        IF NEW.status IS DISTINCT FROM 'DELIVERED' THEN
            RAISE EXCEPTION 'Delivered notification state cannot regress (delivery_id=%)', OLD.delivery_id
                USING ERRCODE = 'P0001';
        END IF;
        IF NEW.delivered_at IS DISTINCT FROM OLD.delivered_at THEN
            RAISE EXCEPTION 'Immutable delivered_at cannot be modified after delivery (delivery_id=%)', OLD.delivery_id
                USING ERRCODE = 'P0001';
        END IF;
    END IF;
    IF NEW.delivery_id IS DISTINCT FROM OLD.delivery_id
       OR NEW.outbox_id IS DISTINCT FROM OLD.outbox_id
       OR NEW.channel IS DISTINCT FROM OLD.channel
       OR NEW.canonical_payload IS DISTINCT FROM OLD.canonical_payload
       OR NEW.payload_hash IS DISTINCT FROM OLD.payload_hash THEN
        RAISE EXCEPTION 'Immutable notification payload cannot be modified after creation'
            USING ERRCODE = 'P0001';
    END IF;
    RETURN NEW;
END;
$mono$;

DO $trig$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_trigger
        WHERE tgname = 'trg_notification_delivery_monotonic'
          AND tgrelid = 'app.notification_deliveries'::regclass
          AND NOT tgisinternal
    ) THEN
        CREATE TRIGGER trg_notification_delivery_monotonic
            BEFORE UPDATE ON app.notification_deliveries
            FOR EACH ROW
            EXECUTE FUNCTION app.enforce_notification_delivery_monotonic();
    END IF;
END;
$trig$;

-- ------------------------------------------------------------
-- E3. app.notification_delivery_attempts — Execution audit
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS app.notification_delivery_attempts (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    delivery_id text NOT NULL,
    attempt_number integer NOT NULL,
    started_at timestamptz NOT NULL,
    completed_at timestamptz NULL,
    result_status text NOT NULL,
    http_status integer NULL,
    error_code text NULL,
    callback_received_at timestamptz NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT notification_delivery_attempts_seq_key UNIQUE (delivery_id, attempt_number),
    CONSTRAINT notification_delivery_attempts_delivery_fkey
        FOREIGN KEY (delivery_id) REFERENCES app.notification_deliveries(delivery_id)
        ON DELETE RESTRICT ON UPDATE NO ACTION,
    CONSTRAINT notification_delivery_attempts_number_check
        CHECK (attempt_number >= 1 AND attempt_number <= 20),
    CONSTRAINT notification_delivery_attempts_result_status_check
        CHECK (
            result_status IN (
                'DISPATCHING',
                'AWAITING_CALLBACK',
                'RETRY_SCHEDULED',
                'RECONCILIATION_REQUIRED',
                'DELIVERED',
                'FAILED',
                'DEAD_LETTER',
                'CONFIG_ERROR'
            )
        ),
    CONSTRAINT notification_delivery_attempts_http_status_check
        CHECK (http_status IS NULL OR (http_status BETWEEN 100 AND 599)),
    CONSTRAINT notification_delivery_attempts_error_code_check
        CHECK (
            error_code IS NULL
            OR (length(trim(error_code)) BETWEEN 1 AND 64 AND error_code = trim(error_code))
        ),
    CONSTRAINT notification_delivery_attempts_completed_check
        CHECK (completed_at IS NULL OR completed_at >= started_at)
);

-- ------------------------------------------------------------
-- E4. app.notification_callback_receipts — Replay-safe receipts
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS app.notification_callback_receipts (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    delivery_id text NOT NULL,
    receipt_fingerprint text NOT NULL,
    reported_status text NOT NULL,
    callback_timestamp bigint NOT NULL,
    replay_flag boolean NOT NULL DEFAULT false,
    processing_outcome text NOT NULL,
    received_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT notification_callback_receipts_fingerprint_key UNIQUE (receipt_fingerprint),
    CONSTRAINT notification_callback_receipts_delivery_fkey
        FOREIGN KEY (delivery_id) REFERENCES app.notification_deliveries(delivery_id)
        ON DELETE RESTRICT ON UPDATE NO ACTION,
    CONSTRAINT notification_callback_receipts_fingerprint_check
        CHECK (receipt_fingerprint ~ '^[0-9a-f]{64}$'),
    CONSTRAINT notification_callback_receipts_reported_status_check
        CHECK (reported_status IN ('delivered', 'failed')),
    CONSTRAINT notification_callback_receipts_outcome_check
        CHECK (
            processing_outcome IN (
                'APPLIED',
                'DUPLICATE',
                'IGNORED_TERMINAL',
                'IGNORED_STALE',
                'UPGRADED_TO_DELIVERED',
                'RETRY_SCHEDULED',
                'DEAD_LETTERED'
            )
        )
);

-- ------------------------------------------------------------
-- E5. app.sla_alert_claims — Atomic deterministic SLA claims
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS app.sla_alert_claims (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    grievance_id uuid NOT NULL,
    deadline_at timestamptz NOT NULL,
    threshold text NOT NULL,
    outbox_id uuid NOT NULL,
    claimed_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT sla_alert_claims_unique_key UNIQUE (grievance_id, deadline_at, threshold),
    CONSTRAINT sla_alert_claims_grievance_fkey
        FOREIGN KEY (grievance_id) REFERENCES app.grievances(id)
        ON DELETE RESTRICT ON UPDATE NO ACTION,
    CONSTRAINT sla_alert_claims_outbox_fkey
        FOREIGN KEY (outbox_id) REFERENCES app.notification_outbox(id)
        ON DELETE RESTRICT ON UPDATE NO ACTION,
    CONSTRAINT sla_alert_claims_threshold_check
        CHECK (threshold IN ('warning', 'overdue'))
);

-- ------------------------------------------------------------
-- Indexes supporting due dispatch, leases, lookup & audit
-- ------------------------------------------------------------
CREATE INDEX IF NOT EXISTS notification_outbox_grievance_created_idx
    ON app.notification_outbox (grievance_id, created_at DESC, id);

CREATE INDEX IF NOT EXISTS notification_deliveries_due_dispatch_idx
    ON app.notification_deliveries (next_attempt_at, created_at, id)
    WHERE status IN ('PENDING', 'RETRY_PENDING');

CREATE INDEX IF NOT EXISTS notification_deliveries_expired_lease_idx
    ON app.notification_deliveries (lease_expires_at, id)
    WHERE status = 'PROCESSING';

CREATE INDEX IF NOT EXISTS notification_deliveries_awaiting_cb_idx
    ON app.notification_deliveries (last_attempt_at, id)
    WHERE status IN ('AWAITING_CALLBACK', 'RECONCILIATION_REQUIRED');

CREATE INDEX IF NOT EXISTS notification_deliveries_outbox_idx
    ON app.notification_deliveries (outbox_id, channel);

CREATE INDEX IF NOT EXISTS notification_delivery_attempts_delivery_idx
    ON app.notification_delivery_attempts (delivery_id, attempt_number DESC);

CREATE INDEX IF NOT EXISTS notification_callback_receipts_delivery_idx
    ON app.notification_callback_receipts (delivery_id, received_at DESC);

CREATE INDEX IF NOT EXISTS sla_alert_claims_outbox_idx
    ON app.sla_alert_claims (outbox_id);

-- ------------------------------------------------------------
-- E6. Row-Level Security & Least-Privilege Revocations
-- ------------------------------------------------------------
ALTER TABLE app.notification_outbox ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.notification_deliveries ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.notification_delivery_attempts ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.notification_callback_receipts ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.sla_alert_claims ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE app.notification_outbox FROM PUBLIC;
REVOKE ALL ON TABLE app.notification_deliveries FROM PUBLIC;
REVOKE ALL ON TABLE app.notification_delivery_attempts FROM PUBLIC;
REVOKE ALL ON TABLE app.notification_callback_receipts FROM PUBLIC;
REVOKE ALL ON TABLE app.sla_alert_claims FROM PUBLIC;
REVOKE ALL ON FUNCTION app.enforce_notification_delivery_monotonic() FROM PUBLIC;

DO $grants$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON TABLE app.notification_outbox FROM anon;
        REVOKE ALL ON TABLE app.notification_deliveries FROM anon;
        REVOKE ALL ON TABLE app.notification_delivery_attempts FROM anon;
        REVOKE ALL ON TABLE app.notification_callback_receipts FROM anon;
        REVOKE ALL ON TABLE app.sla_alert_claims FROM anon;
        REVOKE ALL ON FUNCTION app.enforce_notification_delivery_monotonic() FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON TABLE app.notification_outbox FROM authenticated;
        REVOKE ALL ON TABLE app.notification_deliveries FROM authenticated;
        REVOKE ALL ON TABLE app.notification_delivery_attempts FROM authenticated;
        REVOKE ALL ON TABLE app.notification_callback_receipts FROM authenticated;
        REVOKE ALL ON TABLE app.sla_alert_claims FROM authenticated;
        REVOKE ALL ON FUNCTION app.enforce_notification_delivery_monotonic() FROM authenticated;
    END IF;
END;
$grants$;

DO $drift$
DECLARE
    tbl_name text;
    missing_item text;
    expected_col record;
    expected_idx record;
BEGIN
    FOREACH tbl_name IN ARRAY ARRAY[
        'notification_outbox',
        'notification_deliveries',
        'notification_delivery_attempts',
        'notification_callback_receipts',
        'sla_alert_claims'
    ]
    LOOP
        IF NOT EXISTS (
            SELECT 1
            FROM pg_catalog.pg_class c
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'app'
              AND c.relname = tbl_name
              AND c.relkind IN ('r', 'p')
        ) THEN
            RAISE EXCEPTION 'Notification schema drift: missing table app.%', tbl_name;
        END IF;

        IF NOT EXISTS (
            SELECT 1
            FROM pg_catalog.pg_class c
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'app'
              AND c.relname = tbl_name
              AND c.relrowsecurity IS TRUE
        ) THEN
            RAISE EXCEPTION 'Notification schema drift: RLS disabled on app.%', tbl_name;
        END IF;

        IF NOT EXISTS (
            SELECT 1
            FROM pg_catalog.pg_constraint con
            JOIN pg_catalog.pg_class c ON c.oid = con.conrelid
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'app'
              AND c.relname = tbl_name
              AND con.contype = 'p'
              AND con.convalidated
        ) THEN
            RAISE EXCEPTION 'Notification schema drift: missing validated PK on app.%', tbl_name;
        END IF;

        IF EXISTS (
            SELECT 1
            FROM pg_catalog.pg_policies pol
            WHERE pol.schemaname = 'app'
              AND pol.tablename = tbl_name
              AND pol.roles && ARRAY['public', 'anon', 'authenticated']::name[]
        ) THEN
            RAISE EXCEPTION 'Notification schema drift: unexpected client RLS policy on app.%', tbl_name;
        END IF;
    END LOOP;

    FOR expected_col IN
        SELECT *
        FROM (
            VALUES
                ('notification_outbox', 'id', 'uuid', true),
                ('notification_outbox', 'event_id', 'text', true),
                ('notification_outbox', 'action_key', 'text', true),
                ('notification_outbox', 'grievance_id', 'uuid', false),
                ('notification_outbox', 'source_event_id', 'uuid', false),
                ('notification_outbox', 'event_type', 'text', true),
                ('notification_outbox', 'recipient_alias', 'text', true),
                ('notification_outbox', 'preferred_language', 'text', true),
                ('notification_outbox', 'template', 'text', true),
                ('notification_outbox', 'trace_id', 'text', true),
                ('notification_outbox', 'is_sensitive_masked', 'boolean', true),
                ('notification_outbox', 'created_at', 'timestamp with time zone', true),
                ('notification_outbox', 'updated_at', 'timestamp with time zone', true),
                ('notification_deliveries', 'id', 'uuid', true),
                ('notification_deliveries', 'delivery_id', 'text', true),
                ('notification_deliveries', 'outbox_id', 'uuid', true),
                ('notification_deliveries', 'channel', 'text', true),
                ('notification_deliveries', 'canonical_payload', 'text', true),
                ('notification_deliveries', 'payload_hash', 'text', true),
                ('notification_deliveries', 'status', 'text', true),
                ('notification_deliveries', 'attempt_count', 'integer', true),
                ('notification_deliveries', 'max_attempts', 'integer', true),
                ('notification_deliveries', 'next_attempt_at', 'timestamp with time zone', false),
                ('notification_deliveries', 'last_attempt_at', 'timestamp with time zone', false),
                ('notification_deliveries', 'lease_owner', 'text', false),
                ('notification_deliveries', 'lease_expires_at', 'timestamp with time zone', false),
                ('notification_deliveries', 'delivered_at', 'timestamp with time zone', false),
                ('notification_deliveries', 'last_error_code', 'text', false),
                ('notification_deliveries', 'created_at', 'timestamp with time zone', true),
                ('notification_deliveries', 'updated_at', 'timestamp with time zone', true),
                ('notification_delivery_attempts', 'id', 'uuid', true),
                ('notification_delivery_attempts', 'delivery_id', 'text', true),
                ('notification_delivery_attempts', 'attempt_number', 'integer', true),
                ('notification_delivery_attempts', 'started_at', 'timestamp with time zone', true),
                ('notification_delivery_attempts', 'completed_at', 'timestamp with time zone', false),
                ('notification_delivery_attempts', 'result_status', 'text', true),
                ('notification_delivery_attempts', 'http_status', 'integer', false),
                ('notification_delivery_attempts', 'error_code', 'text', false),
                ('notification_delivery_attempts', 'callback_received_at', 'timestamp with time zone', false),
                ('notification_delivery_attempts', 'created_at', 'timestamp with time zone', true),
                ('notification_callback_receipts', 'id', 'uuid', true),
                ('notification_callback_receipts', 'delivery_id', 'text', true),
                ('notification_callback_receipts', 'receipt_fingerprint', 'text', true),
                ('notification_callback_receipts', 'reported_status', 'text', true),
                ('notification_callback_receipts', 'callback_timestamp', 'bigint', true),
                ('notification_callback_receipts', 'replay_flag', 'boolean', true),
                ('notification_callback_receipts', 'processing_outcome', 'text', true),
                ('notification_callback_receipts', 'received_at', 'timestamp with time zone', true),
                ('sla_alert_claims', 'id', 'uuid', true),
                ('sla_alert_claims', 'grievance_id', 'uuid', true),
                ('sla_alert_claims', 'deadline_at', 'timestamp with time zone', true),
                ('sla_alert_claims', 'threshold', 'text', true),
                ('sla_alert_claims', 'outbox_id', 'uuid', true),
                ('sla_alert_claims', 'claimed_at', 'timestamp with time zone', true)
        ) AS cols(table_name, column_name, data_type, is_notnull)
    LOOP
        IF NOT EXISTS (
            SELECT 1
            FROM pg_catalog.pg_attribute a
            JOIN pg_catalog.pg_class c ON c.oid = a.attrelid
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'app'
              AND c.relname = expected_col.table_name
              AND a.attname = expected_col.column_name
              AND NOT a.attisdropped
              AND pg_catalog.format_type(a.atttypid, a.atttypmod) = expected_col.data_type
              AND a.attnotnull = expected_col.is_notnull
        ) THEN
            RAISE EXCEPTION 'Notification schema drift: column contract mismatch on app.%.%', expected_col.table_name, expected_col.column_name;
        END IF;
    END LOOP;

    SELECT req.conname INTO missing_item
    FROM (
        VALUES
            ('notification_outbox', 'notification_outbox_grievance_id_fkey', 'f'),
            ('notification_outbox', 'notification_outbox_source_event_id_fkey', 'f'),
            ('notification_deliveries', 'notification_deliveries_outbox_id_fkey', 'f'),
            ('notification_delivery_attempts', 'notification_delivery_attempts_delivery_fkey', 'f'),
            ('notification_callback_receipts', 'notification_callback_receipts_delivery_fkey', 'f'),
            ('sla_alert_claims', 'sla_alert_claims_grievance_fkey', 'f'),
            ('sla_alert_claims', 'sla_alert_claims_outbox_fkey', 'f'),
            ('notification_outbox', 'notification_outbox_event_id_key', 'u'),
            ('notification_outbox', 'notification_outbox_action_key_key', 'u'),
            ('notification_deliveries', 'notification_deliveries_delivery_id_key', 'u'),
            ('notification_deliveries', 'notification_deliveries_outbox_channel_key', 'u'),
            ('notification_delivery_attempts', 'notification_delivery_attempts_seq_key', 'u'),
            ('notification_callback_receipts', 'notification_callback_receipts_fingerprint_key', 'u'),
            ('sla_alert_claims', 'sla_alert_claims_unique_key', 'u'),
            ('notification_deliveries', 'notification_deliveries_delivered_consistency_check', 'c'),
            ('notification_deliveries', 'notification_deliveries_attempt_count_check', 'c'),
            ('notification_callback_receipts', 'notification_callback_receipts_outcome_check', 'c')
    ) AS req(tbl, conname, contype)
    WHERE NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_constraint con
        JOIN pg_catalog.pg_class c ON c.oid = con.conrelid
        JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'app'
          AND c.relname = req.tbl
          AND con.conname = req.conname
          AND con.contype = req.contype
          AND con.convalidated
          AND (req.contype <> 'f' OR con.confdeltype = 'r')
    )
    LIMIT 1;
    IF missing_item IS NOT NULL THEN
        RAISE EXCEPTION 'Notification schema drift: missing or invalid constraint %', missing_item;
    END IF;

    FOR expected_idx IN
        SELECT *
        FROM (
            VALUES
                ('notification_outbox', 'notification_outbox_grievance_created_idx'),
                ('notification_deliveries', 'notification_deliveries_due_dispatch_idx'),
                ('notification_deliveries', 'notification_deliveries_expired_lease_idx'),
                ('notification_deliveries', 'notification_deliveries_awaiting_cb_idx'),
                ('notification_deliveries', 'notification_deliveries_outbox_idx'),
                ('notification_delivery_attempts', 'notification_delivery_attempts_delivery_idx'),
                ('notification_callback_receipts', 'notification_callback_receipts_delivery_idx'),
                ('sla_alert_claims', 'sla_alert_claims_outbox_idx')
        ) AS idxs(tbl, idx_name)
    LOOP
        IF NOT EXISTS (
            SELECT 1
            FROM pg_catalog.pg_class idx
            JOIN pg_catalog.pg_index i ON i.indexrelid = idx.oid
            JOIN pg_catalog.pg_class tbl ON tbl.oid = i.indrelid
            JOIN pg_catalog.pg_namespace n ON n.oid = idx.relnamespace
            WHERE n.nspname = 'app'
              AND tbl.relname = expected_idx.tbl
              AND idx.relname = expected_idx.idx_name
              AND i.indisvalid
              AND i.indisready
        ) THEN
            RAISE EXCEPTION 'Notification schema drift: invalid or missing index app.% on %', expected_idx.idx_name, expected_idx.tbl;
        END IF;
    END LOOP;

    IF NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_trigger tg
        JOIN pg_catalog.pg_proc p ON p.oid = tg.tgfoid
        JOIN pg_catalog.pg_namespace pn ON pn.oid = p.pronamespace
        WHERE tg.tgrelid = 'app.notification_deliveries'::regclass
          AND tg.tgname = 'trg_notification_delivery_monotonic'
          AND NOT tg.tgisinternal
          AND tg.tgenabled <> 'D'
          AND pn.nspname = 'app'
          AND p.proname = 'enforce_notification_delivery_monotonic'
          AND NOT p.prosecdef
          AND 'search_path=pg_catalog' = ANY (COALESCE(p.proconfig, ARRAY[]::text[]))
    ) THEN
        RAISE EXCEPTION 'Notification schema drift: monotonic trigger or hardened function contract missing';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM (
            VALUES
                ('notification_outbox'),
                ('notification_deliveries'),
                ('notification_delivery_attempts'),
                ('notification_callback_receipts'),
                ('sla_alert_claims')
        ) AS t(tbl)
        JOIN pg_catalog.pg_roles r ON r.rolname IN ('anon', 'authenticated')
        WHERE pg_catalog.has_table_privilege(r.rolname, 'app.' || t.tbl, 'SELECT,INSERT,UPDATE,DELETE')
           OR pg_catalog.has_any_column_privilege(r.rolname, 'app.' || t.tbl, 'SELECT,INSERT,UPDATE')
    ) OR EXISTS (
        SELECT 1
        FROM pg_catalog.pg_roles r
        WHERE r.rolname IN ('anon', 'authenticated')
          AND pg_catalog.has_function_privilege(r.rolname, 'app.enforce_notification_delivery_monotonic()', 'EXECUTE')
    ) OR EXISTS (
        SELECT 1
        FROM information_schema.table_privileges tp
        WHERE tp.table_schema = 'app'
          AND tp.table_name IN (
              'notification_outbox',
              'notification_deliveries',
              'notification_delivery_attempts',
              'notification_callback_receipts',
              'sla_alert_claims'
          )
          AND tp.grantee IN ('PUBLIC', 'anon', 'authenticated')
    ) THEN
        RAISE EXCEPTION 'Notification schema drift: client role privileges detected on notification objects';
    END IF;
END;
$drift$;

COMMIT;
