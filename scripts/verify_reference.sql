-- Read-only checks for the Supabase app schema.
-- Run only with an authorized database role; this file contains no mutations.

-- Schema and reference table existence
SELECT schema_name
FROM information_schema.schemata
WHERE schema_name = 'app';

SELECT table_name, to_regclass(format('%I.%I', 'app', table_name)) AS qualified_table
FROM (VALUES
    ('department_directory'),
    ('grievance_category_master'),
    ('mock_grievance_history'),
    ('talukas')
) AS expected(table_name);

-- Reference row counts
SELECT 'app.department_directory' AS table_name, COUNT(*) AS row_count
FROM app.department_directory
UNION ALL
SELECT 'app.grievance_category_master', COUNT(*)
FROM app.grievance_category_master
UNION ALL
SELECT 'app.mock_grievance_history', COUNT(*)
FROM app.mock_grievance_history
UNION ALL
SELECT 'app.talukas', COUNT(*)
FROM app.talukas;

-- pgvector version
SELECT extname, extversion
FROM pg_extension
WHERE extname = 'vector';

-- RLS status for each reference table
SELECT n.nspname AS schema_name, c.relname AS table_name, c.relrowsecurity AS rls_enabled
FROM pg_class AS c
JOIN pg_namespace AS n ON n.oid = c.relnamespace
WHERE n.nspname = 'app'
  AND c.relname IN (
      'department_directory',
      'grievance_category_master',
      'mock_grievance_history',
      'talukas'
  )
ORDER BY c.relname;

-- Foreign-key integrity
SELECT COUNT(*) AS broken_category_department_references
FROM app.grievance_category_master AS c
LEFT JOIN app.department_directory AS d
  ON d.department_id = c.responsible_department_id
WHERE d.department_id IS NULL;

SELECT COUNT(*) AS broken_history_category_references
FROM app.mock_grievance_history AS h
LEFT JOIN app.grievance_category_master AS c ON c.category_id = h.category_id
WHERE c.category_id IS NULL;

SELECT COUNT(*) AS broken_history_department_references
FROM app.mock_grievance_history AS h
LEFT JOIN app.department_directory AS d ON d.department_id = h.department_id
WHERE d.department_id IS NULL;

SELECT COUNT(*) AS broken_history_taluka_references
FROM app.mock_grievance_history AS h
WHERE h.broad_location_taluka IS NOT NULL
  AND NOT EXISTS (
      SELECT 1
      FROM app.talukas AS t
      WHERE lower(btrim(CAST(t.name AS text))) =
            lower(btrim(h.broad_location_taluka))
  );

-- Category policy distribution and SLA integrity
SELECT COUNT(*) AS total_categories,
       COUNT(*) FILTER (WHERE sensitive) AS sensitive_categories,
       COUNT(*) FILTER (WHERE identity_hiding) AS identity_hiding_categories,
       COUNT(*) FILTER (WHERE auto_resolution_allowed) AS auto_resolution_allowed,
       COUNT(*) FILTER (WHERE NOT auto_resolution_allowed) AS auto_resolution_prohibited
FROM app.grievance_category_master;

SELECT COUNT(*) AS invalid_sla_values
FROM app.grievance_category_master
WHERE sla_days IS NULL OR sla_days <= 0;
