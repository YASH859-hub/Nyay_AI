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
            RAISE EXCEPTION 'Delivered notification state cannot regress (delivery_id=%)', OLD.delivery_id;
        END IF;
        NEW.delivered_at := COALESCE(NEW.delivered_at, OLD.delivered_at);
    END IF;
    IF NEW.canonical_payload IS DISTINCT FROM OLD.canonical_payload
       OR NEW.payload_hash IS DISTINCT FROM OLD.payload_hash THEN
        RAISE EXCEPTION 'Immutable notification payload cannot be modified after creation';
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

COMMIT;
