-- Trusted local bootstrap fixture for Phase 5A disposable Docker grievance tests.
-- Provides synthetic schema and master data only; never use production credentials or data.

CREATE SCHEMA IF NOT EXISTS auth;
CREATE SCHEMA IF NOT EXISTS app;

CREATE TABLE IF NOT EXISTS app.test_environment_marker (
    marker text PRIMARY KEY
);

INSERT INTO app.test_environment_marker(marker)
VALUES ('nyay_grievance_test_v1')
ON CONFLICT DO NOTHING;

CREATE TABLE IF NOT EXISTS auth.users (
    id uuid PRIMARY KEY,
    email text,
    raw_user_meta_data jsonb DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now()
);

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

CREATE TABLE IF NOT EXISTS app.talukas (
    name text PRIMARY KEY,
    CONSTRAINT talukas_name_check CHECK (length(trim(name)) > 0)
);

CREATE TABLE IF NOT EXISTS app.department_directory (
    department_id text PRIMARY KEY,
    department_name text UNIQUE NOT NULL,
    service_scope text NOT NULL,
    jurisdiction_type text NOT NULL,
    jurisdiction_mapping text NOT NULL,
    contact_email_demo text,
    contact_channel text,
    mock_webhook_id text,
    is_real_contact boolean NOT NULL CHECK (is_real_contact = false),
    notes text
);

CREATE TABLE IF NOT EXISTS app.grievance_category_master (
    category_id text PRIMARY KEY,
    category text NOT NULL,
    subcategory text NOT NULL,
    responsible_department_id text NOT NULL REFERENCES app.department_directory(department_id) ON DELETE NO ACTION ON UPDATE NO ACTION,
    responsible_department text NOT NULL,
    default_assignee text NOT NULL,
    sla_days integer NOT NULL CHECK (sla_days > 0),
    sensitive boolean NOT NULL,
    identity_hiding boolean NOT NULL,
    default_priority text NOT NULL,
    auto_resolution_allowed boolean NOT NULL,
    policy_note text NOT NULL
);

CREATE TABLE IF NOT EXISTS app.mock_grievance_history (
    grievance_id text PRIMARY KEY
);

INSERT INTO app.talukas (name)
VALUES
    ('Nanded'),
    ('Ardhapur'),
    ('Mudkhed'),
    ('Bhokar'),
    ('Biloli'),
    ('Degloor'),
    ('Kandhar'),
    ('Loha'),
    ('Naigaon'),
    ('Hadgaon'),
    ('Kinwat'),
    ('Mahur'),
    ('Dharmabad'),
    ('Umri'),
    ('Himayatnagar'),
    ('Mukhed')
ON CONFLICT DO NOTHING;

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
    CASE i
        WHEN 1 THEN 'Public Works Department'
        WHEN 2 THEN 'Water Supply Department'
        WHEN 3 THEN 'Sanitation Department'
        WHEN 4 THEN 'Public Health Department'
        WHEN 5 THEN 'Electricity Distribution Department'
        WHEN 16 THEN 'Police / Public Safety Liaison'
        WHEN 17 THEN 'District Women Support Cell'
        WHEN 18 THEN 'District Child Protection Unit'
        WHEN 19 THEN 'Disaster Management Cell'
        WHEN 20 THEN 'District Grievance Coordination Cell'
        ELSE 'Synthetic Department ' || i
    END,
    'Synthetic District Scope ' || i,
    'District-wide',
    'All 16 sample talukas: Nanded; Ardhapur; Mudkhed; Bhokar; Biloli; Degloor; Kandhar; Loha; Naigaon; Hadgaon; Kinwat; Mahur; Dharmabad; Umri; Himayatnagar; Mukhed',
    'demo-dept-' || i || '@example.invalid',
    'Mock webhook',
    'MOCK-WEBHOOK-D' || lpad(i::text, 3, '0'),
    false,
    'Synthetic local grievance test department'
