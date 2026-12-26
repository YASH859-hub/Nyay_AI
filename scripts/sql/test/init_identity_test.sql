CREATE SCHEMA IF NOT EXISTS auth;
CREATE SCHEMA IF NOT EXISTS app;

CREATE TABLE IF NOT EXISTS app.test_environment_marker (
    marker text PRIMARY KEY
);

INSERT INTO app.test_environment_marker(marker)
VALUES ('nyay_identity_test_v1')
ON CONFLICT DO NOTHING;

CREATE TABLE IF NOT EXISTS auth.users (
    id uuid PRIMARY KEY
);

CREATE ROLE anon NOLOGIN;
CREATE ROLE authenticated NOLOGIN;

CREATE TABLE IF NOT EXISTS app.department_directory (
    department_id text PRIMARY KEY,
    department_name text NOT NULL,
    service_scope text NOT NULL
);

CREATE TABLE IF NOT EXISTS app.grievance_category_master (
    category_id text PRIMARY KEY,
    responsible_department_id text REFERENCES app.department_directory(department_id)
);

CREATE TABLE IF NOT EXISTS app.mock_grievance_history (
    grievance_id text PRIMARY KEY
);

CREATE TABLE IF NOT EXISTS app.talukas (
    name text PRIMARY KEY
);

INSERT INTO app.department_directory (department_id, department_name, service_scope)
SELECT
    'D' || lpad(i::text, 3, '0'),
    'Synthetic Department ' || i,
    'District'
FROM generate_series(1,20) AS i
ON CONFLICT DO NOTHING;


INSERT INTO app.grievance_category_master (
    category_id,
    responsible_department_id
)
SELECT
    'C' || lpad(i::text, 3, '0'),
    'D' || lpad(((i - 1) % 20 + 1)::text, 3, '0')
FROM generate_series(1,30) AS i
ON CONFLICT DO NOTHING;

INSERT INTO app.mock_grievance_history (grievance_id)
SELECT 'H' || lpad(i::text, 4, '0')
FROM generate_series(1,800) AS i
ON CONFLICT DO NOTHING;

INSERT INTO app.talukas (name)
SELECT 'Synthetic Taluka ' || i
FROM generate_series(1,16) AS i
ON CONFLICT DO NOTHING;
