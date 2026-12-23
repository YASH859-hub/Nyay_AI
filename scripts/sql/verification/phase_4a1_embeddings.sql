-- Phase 4A.1 vector storage and semantic retrieval verification.
-- Execute only as a read-only transaction in Supabase SQL Editor or psql.
--
-- Pre-migration checks: SQL-01 through SQL-03 can be run BEFORE applying 005_history_embeddings.sql.
-- Post-migration checks: SQL-04 through SQL-25 expect app.grievance_history_embeddings to exist.
-- Expected state immediately after migration 005:
--   - embedding_count = 0, data_readiness = 'EMPTY', duplicate/orphan/invalid counts = 0
--   - RLS enabled = true, zero anon/authenticated privileges
-- Expected state after authorized ingestion:
--   - embedding_count > 0, missing_eligible_embeddings = 0 (when READY)
--   - duplicate/orphan/invalid counts = 0

BEGIN TRANSACTION READ ONLY;
SHOW transaction_read_only;

-- =========================================================================
-- PRE-MIGRATION INSPECTION QUERIES (SQL-01 to SQL-03)
-- =========================================================================

-- SQL-01. PostgreSQL version.
SELECT current_setting('server_version') AS postgres_version;

-- SQL-02. pgvector presence, extension schema and version.
SELECT e.extname,
       n.nspname AS extension_schema,
       e.extversion AS extension_version
FROM pg_catalog.pg_extension e
JOIN pg_catalog.pg_namespace n
  ON n.oid = e.extnamespace
WHERE e.extname = 'vector';

-- SQL-03. Historical grievance primary key and column type.
SELECT c.column_name,
       c.data_type,
       c.udt_name,
       c.is_nullable,
       tc.constraint_name,
       tc.constraint_type
FROM information_schema.columns c
LEFT JOIN information_schema.key_column_usage kcu
  ON kcu.table_schema = c.table_schema
 AND kcu.table_name = c.table_name
 AND kcu.column_name = c.column_name
LEFT JOIN information_schema.table_constraints tc
  ON tc.constraint_schema = kcu.constraint_schema
 AND tc.constraint_name = kcu.constraint_name
 AND tc.constraint_type = 'PRIMARY KEY'
WHERE c.table_schema = 'app'
  AND c.table_name = 'mock_grievance_history'
  AND c.column_name = 'grievance_id';

-- =========================================================================
-- POST-MIGRATION SCHEMA, SECURITY AND INTEGRITY QUERIES (SQL-04 to SQL-25)
-- =========================================================================

-- SQL-04. Embedding table existence.
SELECT EXISTS (
    SELECT 1
    FROM information_schema.tables
    WHERE table_schema = 'app'
      AND table_name = 'grievance_history_embeddings'
) AS embedding_table_exists;

-- SQL-05. Embedding columns, types, dimensions, defaults and nullability.
SELECT a.attname AS column_name,
       pg_catalog.format_type(a.atttypid, a.atttypmod) AS formatted_type,
       tn.nspname AS type_schema,
       a.attnotnull AS is_not_null,
       pg_catalog.pg_get_expr(d.adbin, d.adrelid) AS column_default
FROM pg_catalog.pg_attribute a
JOIN pg_catalog.pg_type t
  ON t.oid = a.atttypid
JOIN pg_catalog.pg_namespace tn
  ON tn.oid = t.typnamespace
LEFT JOIN pg_catalog.pg_attrdef d
  ON d.adrelid = a.attrelid
 AND d.adnum = a.attnum
WHERE a.attrelid = 'app.grievance_history_embeddings'::regclass
  AND a.attnum > 0
  AND NOT a.attisdropped
ORDER BY a.attnum;

-- SQL-06. Primary key and foreign key definitions.
SELECT tc.constraint_name,
       tc.constraint_type,
       pg_catalog.pg_get_constraintdef(pgc.oid, true) AS definition
FROM information_schema.table_constraints tc
JOIN pg_catalog.pg_constraint pgc
  ON pgc.conname = tc.constraint_name
 AND pgc.connamespace = tc.constraint_schema::regnamespace
WHERE tc.table_schema = 'app'
  AND tc.table_name = 'grievance_history_embeddings'
  AND tc.constraint_type IN ('PRIMARY KEY', 'FOREIGN KEY')
ORDER BY tc.constraint_type, tc.constraint_name;

