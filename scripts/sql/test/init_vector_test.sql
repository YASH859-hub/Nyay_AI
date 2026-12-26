-- Disposable local PostgreSQL 17 + pgvector fixture for Phase 4A.1 tests.
-- Installs pgvector inside the dedicated `extensions` schema to match Supabase
-- extension placement and mirrors reference-table schemas and policy counts.

CREATE SCHEMA IF NOT EXISTS extensions;
CREATE SCHEMA IF NOT EXISTS app;

CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA extensions;

CREATE TABLE IF NOT EXISTS app.test_environment_marker (
    marker text PRIMARY KEY
);

INSERT INTO app.test_environment_marker(marker)
VALUES ('nyay_vector_test_v1')
ON CONFLICT DO NOTHING;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'anon') THEN
        CREATE ROLE anon NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'authenticated') THEN
        CREATE ROLE authenticated NOLOGIN;
    END IF;
END;
$$;

CREATE TABLE IF NOT EXISTS app.department_directory (
    department_id text PRIMARY KEY,
    department_name text UNIQUE NOT NULL,
    service_scope text NOT NULL,
    jurisdiction_type text NOT NULL,
    jurisdiction_mapping text NOT NULL,
    contact_email_demo text,
    contact_channel text,
    mock_webhook_id text,
    is_real_contact boolean NOT NULL,
    notes text,
    CONSTRAINT department_directory_is_real_contact_check CHECK (is_real_contact = false)
);

CREATE TABLE IF NOT EXISTS app.grievance_category_master (
    category_id text PRIMARY KEY,
    category text NOT NULL,
    subcategory text NOT NULL,
    responsible_department_id text NOT NULL
        REFERENCES app.department_directory(department_id)
        ON DELETE NO ACTION ON UPDATE NO ACTION,
    responsible_department text NOT NULL,
    default_assignee text NOT NULL,
    sla_days integer NOT NULL,
    sensitive boolean NOT NULL,
    identity_hiding boolean NOT NULL,
    default_priority text NOT NULL,
    auto_resolution_allowed boolean NOT NULL,
    policy_note text NOT NULL,
    CONSTRAINT grievance_category_master_sla_days_check CHECK (sla_days > 0)
);

CREATE TABLE IF NOT EXISTS app.talukas (
    name text PRIMARY KEY,
    CONSTRAINT talukas_name_check CHECK (length(trim(name)) > 0)
);

CREATE TABLE IF NOT EXISTS app.mock_grievance_history (
    grievance_id text PRIMARY KEY,
    complaint_text text NOT NULL,
    category_id text NOT NULL
        REFERENCES app.grievance_category_master(category_id)
        ON DELETE NO ACTION ON UPDATE NO ACTION,
    category text NOT NULL,
    subcategory text NOT NULL,
    department_id text NOT NULL
        REFERENCES app.department_directory(department_id)
        ON DELETE NO ACTION ON UPDATE NO ACTION,
    broad_location_taluka text NOT NULL
        REFERENCES app.talukas(name)
        ON DELETE NO ACTION ON UPDATE NO ACTION,
    broad_location_locality text,
    submission_date date NOT NULL,
    resolution_date date,
    status text NOT NULL,
    resolution_text text,
    citizen_feedback text,
    priority text NOT NULL,
    sla_days integer NOT NULL,
    sensitive boolean NOT NULL,
    identity_hiding boolean NOT NULL,
    resolution_actor text,
    ai_auto_closed boolean NOT NULL,
    data_origin text NOT NULL,
    CONSTRAINT mock_grievance_history_check
        CHECK (resolution_date IS NULL OR resolution_date >= submission_date),
    CONSTRAINT mock_grievance_history_data_origin_check
        CHECK (data_origin = 'SYNTHETIC_DEMO'),
    CONSTRAINT mock_grievance_history_sla_days_check
        CHECK (sla_days > 0)
);

CREATE INDEX IF NOT EXISTS history_category_date
    ON app.mock_grievance_history (category_id, resolution_date);

CREATE INDEX IF NOT EXISTS history_department
    ON app.mock_grievance_history (department_id);

ALTER TABLE app.department_directory ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.grievance_category_master ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.talukas ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.mock_grievance_history ENABLE ROW LEVEL SECURITY;

