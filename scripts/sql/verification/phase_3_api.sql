-- Phase 3 API verification. Execute only as a read-only transaction.
BEGIN TRANSACTION READ ONLY;
SHOW transaction_read_only;

-- 01. Reference counts.
SELECT
    (SELECT COUNT(*) FROM app.department_directory) AS departments,
    (SELECT COUNT(*) FROM app.grievance_category_master) AS categories,
    (SELECT COUNT(*) FROM app.talukas) AS talukas;

-- 02. Category first page.
SELECT category_id, category, subcategory
FROM app.grievance_category_master
ORDER BY category_id
LIMIT 20 OFFSET 0;

-- 03. Category second page.
SELECT category_id, category, subcategory
FROM app.grievance_category_master
ORDER BY category_id
LIMIT 20 OFFSET 20;

-- 04. Dynamic category detail.
SELECT category_id, category, subcategory,
       responsible_department_id, responsible_department, sla_days
FROM app.grievance_category_master
ORDER BY category_id
LIMIT 1;

-- 05. Department first page.
SELECT department_id, department_name, service_scope
FROM app.department_directory
ORDER BY department_id
LIMIT 20 OFFSET 0;

-- 06. Department second page.
SELECT department_id, department_name, service_scope
FROM app.department_directory
ORDER BY department_id
LIMIT 20 OFFSET 20;

-- 07. Department category membership.
SELECT c.category_id, c.category, c.subcategory
FROM app.grievance_category_master AS c
WHERE c.responsible_department_id = (
    SELECT department_id
    FROM app.department_directory
    ORDER BY department_id
    LIMIT 1
)
ORDER BY c.category_id;

-- 08. Taluka pages.
SELECT name
FROM app.talukas
ORDER BY lower(name), name
LIMIT 20 OFFSET 0;

SELECT name
FROM app.talukas
ORDER BY lower(name), name
LIMIT 20 OFFSET 20;

-- 09. Canonical and unknown normalized lookup.
SELECT name
FROM app.talukas
WHERE lower(btrim(name)) = lower(btrim((
    SELECT name FROM app.talukas ORDER BY lower(name), name LIMIT 1
)));

SELECT COUNT(*) AS normalized_duplicate_names
FROM (
    SELECT lower(btrim(name))
    FROM app.talukas
    GROUP BY lower(btrim(name))
    HAVING COUNT(*) > 1
) AS duplicates;

-- 10. Missing department mappings and invalid SLAs.
SELECT
    COUNT(*) FILTER (
        WHERE d.department_id IS NULL
    ) AS missing_departments,
    COUNT(*) FILTER (
        WHERE c.sla_days <= 0
    ) AS invalid_category_sla
FROM app.grievance_category_master AS c
LEFT JOIN app.department_directory AS d
  ON d.department_id = c.responsible_department_id;

-- 11. RLS metadata.
SELECT relname AS table_name, relrowsecurity AS rls_enabled
FROM pg_catalog.pg_class
WHERE relnamespace = 'app'::regnamespace
  AND relname IN (
      'department_directory',
      'grievance_category_master',
      'mock_grievance_history',
      'talukas'
  )
ORDER BY relname;

-- 12. Pagination metadata.
SELECT COUNT(*) AS category_total,
       CEIL(COUNT(*)::numeric / 20) AS category_pages
FROM app.grievance_category_master;

SELECT COUNT(*) AS department_total,
       CEIL(COUNT(*)::numeric / 20) AS department_pages
FROM app.department_directory;

SELECT COUNT(*) AS taluka_total,
       CEIL(COUNT(*)::numeric / 20) AS taluka_pages
FROM app.talukas;

-- 13. Ordered first and second category pages.
SELECT category_id
FROM app.grievance_category_master
ORDER BY category_id
LIMIT 5 OFFSET 0;

SELECT category_id
FROM app.grievance_category_master
ORDER BY category_id
LIMIT 5 OFFSET 5;

-- 14. Dynamic department category membership.
SELECT c.category_id
FROM app.grievance_category_master AS c
WHERE c.responsible_department_id = (
    SELECT department_id
    FROM app.department_directory
    WHERE department_id IN (
        SELECT responsible_department_id
        FROM app.grievance_category_master
    )
    ORDER BY department_id
    LIMIT 1
)
ORDER BY c.category_id;

ROLLBACK;