-- SQL-07. Composite unique constraint.
SELECT c.conname AS constraint_name,
       ARRAY(
           SELECT a.attname::text
           FROM pg_catalog.pg_attribute a
           WHERE a.attrelid = c.conrelid
             AND a.attnum = ANY(c.conkey)
           ORDER BY array_position(c.conkey, a.attnum)
       ) AS constrained_columns,
       pg_catalog.pg_get_constraintdef(c.oid, true) AS definition
FROM pg_catalog.pg_constraint c
WHERE c.conrelid = 'app.grievance_history_embeddings'::regclass
  AND c.contype = 'u'
ORDER BY c.conname;

-- SQL-08. Check constraints and validation status.
SELECT c.conname AS constraint_name,
       c.convalidated AS is_validated,
       pg_catalog.pg_get_constraintdef(c.oid, true) AS definition
FROM pg_catalog.pg_constraint c
WHERE c.conrelid = 'app.grievance_history_embeddings'::regclass
  AND c.contype = 'c'
ORDER BY c.conname;

-- SQL-09. Index definitions and index validity.
SELECT ic.relname AS index_name,
       i.indisunique AS is_unique,
       i.indisprimary AS is_primary,
       i.indisvalid AS is_valid,
       i.indisready AS is_ready,
       pg_catalog.pg_get_indexdef(i.indexrelid) AS index_definition
FROM pg_catalog.pg_index i
JOIN pg_catalog.pg_class ic
  ON ic.oid = i.indexrelid
WHERE i.indrelid = 'app.grievance_history_embeddings'::regclass
ORDER BY ic.relname;

-- SQL-10. RLS configuration.
SELECT c.relname AS table_name,
       c.relrowsecurity AS rls_enabled,
       c.relforcerowsecurity AS force_rls,
       (
           SELECT COUNT(*)
           FROM pg_catalog.pg_policies p
           WHERE p.schemaname = 'app'
             AND p.tablename = 'grievance_history_embeddings'
       ) AS policy_count
FROM pg_catalog.pg_class c
WHERE c.oid = 'app.grievance_history_embeddings'::regclass;

-- SQL-11. Effective privileges for anon and authenticated roles.
SELECT r.role_name,
       pg_catalog.has_table_privilege(r.role_name, 'app.grievance_history_embeddings', 'SELECT') AS can_select,
       pg_catalog.has_table_privilege(r.role_name, 'app.grievance_history_embeddings', 'INSERT') AS can_insert,
       pg_catalog.has_table_privilege(r.role_name, 'app.grievance_history_embeddings', 'UPDATE') AS can_update,
       pg_catalog.has_table_privilege(r.role_name, 'app.grievance_history_embeddings', 'DELETE') AS can_delete
FROM (VALUES ('anon'), ('authenticated')) AS r(role_name)
WHERE EXISTS (
    SELECT 1 FROM pg_catalog.pg_roles pr WHERE pr.rolname = r.role_name
);

-- SQL-12. Table and column privilege restrictions.
SELECT grantee,
       privilege_type,
       NULL::text AS column_name
FROM information_schema.table_privileges
WHERE table_schema = 'app'
  AND table_name = 'grievance_history_embeddings'
  AND grantee IN ('PUBLIC', 'anon', 'authenticated')
UNION ALL
SELECT grantee,
       privilege_type,
       column_name
FROM information_schema.column_privileges
WHERE table_schema = 'app'
  AND table_name = 'grievance_history_embeddings'
  AND grantee IN ('PUBLIC', 'anon', 'authenticated')
ORDER BY grantee, privilege_type, column_name;

-- SQL-13. Historical grievance and embedding counts.
SELECT (SELECT COUNT(*) FROM app.mock_grievance_history) AS historical_grievance_count,
       (SELECT COUNT(*) FROM app.grievance_history_embeddings) AS embedding_row_count;

-- SQL-14. Eligible and excluded historical grievance counts.
SELECT COUNT(*) AS total_historical,
       COUNT(*) FILTER (
           WHERE c.sensitive IS FALSE
             AND c.identity_hiding IS FALSE
             AND h.sensitive IS FALSE
             AND h.identity_hiding IS FALSE
       ) AS eligible_historical,
       COUNT(*) FILTER (
           WHERE NOT (
               c.sensitive IS FALSE
               AND c.identity_hiding IS FALSE
               AND h.sensitive IS FALSE
               AND h.identity_hiding IS FALSE
           )
       ) AS excluded_historical
FROM app.mock_grievance_history h
LEFT JOIN app.grievance_category_master c
  ON c.category_id = h.category_id;

