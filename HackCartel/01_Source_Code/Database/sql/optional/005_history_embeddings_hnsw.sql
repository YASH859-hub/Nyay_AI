-- Optional HNSW index optimization for app.grievance_history_embeddings.
-- NOT applied automatically and NOT required for initial ~800-row exact search.
--
-- Operational notes:
-- 1. Build cost: HNSW builds an in-memory multi-layer graph over 768-dim vectors.
--    For ~800 rows this is small, but for tens/hundreds of thousands of rows it
--    consumes maintenance_work_mem and CPU; consider CONCURRENTLY in production
--    (outside a transaction block) once corpus size warrants approximate search.
-- 2. Memory and maintenance: HNSW indexes occupy significantly more RAM/disk than
--    the raw table and slow down batch upserts due to graph insertion updates.
-- 3. Filtered search recall: PostgreSQL applies WHERE predicates (such as category,
--    department, taluka, and sensitive/identity_hiding exclusions) alongside the
--    HNSW scan. With restrictive filters, default hnsw.ef_search (40) can return
--    fewer than top_k results or miss exact neighbors; pgvector 0.8+ iterative
--    scans (SET LOCAL hnsw.iterative_scan = strict_order;) or higher ef_search
--    should be benchmarked against exact sequential scan recall first.
-- 4. Benchmarking: Compare top-k IDs and cosine distances against exact search
--    (with SET LOCAL enable_indexscan = off; or without this index) before
--    relying on approximate results in production.

BEGIN;

DO $$
DECLARE
    ext_schema text;
BEGIN
    IF to_regclass('app.grievance_history_embeddings') IS NULL THEN
        RAISE EXCEPTION 'app.grievance_history_embeddings must exist before creating HNSW index';
    END IF;

    SELECT n.nspname
      INTO ext_schema
      FROM pg_catalog.pg_extension e
      JOIN pg_catalog.pg_namespace n
        ON n.oid = e.extnamespace
     WHERE e.extname = 'vector';

    IF ext_schema IS NULL THEN
        RAISE EXCEPTION 'vector extension is required for HNSW index';
    END IF;

    IF NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_opclass opc
        JOIN pg_catalog.pg_namespace n
          ON n.oid = opc.opcnamespace
        JOIN pg_catalog.pg_am am
          ON am.oid = opc.opcmethod
        WHERE n.nspname = ext_schema
          AND am.amname = 'hnsw'
          AND opc.opcname = 'vector_cosine_ops'
    ) THEN
        RAISE EXCEPTION 'vector_cosine_ops HNSW operator class missing in schema %', ext_schema;
    END IF;

    EXECUTE format(
        $sql$
        CREATE INDEX IF NOT EXISTS grievance_history_embeddings_hnsw_cosine_idx
            ON app.grievance_history_embeddings
            USING hnsw (embedding %I.vector_cosine_ops)
            WITH (m = 16, ef_construction = 64)
        $sql$,
        ext_schema
    );
END;
$$;

COMMIT;
