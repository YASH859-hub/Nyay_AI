-- Phase 2C service verification. Execute only as a read-only transaction.
BEGIN TRANSACTION READ ONLY;
SHOW transaction_read_only;

-- 01. Reference counts.
SELECT
    (SELECT COUNT(*) FROM app.department_directory) AS departments,
    (SELECT COUNT(*) FROM app.grievance_category_master) AS categories,
    (SELECT COUNT(*) FROM app.talukas) AS talukas,
    (SELECT COUNT(*) FROM app.mock_grievance_history) AS history;

-- 02. Category policy distribution.
SELECT
    COUNT(*) AS categories,
    COUNT(*) FILTER (WHERE sensitive) AS sensitive,
    COUNT(*) FILTER (WHERE identity_hiding) AS identity_hiding,
    COUNT(*) FILTER (WHERE auto_resolution_allowed) AS auto_resolution_allowed,
    COUNT(*) FILTER (
        WHERE auto_resolution_allowed AND NOT sensitive AND NOT identity_hiding
    ) AS conservative_candidates
FROM app.grievance_category_master;

-- 03. Contradictory policy flags.
SELECT COUNT(*) AS sensitive_auto_allowed
FROM app.grievance_category_master
WHERE sensitive AND auto_resolution_allowed;

SELECT COUNT(*) AS identity_hidden_auto_allowed
FROM app.grievance_category_master
WHERE identity_hiding AND auto_resolution_allowed;

-- 04. Missing department mappings and invalid SLA.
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

-- 05. Historical resolution and SLA aggregates.
SELECT
    COUNT(*) AS total,
    COUNT(*) FILTER (WHERE resolution_date IS NOT NULL) AS completed,
    COUNT(*) FILTER (WHERE resolution_date IS NULL) AS incomplete,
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

-- 06. Resolution duration statistics.
SELECT
    CAST(AVG(resolution_date - submission_date) FILTER (
        WHERE resolution_date IS NOT NULL
    ) AS NUMERIC(12, 2)) AS average_days,
    CAST(PERCENTILE_CONT(0.5) WITHIN GROUP (
        ORDER BY resolution_date - submission_date
    ) FILTER (WHERE resolution_date IS NOT NULL) AS NUMERIC(12, 2)) AS median_days,
    MIN(resolution_date - submission_date) FILTER (
        WHERE resolution_date IS NOT NULL
    ) AS minimum_days,
    MAX(resolution_date - submission_date) FILTER (
        WHERE resolution_date IS NOT NULL
    ) AS maximum_days
FROM app.mock_grievance_history;

-- 07. Protected evidence metadata count.
SELECT COUNT(*) AS eligible_metadata
FROM app.mock_grievance_history AS h
JOIN app.grievance_category_master AS c
  ON c.category_id = h.category_id
WHERE h.resolution_date IS NOT NULL
  AND h.resolution_text IS NOT NULL
  AND h.resolution_text ~ '[^[:space:]]'
  AND NOT h.sensitive
  AND NOT h.identity_hiding
  AND NOT c.sensitive
  AND NOT c.identity_hiding;

-- 08. Department and history referential integrity.
SELECT
    (SELECT COUNT(*) FROM app.grievance_category_master AS c
     LEFT JOIN app.department_directory AS d
       ON d.department_id = c.responsible_department_id
     WHERE d.department_id IS NULL) AS categories_without_departments,
    (SELECT COUNT(*) FROM app.mock_grievance_history AS h
     LEFT JOIN app.grievance_category_master AS c
       ON c.category_id = h.category_id
     WHERE c.category_id IS NULL) AS history_without_categories,
    (SELECT COUNT(*) FROM app.mock_grievance_history AS h
     LEFT JOIN app.department_directory AS d
       ON d.department_id = h.department_id
     WHERE d.department_id IS NULL) AS history_without_departments;

-- 09. RLS metadata.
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

-- 10. Category-level historical SLA statistics.
SELECT h.category_id,
       COUNT(*) FILTER (WHERE h.resolution_date IS NOT NULL) AS completed,
       COUNT(*) FILTER (
           WHERE h.resolution_date IS NOT NULL
             AND h.resolution_date - h.submission_date > h.sla_days
       ) AS late,
       COUNT(*) FILTER (
           WHERE h.resolution_date IS NOT NULL
             AND h.resolution_date - h.submission_date <= h.sla_days
       ) AS within_sla
FROM app.mock_grievance_history AS h
GROUP BY h.category_id
ORDER BY h.category_id;

-- 11. Department-level historical SLA statistics.
SELECT h.department_id,
       COUNT(*) FILTER (WHERE h.resolution_date IS NOT NULL) AS completed,
       COUNT(*) FILTER (
           WHERE h.resolution_date IS NOT NULL
             AND h.resolution_date - h.submission_date > h.sla_days
       ) AS late
FROM app.mock_grievance_history AS h
GROUP BY h.department_id
ORDER BY h.department_id;

-- 12. Taluka-level historical SLA statistics.
SELECT h.broad_location_taluka,
       COUNT(*) FILTER (WHERE h.resolution_date IS NOT NULL) AS completed,
       COUNT(*) FILTER (
           WHERE h.resolution_date IS NOT NULL
             AND h.resolution_date - h.submission_date > h.sla_days
       ) AS late
FROM app.mock_grievance_history AS h
GROUP BY h.broad_location_taluka
ORDER BY h.broad_location_taluka;

-- 13. Date integrity, exact deadline, and invalid SLA.
SELECT
    COUNT(*) FILTER (
        WHERE resolution_date IS NOT NULL
          AND resolution_date < submission_date
    ) AS invalid_date_sequences,
    COUNT(*) FILTER (
        WHERE resolution_date IS NOT NULL
          AND resolution_date - submission_date = sla_days
    ) AS exact_deadline,
    COUNT(*) FILTER (WHERE sla_days <= 0) AS invalid_history_sla,
    COUNT(*) FILTER (
        WHERE h.resolution_date IS NOT NULL
          AND h.resolution_text ~ '[^[:space:]]'
    ) AS nonblank_resolution_text
FROM app.mock_grievance_history AS h;

-- 14. Deterministic first and second pages.
SELECT grievance_id
FROM app.mock_grievance_history
ORDER BY submission_date DESC, grievance_id DESC
LIMIT 20 OFFSET 0;

SELECT grievance_id
FROM app.mock_grievance_history
ORDER BY submission_date DESC, grievance_id DESC
LIMIT 20 OFFSET 20;

-- 15. Historical and master policy discrepancies.
SELECT h.category_id,
       COUNT(*) AS rows,
       COUNT(*) FILTER (WHERE h.sensitive) AS history_sensitive,
       COUNT(*) FILTER (WHERE h.identity_hiding) AS history_identity_hidden,
       COUNT(*) FILTER (WHERE c.sensitive) AS master_sensitive,
       COUNT(*) FILTER (WHERE c.identity_hiding) AS master_identity_hidden
FROM app.mock_grievance_history AS h
JOIN app.grievance_category_master AS c
  ON c.category_id = h.category_id
GROUP BY h.category_id
ORDER BY h.category_id;

-- 16. Canonical taluka normalization duplicates.
SELECT lower(btrim(name)) AS normalized_name,
       COUNT(*) AS canonical_rows
FROM app.talukas
GROUP BY lower(btrim(name))
HAVING COUNT(*) > 1;

ROLLBACK;