-- SQL-15. Missing embeddings grouped by model contract where applicable.
WITH contracts AS (
    SELECT DISTINCT embedding_model, model_version, preprocessing_version
    FROM app.grievance_history_embeddings
),
eligible AS (
    SELECT h.grievance_id
    FROM app.mock_grievance_history h
    JOIN app.grievance_category_master c
      ON c.category_id = h.category_id
    WHERE c.sensitive IS FALSE
      AND c.identity_hiding IS FALSE
      AND h.sensitive IS FALSE
      AND h.identity_hiding IS FALSE
)
SELECT c.embedding_model,
       c.model_version,
       c.preprocessing_version,
       COUNT(el.grievance_id) FILTER (WHERE e.id IS NULL) AS missing_eligible_count
FROM contracts c
CROSS JOIN eligible el
LEFT JOIN app.grievance_history_embeddings e
  ON e.grievance_id = el.grievance_id
 AND e.embedding_model = c.embedding_model
 AND e.model_version = c.model_version
 AND e.preprocessing_version = c.preprocessing_version
GROUP BY c.embedding_model, c.model_version, c.preprocessing_version
ORDER BY c.embedding_model, c.model_version, c.preprocessing_version;

-- SQL-16. Duplicate embedding detection.
SELECT COUNT(*) AS duplicate_contract_groups
FROM (
    SELECT grievance_id, embedding_model, model_version, preprocessing_version
    FROM app.grievance_history_embeddings
    GROUP BY grievance_id, embedding_model, model_version, preprocessing_version
    HAVING COUNT(*) > 1
) dup;

-- SQL-17. Orphan embedding detection.
SELECT COUNT(*) AS orphan_embedding_count
FROM app.grievance_history_embeddings e
LEFT JOIN app.mock_grievance_history h
  ON h.grievance_id = e.grievance_id
WHERE h.grievance_id IS NULL;

-- SQL-18. Incorrect vector dimensions.
SET LOCAL search_path = public, extensions;
SELECT COUNT(*) AS invalid_dimension_count
FROM app.grievance_history_embeddings
WHERE embedding_dimension <> 768
   OR vector_dims(embedding) <> 768;

-- SQL-19. Zero-norm or invalid-vector checks.
SELECT COUNT(*) AS invalid_norm_count
FROM app.grievance_history_embeddings
WHERE vector_norm(embedding) <= 0
   OR vector_norm(embedding) NOT BETWEEN 0.999 AND 1.001;

-- SQL-20. Cosine similarity smoke test using synthetic literal 768-dim vectors.
WITH basis AS (
    SELECT
        ('[' || '1,' || repeat('0,', 766) || '0]')::vector(768) AS va,
        ('[' || '0.8,0.6,' || repeat('0,', 765) || '0]')::vector(768) AS vb,
        ('[' || '0,1,' || repeat('0,', 765) || '0]')::vector(768) AS vc,
        ('[' || '-1,' || repeat('0,', 766) || '0]')::vector(768) AS vd
)
SELECT round((1.0 - (va <=> va))::numeric, 6) AS similarity_a,
       round((1.0 - (va <=> vb))::numeric, 6) AS similarity_b,
       round((1.0 - (va <=> vc))::numeric, 6) AS similarity_c,
       round((1.0 - (va <=> vd))::numeric, 6) AS similarity_d
FROM basis;

-- SQL-21. Embedding coverage calculation.
-- Select the most populated eligible revision of the default model contract.
-- Never combine different revisions to claim full coverage.
WITH verification_contract AS (
    SELECT 'intfloat/multilingual-e5-base'::text AS embedding_model,
           'v1'::text AS preprocessing_version
),
eligible AS (
    SELECT h.grievance_id
    FROM app.mock_grievance_history h
    JOIN app.grievance_category_master c
      ON c.category_id = h.category_id
    WHERE c.sensitive IS FALSE
      AND c.identity_hiding IS FALSE
      AND h.sensitive IS FALSE
      AND h.identity_hiding IS FALSE
),
totals AS (
    SELECT COUNT(*) AS eligible_count FROM eligible
),
revisions AS (
    SELECT e.model_version,
           COUNT(DISTINCT e.grievance_id) AS embedded_eligible_count
    FROM app.grievance_history_embeddings e
    JOIN eligible el ON el.grievance_id = e.grievance_id
    CROSS JOIN verification_contract vc
    WHERE e.embedding_model = vc.embedding_model
      AND e.preprocessing_version = vc.preprocessing_version
    GROUP BY e.model_version
),
best_revision AS (
    SELECT embedded_eligible_count
    FROM revisions
    ORDER BY embedded_eligible_count DESC, model_version ASC
    LIMIT 1
)
SELECT t.eligible_count,
       COALESCE(b.embedded_eligible_count, 0) AS embedded_eligible_count,
       GREATEST(0, t.eligible_count - COALESCE(b.embedded_eligible_count, 0)) AS missing_eligible_count,
       CASE
           WHEN t.eligible_count = 0 THEN NULL
           ELSE round((COALESCE(b.embedded_eligible_count, 0)::numeric * 100.0) / t.eligible_count, 2)
       END AS coverage_percentage
