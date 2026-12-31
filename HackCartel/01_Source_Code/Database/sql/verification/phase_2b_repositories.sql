-- Phase 2B repository verification. Every statement is read-only.

-- 01. Dynamic reference/history row counts.
SELECT 'departments' AS table_name, COUNT(*) AS row_count
FROM app.department_directory
UNION ALL
SELECT 'categories', COUNT(*) FROM app.grievance_category_master
UNION ALL
SELECT 'talukas', COUNT(*) FROM app.talukas
UNION ALL
SELECT 'history', COUNT(*) FROM app.mock_grievance_history;

-- 02. Safe department directory projection (intentionally excludes contact fields).
SELECT department_id, department_name, service_scope,
       jurisdiction_type, jurisdiction_mapping, is_real_contact
FROM app.department_directory
ORDER BY department_id
LIMIT 10;

-- 03. Category-to-department relationship resolution.
SELECT c.category_id, c.responsible_department_id, d.department_name
FROM app.grievance_category_master AS c
JOIN app.department_directory AS d
  ON d.department_id = c.responsible_department_id
ORDER BY c.category_id
LIMIT 20;

-- 04. Category policy flag totals.
SELECT COUNT(*) AS categories,
       COUNT(*) FILTER (WHERE sensitive) AS sensitive,
       COUNT(*) FILTER (WHERE identity_hiding) AS identity_hiding,
       COUNT(*) FILTER (WHERE auto_resolution_allowed) AS auto_resolution_allowed
FROM app.grievance_category_master;

-- 05. Sensitive categories (master policy flags only).
SELECT category_id, sensitive, identity_hiding
FROM app.grievance_category_master
WHERE sensitive
ORDER BY category_id;

-- 06. Identity-hiding categories (master policy flags only).
SELECT category_id, sensitive, identity_hiding
FROM app.grievance_category_master
WHERE identity_hiding
ORDER BY category_id;

-- 07. Preliminary eligibility only; not an action authorization.
SELECT category_id, auto_resolution_allowed, sensitive, identity_hiding
FROM app.grievance_category_master
WHERE auto_resolution_allowed
  AND NOT sensitive
  AND NOT identity_hiding
ORDER BY category_id;

-- 08. Normalized taluka master lookup example.
SELECT name
FROM app.talukas
WHERE lower(btrim(name)) = lower(btrim((SELECT name FROM app.talukas ORDER BY name LIMIT 1)));

-- 09. Taluka-to-department jurisdiction metadata, with no contact fields.
SELECT department_id, jurisdiction_type, jurisdiction_mapping
FROM app.department_directory
ORDER BY department_id
LIMIT 20;

-- 10. Historical completion totals.
SELECT COUNT(*) AS total,
       COUNT(*) FILTER (WHERE resolution_date IS NOT NULL) AS completed,
       COUNT(*) FILTER (WHERE resolution_date IS NULL) AS incomplete
FROM app.mock_grievance_history;

-- 11. Independent SLA aggregates.
SELECT COUNT(*) FILTER (WHERE resolution_date IS NOT NULL) AS completed,
       COUNT(*) FILTER (
           WHERE resolution_date IS NOT NULL
             AND resolution_date - submission_date > sla_days
       ) AS late,
       COUNT(*) FILTER (
           WHERE resolution_date IS NOT NULL
             AND resolution_date - submission_date <= sla_days
       ) AS within_sla,
       CAST(
           COUNT(*) FILTER (
               WHERE resolution_date IS NOT NULL
                 AND resolution_date - submission_date > sla_days
           ) * 100.00
           / NULLIF(COUNT(*) FILTER (WHERE resolution_date IS NOT NULL), 0)
           AS NUMERIC(5, 2)
       ) AS breach_percentage
FROM app.mock_grievance_history;

-- 12. Historical distribution by department (aggregate only).
SELECT department_id, COUNT(*) AS history_count
FROM app.mock_grievance_history
GROUP BY department_id
ORDER BY department_id;