-- 20 synthetic departments
INSERT INTO app.department_directory (
    department_id,
    department_name,
    service_scope,
    jurisdiction_type,
    jurisdiction_mapping,
    contact_email_demo,
    contact_channel,
    mock_webhook_id,
    is_real_contact,
    notes
)
SELECT
    'D' || lpad(i::text, 3, '0'),
    'Synthetic Department ' || i,
    'District',
    'District-wide',
    'All 16 talukas',
    'demo-' || i || '@example.invalid',
    'synthetic-channel-' || i,
    'mock-webhook-' || i,
    false,
    'Synthetic placeholder note ' || i
FROM generate_series(1, 20) AS i
ON CONFLICT DO NOTHING;

-- 30 synthetic categories: 5 sensitive (C021..C025), 5 identity-hiding (C026..C030)
INSERT INTO app.grievance_category_master (
    category_id,
    category,
    subcategory,
    responsible_department_id,
    responsible_department,
    default_assignee,
    sla_days,
    sensitive,
    identity_hiding,
    default_priority,
    auto_resolution_allowed,
    policy_note
)
SELECT
    'C' || lpad(i::text, 3, '0'),
    'Synthetic Category ' || ((i - 1) / 3 + 1),
    'Synthetic Subcategory ' || i,
    'D' || lpad(((i - 1) % 20 + 1)::text, 3, '0'),
    'Synthetic Department ' || ((i - 1) % 20 + 1),
    'Synthetic Officer ' || i,
    5 + (i % 10),
    (i BETWEEN 21 AND 25),
    (i BETWEEN 26 AND 30),
    CASE WHEN i % 4 = 0 THEN 'HIGH' WHEN i % 2 = 0 THEN 'MEDIUM' ELSE 'LOW' END,
    (i <= 10),
    'Synthetic policy note ' || i
FROM generate_series(1, 30) AS i
ON CONFLICT DO NOTHING;

-- 16 synthetic talukas
INSERT INTO app.talukas (name)
SELECT 'Synthetic Taluka ' || i
FROM generate_series(1, 16) AS i
ON CONFLICT DO NOTHING;

-- 800 synthetic historical grievances:
-- 496 completed (324 late, 172 within SLA), 304 incomplete
INSERT INTO app.mock_grievance_history (
    grievance_id,
    complaint_text,
    category_id,
    category,
    subcategory,
    department_id,
    broad_location_taluka,
    broad_location_locality,
    submission_date,
    resolution_date,
    status,
    resolution_text,
    citizen_feedback,
    priority,
    sla_days,
    sensitive,
    identity_hiding,
    resolution_actor,
    ai_auto_closed,
    data_origin
)
SELECT
    'H' || lpad(i::text, 4, '0'),
    'Synthetic complaint description ' || i,
    c.category_id,
    c.category,
    c.subcategory,
    c.responsible_department_id,
    'Synthetic Taluka ' || ((i - 1) % 16 + 1),
    'Synthetic Locality ' || ((i - 1) % 8 + 1),
    date '2026-01-01' + ((i - 1) % 60),
    CASE
        WHEN i <= 172 THEN date '2026-01-01' + ((i - 1) % 60) + 2
        WHEN i <= 496 THEN date '2026-01-01' + ((i - 1) % 60) + c.sla_days + 3
        ELSE NULL
    END,
    CASE WHEN i <= 496 THEN 'RESOLVED' ELSE 'IN_PROGRESS' END,
    CASE WHEN i <= 496 THEN 'Synthetic resolution summary ' || i ELSE NULL END,
    CASE WHEN i <= 496 THEN 'Synthetic citizen feedback ' || i ELSE NULL END,
    c.default_priority,
    c.sla_days,
    c.sensitive,
    c.identity_hiding,
    CASE WHEN i <= 496 THEN 'HUMAN_OFFICER' ELSE NULL END,
    false,
    'SYNTHETIC_DEMO'
FROM generate_series(1, 800) AS i
JOIN app.grievance_category_master AS c
  ON c.category_id = 'C' || lpad(((i - 1) % 30 + 1)::text, 3, '0')
ON CONFLICT DO NOTHING;