FROM totals t
LEFT JOIN best_revision b ON TRUE;

-- SQL-22. Privacy-filtered retrieval verification using safe metadata (no raw text or vectors).
WITH query_vec AS (
    SELECT ('[' || '1,' || repeat('0,', 766) || '0]')::vector(768) AS q
)
SELECT h.grievance_id,
       h.category_id,
       h.department_id,
       h.broad_location_taluka,
       h.submission_date,
       h.resolution_date,
       e.embedding_model,
       e.model_version,
       e.preprocessing_version,
       round((1.0 - (e.embedding <=> qv.q))::numeric, 6) AS cosine_similarity
FROM app.grievance_history_embeddings e
JOIN app.mock_grievance_history h
  ON h.grievance_id = e.grievance_id
JOIN app.grievance_category_master c
  ON c.category_id = h.category_id
CROSS JOIN query_vec qv
WHERE c.sensitive IS FALSE
  AND c.identity_hiding IS FALSE
  AND h.sensitive IS FALSE
  AND h.identity_hiding IS FALSE
  AND h.resolution_date IS NOT NULL
  AND h.resolution_text IS NOT NULL
  AND h.resolution_text ~ '[^[:space:]]'
ORDER BY (e.embedding <=> qv.q) ASC, h.grievance_id ASC
LIMIT 5;

-- SQL-23. Reference-table integrity and counts.
SELECT (SELECT COUNT(*) FROM app.department_directory) AS departments,
       (SELECT COUNT(*) FROM app.grievance_category_master) AS categories,
       (SELECT COUNT(*) FROM app.mock_grievance_history) AS historical_grievances,
       (SELECT COUNT(*) FROM app.talukas) AS talukas,
       (SELECT COUNT(*) FROM app.grievance_category_master WHERE sensitive) AS sensitive_categories,
       (SELECT COUNT(*) FROM app.grievance_category_master WHERE identity_hiding) AS identity_hiding_categories;

-- SQL-24. Identity-table integrity checks without revealing identities.
SELECT to_regclass('app.profiles') IS NOT NULL AS profiles_exists,
       to_regclass('app.department_memberships') IS NOT NULL AS memberships_exists;

-- SQL-25. Final consolidated verification summary.
WITH eligible AS (
    SELECT h.grievance_id
    FROM app.mock_grievance_history h
    JOIN app.grievance_category_master c ON c.category_id = h.category_id
    WHERE c.sensitive IS FALSE
      AND c.identity_hiding IS FALSE
      AND h.sensitive IS FALSE
      AND h.identity_hiding IS FALSE
),
totals AS (
    SELECT COUNT(*) AS eligible_count FROM eligible
),
best_revision AS (
    SELECT COUNT(DISTINCT e.grievance_id) AS covered
    FROM app.grievance_history_embeddings e
    JOIN eligible el ON el.grievance_id = e.grievance_id
    WHERE e.embedding_model = 'intfloat/multilingual-e5-base'
      AND e.preprocessing_version = 'v1'
    GROUP BY e.model_version
    ORDER BY covered DESC, e.model_version ASC
    LIMIT 1
)
SELECT
    EXISTS (
        SELECT 1 FROM pg_catalog.pg_extension WHERE extname = 'vector'
    ) AS pgvector_installed,
    to_regclass('app.grievance_history_embeddings') IS NOT NULL AS embedding_table_exists,
    (
        SELECT relrowsecurity
        FROM pg_catalog.pg_class
        WHERE oid = 'app.grievance_history_embeddings'::regclass
    ) AS rls_enabled,
    (
        SELECT COUNT(*) FROM app.grievance_history_embeddings
    ) AS embedding_count,
    CASE
        WHEN COALESCE(b.covered, 0) = 0 THEN 'EMPTY'
        WHEN b.covered < t.eligible_count THEN 'PARTIAL'
        ELSE 'READY'
    END AS data_readiness
FROM totals t
LEFT JOIN best_revision b ON TRUE;

ROLLBACK;