-- 13. Historical distribution by category (aggregate only).
SELECT category_id, COUNT(*) AS history_count
FROM app.mock_grievance_history
GROUP BY category_id
ORDER BY category_id;

-- 14. Historical distribution by taluka (aggregate only).
SELECT broad_location_taluka, COUNT(*) AS history_count
FROM app.mock_grievance_history
GROUP BY broad_location_taluka
ORDER BY broad_location_taluka;

-- 15. Stable bounded summary-page example; excludes all free-text fields.
SELECT grievance_id, category_id, department_id, broad_location_taluka,
       submission_date, resolution_date, status, priority, sla_days
FROM app.mock_grievance_history
ORDER BY submission_date DESC, grievance_id DESC
LIMIT 20 OFFSET 0;

-- 16. Foreign-key integrity counts (expected orphan counts are zero).
SELECT
    (SELECT COUNT(*) FROM app.mock_grievance_history AS h
     LEFT JOIN app.grievance_category_master AS c USING (category_id)
     WHERE c.category_id IS NULL) AS missing_categories,
    (SELECT COUNT(*) FROM app.mock_grievance_history AS h
     LEFT JOIN app.department_directory AS d USING (department_id)
     WHERE d.department_id IS NULL) AS missing_departments,
    (SELECT COUNT(*) FROM app.mock_grievance_history AS h
     LEFT JOIN app.talukas AS t ON t.name = h.broad_location_taluka
     WHERE t.name IS NULL) AS missing_talukas,
    (SELECT COUNT(*) FROM app.grievance_category_master AS c
     LEFT JOIN app.department_directory AS d
       ON d.department_id = c.responsible_department_id
     WHERE d.department_id IS NULL) AS categories_without_departments;

-- 17. Invalid SLA constraints (expected counts are zero).
SELECT
    (SELECT COUNT(*) FROM app.grievance_category_master WHERE sla_days <= 0)
        AS invalid_category_sla,
    (SELECT COUNT(*) FROM app.mock_grievance_history WHERE sla_days <= 0)
        AS invalid_history_sla;

-- 18. Invalid resolution ordering and non-synthetic provenance (expected zero).
SELECT
    COUNT(*) FILTER (
        WHERE resolution_date IS NOT NULL
          AND resolution_date < submission_date
    ) AS invalid_resolution_order,
    COUNT(*) FILTER (WHERE data_origin <> 'SYNTHETIC_DEMO')
        AS non_synthetic_rows
FROM app.mock_grievance_history;

-- 19. Department and taluka constraints (expected invalid counts are zero).
SELECT
    (SELECT COUNT(*) FROM app.department_directory WHERE is_real_contact)
        AS real_contact_rows,
    (SELECT COUNT(*) FROM app.talukas WHERE length(trim(name)) = 0)
        AS blank_taluka_names,
    (SELECT COUNT(*) FROM (
        SELECT department_name
        FROM app.department_directory
        GROUP BY department_name
        HAVING COUNT(*) > 1
    ) AS duplicates) AS duplicate_department_names;

-- 20. RLS metadata for the four reference/history tables.
SELECT namespace.nspname AS schema_name,
       relation.relname AS table_name,
       relation.relrowsecurity AS rls_enabled,
       relation.relforcerowsecurity AS rls_forced
FROM pg_catalog.pg_class AS relation
JOIN pg_catalog.pg_namespace AS namespace
  ON namespace.oid = relation.relnamespace
WHERE namespace.nspname = 'app'
  AND relation.relname IN (
      'department_directory',
      'grievance_category_master',
      'mock_grievance_history',
      'talukas'
  )
ORDER BY relation.relname;

-- 21. Evidence text predicate, including whitespace-only cases.
SELECT
    COUNT(*) FILTER (
        WHERE resolution_date IS NOT NULL
          AND resolution_text ~ '[^[:space:]]'
          AND NOT sensitive
          AND NOT identity_hiding
    ) AS eligible_history_rows
FROM app.mock_grievance_history;