FROM generate_series(1, 20) AS i
ON CONFLICT DO NOTHING;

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
VALUES
    ('C001', 'Roads and Infrastructure', 'Potholes / damaged roads', 'D001', 'Public Works Department', 'Public Works Department - Duty Officer (Demo)', 5, false, false, 'HIGH', true, 'Synthetic policy note'),
    ('C002', 'Roads and Infrastructure', 'Footpath / sidewalk damage', 'D001', 'Public Works Department', 'Public Works Department - Duty Officer (Demo)', 7, false, false, 'MEDIUM', true, 'Synthetic policy note'),
    ('C003', 'Water Supply', 'Pipeline leakage', 'D002', 'Water Supply Department', 'Water Supply Department - Duty Officer (Demo)', 3, false, false, 'HIGH', true, 'Synthetic policy note'),
    ('C004', 'Water Supply', 'Irregular water supply', 'D002', 'Water Supply Department', 'Water Supply Department - Duty Officer (Demo)', 5, false, false, 'MEDIUM', true, 'Synthetic policy note'),
    ('C005', 'Water Supply', 'Water quality concern', 'D002', 'Water Supply Department', 'Water Supply Department - Duty Officer (Demo)', 2, false, false, 'HIGH', true, 'Synthetic policy note'),
    ('C006', 'Sanitation and Waste', 'Missed waste collection', 'D003', 'Sanitation Department', 'Sanitation Department - Duty Officer (Demo)', 2, false, false, 'MEDIUM', true, 'Synthetic policy note'),
    ('C007', 'Sanitation and Waste', 'Open dumping / litter', 'D003', 'Sanitation Department', 'Sanitation Department - Duty Officer (Demo)', 4, false, false, 'MEDIUM', true, 'Synthetic policy note'),
    ('C008', 'Drainage and Flooding', 'Blocked drainage', 'D003', 'Sanitation Department', 'Sanitation Department - Duty Officer (Demo)', 2, false, false, 'HIGH', true, 'Synthetic policy note'),
    ('C009', 'Street Lighting and Electricity', 'Streetlight not working', 'D005', 'Electricity Distribution Department', 'Electricity Distribution Department - Duty Officer (Demo)', 5, false, false, 'MEDIUM', true, 'Synthetic policy note'),
    ('C010', 'Street Lighting and Electricity', 'Exposed wire / electrical hazard', 'D005', 'Electricity Distribution Department', 'Electricity Distribution Department - Duty Officer (Demo)', 1, true, true, 'CRITICAL', false, 'Mandatory human review; never auto-close.'),
    ('C011', 'Public Health Services', 'Public health centre facility issue', 'D004', 'Public Health Department', 'Public Health Department - Duty Officer (Demo)', 5, false, false, 'MEDIUM', true, 'Synthetic policy note'),
    ('C012', 'Public Health Services', 'Unsafe public sanitation condition', 'D004', 'Public Health Department', 'Public Health Department - Duty Officer (Demo)', 2, false, false, 'HIGH', true, 'Synthetic policy note'),
    ('C013', 'Revenue and Land Records', 'Delayed certificate / record service', 'D006', 'Synthetic Department 6', 'Dept 6 - Duty Officer (Demo)', 10, false, false, 'LOW', true, 'Synthetic policy note'),
    ('C014', 'Revenue and Land Records', 'Land record correction request', 'D006', 'Synthetic Department 6', 'Dept 6 - Duty Officer (Demo)', 15, false, false, 'MEDIUM', true, 'Synthetic policy note'),
    ('C015', 'Rural Civic Services', 'Gram panchayat service issue', 'D007', 'Synthetic Department 7', 'Dept 7 - Duty Officer (Demo)', 7, false, false, 'MEDIUM', true, 'Synthetic policy note'),
    ('C016', 'Municipal Civic Services', 'Public park / public space maintenance', 'D008', 'Synthetic Department 8', 'Dept 8 - Duty Officer (Demo)', 7, false, false, 'LOW', true, 'Synthetic policy note'),
    ('C017', 'Women and Child Welfare', 'Women safety / harassment concern', 'D017', 'District Women Support Cell', 'District Women Support Cell - Duty Officer (Demo)', 1, true, true, 'CRITICAL', false, 'Mandatory human review; never auto-close.'),
    ('C018', 'Women and Child Welfare', 'Child safety / protection concern', 'D018', 'District Child Protection Unit', 'District Child Protection Unit - Duty Officer (Demo)', 1, true, true, 'CRITICAL', false, 'Mandatory human review; never auto-close.'),
    ('C019', 'Social Welfare', 'Welfare scheme application delay', 'D010', 'Synthetic Department 10', 'Dept 10 - Duty Officer (Demo)', 10, false, false, 'MEDIUM', true, 'Synthetic policy note'),
    ('C020', 'Education', 'Government school infrastructure issue', 'D011', 'Synthetic Department 11', 'Dept 11 - Duty Officer (Demo)', 7, false, false, 'MEDIUM', true, 'Synthetic policy note'),
    ('C021', 'Transport', 'Bus stop / public transport facility issue', 'D012', 'Synthetic Department 12', 'Dept 12 - Duty Officer (Demo)', 5, false, false, 'MEDIUM', true, 'Synthetic policy note'),
    ('C022', 'Agriculture', 'Agricultural extension service request', 'D013', 'Synthetic Department 13', 'Dept 13 - Duty Officer (Demo)', 7, false, false, 'MEDIUM', true, 'Synthetic policy note'),
    ('C023', 'Agriculture', 'Irrigation support / canal maintenance', 'D013', 'Synthetic Department 13', 'Dept 13 - Duty Officer (Demo)', 5, false, false, 'HIGH', true, 'Synthetic policy note'),
    ('C024', 'Animal Husbandry', 'Veterinary service access issue', 'D014', 'Synthetic Department 14', 'Dept 14 - Duty Officer (Demo)', 3, false, false, 'MEDIUM', true, 'Synthetic policy note'),
    ('C025', 'Food and Civil Supplies', 'Ration shop service grievance', 'D015', 'Synthetic Department 15', 'Dept 15 - Duty Officer (Demo)', 7, false, false, 'MEDIUM', true, 'Synthetic policy note'),
    ('C026', 'Public Safety', 'Threat / immediate public safety concern', 'D016', 'Police / Public Safety Liaison', 'Police / Public Safety Liaison - Duty Officer (Demo)', 1, true, true, 'CRITICAL', false, 'Mandatory human review; never auto-close.'),
    ('C027', 'Disaster Management', 'Localised flooding / storm damage', 'D019', 'Disaster Management Cell', 'Disaster Management Cell - Duty Officer (Demo)', 1, false, false, 'CRITICAL', true, 'Synthetic policy note'),
    ('C028', 'District Coordination', 'Complaint routed to wrong department', 'D020', 'District Grievance Coordination Cell', 'District Grievance Coordination Cell - Duty Officer (Demo)', 3, false, false, 'LOW', true, 'Synthetic policy note'),
    ('C029', 'District Coordination', 'Repeated unresolved civic issue', 'D020', 'District Grievance Coordination Cell', 'District Grievance Coordination Cell - Duty Officer (Demo)', 5, false, false, 'HIGH', true, 'Synthetic policy note'),
    ('C030', 'Public Health Services', 'Confidential medical-service access concern', 'D004', 'Public Health Department', 'Public Health Department - Duty Officer (Demo)', 3, true, true, 'HIGH', false, 'Mandatory human review; never auto-close.')
ON CONFLICT DO NOTHING;

INSERT INTO app.mock_grievance_history (grievance_id)
SELECT 'H' || lpad(i::text, 4, '0')
FROM generate_series(1, 800) AS i
ON CONFLICT DO NOTHING;
