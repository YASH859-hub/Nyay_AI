-- Disposable Phase 6 PostgreSQL 17 extension + pgvector + full history test bootstrap.
-- Runs AFTER init_grievance_test.sql inside disposable CI/test databases ONLY.
-- Never run on hosted Supabase.

CREATE SCHEMA IF NOT EXISTS extensions;
CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA extensions;

ALTER TABLE app.mock_grievance_history
    ADD COLUMN IF NOT EXISTS complaint_text text,
    ADD COLUMN IF NOT EXISTS category_id text,
    ADD COLUMN IF NOT EXISTS category text,
    ADD COLUMN IF NOT EXISTS subcategory text,
    ADD COLUMN IF NOT EXISTS department_id text,
    ADD COLUMN IF NOT EXISTS broad_location_taluka text,
    ADD COLUMN IF NOT EXISTS broad_location_locality text,
    ADD COLUMN IF NOT EXISTS submission_date date,
    ADD COLUMN IF NOT EXISTS resolution_date date,
    ADD COLUMN IF NOT EXISTS status text,
    ADD COLUMN IF NOT EXISTS resolution_text text,
    ADD COLUMN IF NOT EXISTS citizen_feedback text,
    ADD COLUMN IF NOT EXISTS priority text,
    ADD COLUMN IF NOT EXISTS sla_days integer,
    ADD COLUMN IF NOT EXISTS sensitive boolean,
    ADD COLUMN IF NOT EXISTS identity_hiding boolean,
    ADD COLUMN IF NOT EXISTS resolution_actor text,
    ADD COLUMN IF NOT EXISTS ai_auto_closed boolean,
    ADD COLUMN IF NOT EXISTS data_origin text;

UPDATE app.mock_grievance_history AS h
SET
    complaint_text = COALESCE(
        h.complaint_text,
        'Synthetic historical grievance record ' || h.grievance_id || ' for Phase 6 test fixture.'
    ),
    category_id = COALESCE(h.category_id, CASE WHEN (substring(h.grievance_id from 2)::integer % 10) = 0 THEN 'C010' ELSE 'C003' END),
    category = COALESCE(
        h.category,
        CASE WHEN (substring(h.grievance_id from 2)::integer % 10) = 0 THEN 'Street Lighting and Electricity' ELSE 'Water Supply' END
    ),
    subcategory = COALESCE(
        h.subcategory,
        CASE WHEN (substring(h.grievance_id from 2)::integer % 10) = 0 THEN 'Exposed wire / electrical hazard' ELSE 'Pipeline leakage' END
    ),
    department_id = COALESCE(
        h.department_id,
        CASE WHEN (substring(h.grievance_id from 2)::integer % 10) = 0 THEN 'D005' ELSE 'D002' END
    ),
    broad_location_taluka = COALESCE(h.broad_location_taluka, 'Hadgaon'),
    broad_location_locality = COALESCE(h.broad_location_locality, 'Main Chowk'),
    submission_date = COALESCE(h.submission_date, DATE '2026-01-10'),
    resolution_date = COALESCE(h.resolution_date, DATE '2026-01-13'),
    status = COALESCE(h.status, 'COMPLETED'),
    resolution_text = COALESCE(h.resolution_text, 'Synthetic historical resolution completed after field inspection.'),
    citizen_feedback = COALESCE(h.citizen_feedback, 'Synthetic feedback resolved'),
    priority = COALESCE(
        h.priority,
        CASE WHEN (substring(h.grievance_id from 2)::integer % 10) = 0 THEN 'CRITICAL' ELSE 'HIGH' END
    ),
    sla_days = COALESCE(h.sla_days, CASE WHEN (substring(h.grievance_id from 2)::integer % 10) = 0 THEN 1 ELSE 3 END),
    sensitive = COALESCE(h.sensitive, (substring(h.grievance_id from 2)::integer % 10) = 0),
    identity_hiding = COALESCE(h.identity_hiding, (substring(h.grievance_id from 2)::integer % 10) = 0),
    resolution_actor = COALESCE(h.resolution_actor, 'Synthetic Officer'),
    ai_auto_closed = COALESCE(h.ai_auto_closed, false),
    data_origin = COALESCE(h.data_origin, 'SYNTHETIC_DEMO');

ALTER TABLE app.mock_grievance_history
    ALTER COLUMN complaint_text SET NOT NULL,
    ALTER COLUMN category_id SET NOT NULL,
    ALTER COLUMN category SET NOT NULL,
    ALTER COLUMN subcategory SET NOT NULL,
    ALTER COLUMN department_id SET NOT NULL,
    ALTER COLUMN broad_location_taluka SET NOT NULL,
    ALTER COLUMN submission_date SET NOT NULL,
    ALTER COLUMN status SET NOT NULL,
    ALTER COLUMN priority SET NOT NULL,
    ALTER COLUMN sla_days SET NOT NULL,
    ALTER COLUMN sensitive SET NOT NULL,
    ALTER COLUMN identity_hiding SET NOT NULL,
    ALTER COLUMN ai_auto_closed SET NOT NULL,
    ALTER COLUMN data_origin SET NOT NULL;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_constraint
        WHERE conrelid = 'app.mock_grievance_history'::regclass
          AND conname = 'mock_grievance_history_data_origin_check'
    ) THEN
        ALTER TABLE app.mock_grievance_history
            ADD CONSTRAINT mock_grievance_history_data_origin_check CHECK (data_origin = 'SYNTHETIC_DEMO');
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_constraint
        WHERE conrelid = 'app.mock_grievance_history'::regclass
          AND conname = 'mock_grievance_history_sla_days_check'
    ) THEN
        ALTER TABLE app.mock_grievance_history
            ADD CONSTRAINT mock_grievance_history_sla_days_check CHECK (sla_days > 0);
    END IF;
END;
$$;
