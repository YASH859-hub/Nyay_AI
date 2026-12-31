-- ============================================================
-- NYAY SAATHI
-- PHASE 4A.1 — HISTORICAL GRIEVANCE VECTOR STORAGE
-- MIGRATION 005
--
-- Database: PostgreSQL 17
-- Extension: pgvector
-- Schema: app
-- Proposed model: intfloat/multilingual-e5-base
-- Embedding dimensions: 768
-- Similarity metric: Cosine
--
-- Fresh installation only.
-- Execute manually after pre-migration verification.
-- ============================================================

BEGIN;

SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '120s';
SET LOCAL search_path = pg_catalog;

-- ============================================================
-- SECTION 01 — DEPENDENCY AND SCHEMA VALIDATION
-- ============================================================

DO $migration$
DECLARE
    ext_schema text;
    vector_type_oid oid;
    history_id_type oid;
    history_id_not_null boolean;
    history_id_attnum smallint;
BEGIN

    -- Verify application schema.

    IF NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_namespace
        WHERE nspname = 'app'
    ) THEN
        RAISE EXCEPTION
            'Required schema app is missing';
    END IF;

    -- Verify historical grievance table.

    IF pg_catalog.to_regclass(
        'app.mock_grievance_history'
    ) IS NULL THEN
        RAISE EXCEPTION
            'Required table app.mock_grievance_history is missing';
    END IF;

    -- Verify category master.

    IF pg_catalog.to_regclass(
        'app.grievance_category_master'
    ) IS NULL THEN
        RAISE EXCEPTION
            'Required table app.grievance_category_master is missing';
    END IF;

    -- Prevent accidental installation over existing objects.

    IF pg_catalog.to_regclass(
        'app.grievance_history_embeddings'
    ) IS NOT NULL THEN
        RAISE EXCEPTION
            'Embedding table already exists. Verify existing schema before proceeding.';
    END IF;

    IF pg_catalog.to_regprocedure(
        'app.set_history_embeddings_updated_at()'
    ) IS NOT NULL THEN
        RAISE EXCEPTION
            'Embedding timestamp function already exists. Manual review required.';
    END IF;

    IF pg_catalog.to_regclass(
        'app.grievance_history_embeddings_contract_lookup_idx'
    ) IS NOT NULL THEN
        RAISE EXCEPTION
            'Embedding lookup index name is already in use';
    END IF;

    -- Verify required client roles.

    IF NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_roles
        WHERE rolname = 'anon'
    ) THEN
        RAISE EXCEPTION
            'Required database role anon is missing';
    END IF;

    IF NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_roles
        WHERE rolname = 'authenticated'
    ) THEN
        RAISE EXCEPTION
            'Required database role authenticated is missing';
    END IF;

    -- Verify historical grievance ID metadata.

    SELECT
        a.atttypid,
        a.attnotnull,
        a.attnum
    INTO
        history_id_type,
        history_id_not_null,
        history_id_attnum
    FROM pg_catalog.pg_attribute a
    WHERE a.attrelid =
        'app.mock_grievance_history'::regclass
      AND a.attname = 'grievance_id'
      AND a.attnum > 0
      AND NOT a.attisdropped;

    IF history_id_type IS NULL THEN
        RAISE EXCEPTION
            'Historical grievance_id column is missing';
    END IF;

    IF history_id_type NOT IN (
        'pg_catalog.text'::regtype,
        'pg_catalog.varchar'::regtype
    ) THEN
        RAISE EXCEPTION
            'Historical grievance_id must be text-compatible';
    END IF;

    IF history_id_not_null IS NOT TRUE THEN
        RAISE EXCEPTION
            'Historical grievance_id must be NOT NULL';
    END IF;

    -- Confirm grievance_id is the sole primary key column.

    IF NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_constraint c
        WHERE c.conrelid =
            'app.mock_grievance_history'::regclass
          AND c.contype = 'p'
          AND c.convalidated
          AND pg_catalog.cardinality(c.conkey) = 1
          AND c.conkey[1] = history_id_attnum
    ) THEN
        RAISE EXCEPTION
            'Historical grievance_id must be the sole primary key';
    END IF;

    -- Detect actual pgvector extension schema.

    SELECT n.nspname
    INTO ext_schema
    FROM pg_catalog.pg_extension e
    JOIN pg_catalog.pg_namespace n
        ON n.oid = e.extnamespace
    WHERE e.extname = 'vector';

    IF ext_schema IS NULL THEN
        RAISE EXCEPTION
            'Required pgvector extension is not installed';
    END IF;

    -- Verify schema accessibility.

    IF NOT pg_catalog.has_schema_privilege(
        CURRENT_USER,
        ext_schema,
        'USAGE'
    ) THEN
        RAISE EXCEPTION
            'Current database role cannot use pgvector schema %',
            ext_schema;
    END IF;

    -- Verify the vector type.

    SELECT t.oid
    INTO vector_type_oid
    FROM pg_catalog.pg_type t
    JOIN pg_catalog.pg_namespace n
        ON n.oid = t.typnamespace
    WHERE n.nspname = ext_schema
      AND t.typname = 'vector';

    IF vector_type_oid IS NULL THEN
        RAISE EXCEPTION
            'Vector type is missing from extension schema %',
            ext_schema;
    END IF;

    -- Verify vector_dims(vector).

    IF NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_proc p
        JOIN pg_catalog.pg_namespace n
            ON n.oid = p.pronamespace
        WHERE n.nspname = ext_schema
          AND p.proname = 'vector_dims'
          AND p.pronargs = 1
          AND p.proargtypes[0] = vector_type_oid
    ) THEN
        RAISE EXCEPTION
            'Required vector_dims(vector) function is missing';
    END IF;

    -- Verify vector_norm(vector).

    IF NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_proc p
        JOIN pg_catalog.pg_namespace n
            ON n.oid = p.pronamespace
        WHERE n.nspname = ext_schema
          AND p.proname = 'vector_norm'
          AND p.pronargs = 1
          AND p.proargtypes[0] = vector_type_oid
    ) THEN
        RAISE EXCEPTION
            'Required vector_norm(vector) function is missing';
    END IF;

    -- Verify cosine distance operator.

    IF NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_operator o
        JOIN pg_catalog.pg_namespace n
            ON n.oid = o.oprnamespace
        WHERE n.nspname = ext_schema
          AND o.oprname = '<=>'
          AND o.oprleft = vector_type_oid
          AND o.oprright = vector_type_oid
    ) THEN
        RAISE EXCEPTION
            'Required cosine distance operator is missing';
    END IF;

    -- Verify vector comparison operator used by trigger.

    IF NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_operator o
        JOIN pg_catalog.pg_namespace n
            ON n.oid = o.oprnamespace
        WHERE n.nspname = ext_schema
          AND o.oprname = '<>'
          AND o.oprleft = vector_type_oid
          AND o.oprright = vector_type_oid
    ) THEN
        RAISE EXCEPTION
            'Required vector inequality operator is missing';
    END IF;

    RAISE NOTICE
        'Dependency checks passed. pgvector schema: %',
        ext_schema;

END;
$migration$;

-- ============================================================
-- SECTION 02 — CREATE HISTORICAL EMBEDDINGS TABLE
-- ============================================================

DO $migration$
DECLARE
    ext_schema text;

BEGIN

    SELECT n.nspname
    INTO STRICT ext_schema
    FROM pg_catalog.pg_extension e
    JOIN pg_catalog.pg_namespace n
        ON n.oid = e.extnamespace
    WHERE e.extname = 'vector';

    EXECUTE pg_catalog.format(
        $sql$

        CREATE TABLE app.grievance_history_embeddings
        (
            id uuid
                NOT NULL
                DEFAULT pg_catalog.gen_random_uuid(),

            grievance_id text
                NOT NULL,

            embedding %1$I.vector(768)
                NOT NULL,

            embedding_model text
                NOT NULL,

            model_version text
                NOT NULL,

            preprocessing_version text
                NOT NULL,

            embedding_dimension integer
                NOT NULL
                DEFAULT 768,

            content_hash text
                NOT NULL,

            created_at timestamptz
                NOT NULL
                DEFAULT pg_catalog.now(),

            updated_at timestamptz
                NOT NULL
                DEFAULT pg_catalog.now(),

            -- Primary key.

            CONSTRAINT grievance_history_embeddings_pkey
                PRIMARY KEY (id),

            -- Historical grievance relationship.

            CONSTRAINT grievance_history_embeddings_grievance_id_fkey
                FOREIGN KEY (grievance_id)
                REFERENCES app.mock_grievance_history(grievance_id)
                ON DELETE RESTRICT,

            -- Prevent duplicate embedding contracts.

            CONSTRAINT grievance_history_embeddings_contract_key
                UNIQUE (
                    grievance_id,
                    embedding_model,
                    model_version,
                    preprocessing_version
                ),

            -- Enforce physical embedding dimension.

            CONSTRAINT grievance_history_embeddings_dimension_check
                CHECK (
                    embedding_dimension = 768
                ),

            -- Ensure metadata matches actual vector dimension.

            CONSTRAINT grievance_history_embeddings_vector_dims_check
                CHECK (
                    %1$I.vector_dims(embedding)
                    = embedding_dimension
                ),

            -- Require approximately L2-normalized embeddings.

            CONSTRAINT grievance_history_embeddings_vector_norm_check
                CHECK (
                    %1$I.vector_norm(embedding) > 0
                    AND %1$I.vector_norm(embedding)
                        BETWEEN 0.999 AND 1.001
                ),

            -- Validate model identifier.

            CONSTRAINT grievance_history_embeddings_model_check
                CHECK (
                    pg_catalog.btrim(embedding_model) <> ''
                    AND embedding_model =
                        pg_catalog.btrim(embedding_model)
                ),

            -- Validate model revision.

            CONSTRAINT grievance_history_embeddings_model_version_check
                CHECK (
                    pg_catalog.btrim(model_version) <> ''
                    AND model_version =
                        pg_catalog.btrim(model_version)
                ),

            -- Validate preprocessing version.

            CONSTRAINT grievance_history_embeddings_preprocessing_version_check
                CHECK (
                    pg_catalog.btrim(preprocessing_version) <> ''
                    AND preprocessing_version =
                        pg_catalog.btrim(preprocessing_version)
                ),

            -- Require lowercase SHA-256 digest format.

            CONSTRAINT grievance_history_embeddings_content_hash_check
                CHECK (
                    content_hash ~ '^[0-9a-f]{64}$'
                )
        )

        $sql$,
        ext_schema
    );

    RAISE NOTICE
        'Historical grievance embedding table created';

END;
$migration$;

-- ============================================================
-- SECTION 03 — METADATA LOOKUP INDEX
-- ============================================================

CREATE INDEX grievance_history_embeddings_contract_lookup_idx
ON app.grievance_history_embeddings
USING btree
(
    embedding_model,
    model_version,
    preprocessing_version,
    grievance_id
);

-- ============================================================
-- SECTION 04 — AUTOMATIC TIMESTAMP MAINTENANCE
-- ============================================================

DO $migration$
DECLARE
    ext_schema text;

BEGIN

    SELECT n.nspname
    INTO STRICT ext_schema
    FROM pg_catalog.pg_extension e
    JOIN pg_catalog.pg_namespace n
        ON n.oid = e.extnamespace
    WHERE e.extname = 'vector';

    EXECUTE pg_catalog.format(
        $function$

        CREATE FUNCTION app.set_history_embeddings_updated_at()
        RETURNS trigger
        LANGUAGE plpgsql
        SECURITY INVOKER
        SET search_path = ''
        AS $body$

        BEGIN

            -- Preserve the original creation timestamp.

            NEW.created_at := OLD.created_at;

            -- Change updated_at only for meaningful updates.

            IF NEW.grievance_id
                    IS DISTINCT FROM OLD.grievance_id

                OR NEW.embedding
                    OPERATOR(%1$I.<>)
                    OLD.embedding

                OR NEW.embedding_model
                    IS DISTINCT FROM OLD.embedding_model

                OR NEW.model_version
                    IS DISTINCT FROM OLD.model_version

                OR NEW.preprocessing_version
                    IS DISTINCT FROM OLD.preprocessing_version

                OR NEW.embedding_dimension
                    IS DISTINCT FROM OLD.embedding_dimension

                OR NEW.content_hash
                    IS DISTINCT FROM OLD.content_hash

            THEN

                NEW.updated_at := pg_catalog.now();

            ELSE

                NEW.updated_at := OLD.updated_at;

            END IF;

            RETURN NEW;

        END;

        $body$;

        $function$,
        ext_schema
    );

END;
$migration$;

-- Create timestamp maintenance trigger.

CREATE TRIGGER grievance_history_embeddings_set_updated_at
BEFORE UPDATE
ON app.grievance_history_embeddings
FOR EACH ROW
EXECUTE FUNCTION app.set_history_embeddings_updated_at();

-- ============================================================
-- SECTION 05 — ROW LEVEL SECURITY
-- ============================================================

ALTER TABLE app.grievance_history_embeddings
ENABLE ROW LEVEL SECURITY;

-- No client-facing RLS policies are created.
-- Embedding access is restricted to authorized backend paths.

REVOKE ALL PRIVILEGES
ON TABLE app.grievance_history_embeddings
FROM PUBLIC;

REVOKE ALL PRIVILEGES
ON TABLE app.grievance_history_embeddings
FROM anon;

REVOKE ALL PRIVILEGES
ON TABLE app.grievance_history_embeddings
FROM authenticated;

-- Restrict direct execution of the timestamp function.

REVOKE ALL PRIVILEGES
ON FUNCTION app.set_history_embeddings_updated_at()
FROM PUBLIC;

REVOKE ALL PRIVILEGES
ON FUNCTION app.set_history_embeddings_updated_at()
FROM anon;

REVOKE ALL PRIVILEGES
ON FUNCTION app.set_history_embeddings_updated_at()
FROM authenticated;

-- ============================================================
-- SECTION 06 — DATABASE DOCUMENTATION
-- ============================================================

COMMENT ON TABLE app.grievance_history_embeddings IS
'Backend-only normalized historical grievance embeddings for authorized semantic retrieval.';

COMMENT ON COLUMN app.grievance_history_embeddings.id IS
'Unique embedding record identifier.';

COMMENT ON COLUMN app.grievance_history_embeddings.grievance_id IS
'Reference to the original historical grievance.';

COMMENT ON COLUMN app.grievance_history_embeddings.embedding IS
'768-dimensional normalized embedding. Restricted backend access only.';

COMMENT ON COLUMN app.grievance_history_embeddings.embedding_model IS
'Embedding model identifier used during generation.';

COMMENT ON COLUMN app.grievance_history_embeddings.model_version IS
'Reproducible embedding model revision.';

COMMENT ON COLUMN app.grievance_history_embeddings.preprocessing_version IS
'Version of the sanitization and input preparation pipeline.';

COMMENT ON COLUMN app.grievance_history_embeddings.embedding_dimension IS
'Physical vector dimension. Fixed at 768 for this migration.';

COMMENT ON COLUMN app.grievance_history_embeddings.content_hash IS
'Lowercase SHA-256 digest of the canonical sanitized passage input.';

COMMENT ON COLUMN app.grievance_history_embeddings.created_at IS
'Original creation timestamp.';

COMMENT ON COLUMN app.grievance_history_embeddings.updated_at IS
'Timestamp of the most recent meaningful embedding update.';

-- ============================================================
-- SECTION 07 — POST-MIGRATION SCHEMA VERIFICATION
-- ============================================================

DO $verification$
DECLARE
    embedding_table_oid oid;
    vector_type_oid oid;
    ext_schema text;
    column_count integer;
    embedding_id_attnum smallint;
    source_id_attnum smallint;
    target_id_attnum smallint;
    valid_check_count integer;

BEGIN

    embedding_table_oid :=
        pg_catalog.to_regclass(
            'app.grievance_history_embeddings'
        );

    IF embedding_table_oid IS NULL THEN
        RAISE EXCEPTION
            'Embedding table was not created';
    END IF;

    SELECT n.nspname
    INTO STRICT ext_schema
    FROM pg_catalog.pg_extension e
    JOIN pg_catalog.pg_namespace n
        ON n.oid = e.extnamespace
    WHERE e.extname = 'vector';

    SELECT t.oid
    INTO STRICT vector_type_oid
    FROM pg_catalog.pg_type t
    JOIN pg_catalog.pg_namespace n
        ON n.oid = t.typnamespace
    WHERE n.nspname = ext_schema
      AND t.typname = 'vector';

    -- Verify all ten expected columns are present and NOT NULL.

    SELECT COUNT(*)
    INTO column_count
    FROM pg_catalog.pg_attribute a
    WHERE a.attrelid = embedding_table_oid
      AND a.attnum > 0
      AND NOT a.attisdropped
      AND a.attnotnull
      AND (
          (
              a.attname = 'id'
              AND a.atttypid = 'pg_catalog.uuid'::regtype
          )
          OR (
              a.attname = 'grievance_id'
              AND a.atttypid = 'pg_catalog.text'::regtype
          )
          OR (
              a.attname = 'embedding'
              AND a.atttypid = vector_type_oid
              AND a.atttypmod = 768
          )
          OR (
              a.attname = 'embedding_model'
              AND a.atttypid = 'pg_catalog.text'::regtype
          )
          OR (
              a.attname = 'model_version'
              AND a.atttypid = 'pg_catalog.text'::regtype
          )
          OR (
              a.attname = 'preprocessing_version'
              AND a.atttypid = 'pg_catalog.text'::regtype
          )
          OR (
              a.attname = 'embedding_dimension'
              AND a.atttypid = 'pg_catalog.int4'::regtype
          )
          OR (
              a.attname = 'content_hash'
              AND a.atttypid = 'pg_catalog.text'::regtype
          )
          OR (
              a.attname = 'created_at'
              AND a.atttypid = 'pg_catalog.timestamptz'::regtype
          )
          OR (
              a.attname = 'updated_at'
              AND a.atttypid = 'pg_catalog.timestamptz'::regtype
          )
      );

    IF column_count <> 10 THEN
        RAISE EXCEPTION
            'Embedding table column verification failed';
    END IF;

    -- Resolve expected column attribute numbers.

    SELECT attnum
    INTO STRICT embedding_id_attnum
    FROM pg_catalog.pg_attribute
    WHERE attrelid = embedding_table_oid
      AND attname = 'id'
      AND NOT attisdropped;

    SELECT attnum
    INTO STRICT source_id_attnum
    FROM pg_catalog.pg_attribute
    WHERE attrelid = embedding_table_oid
      AND attname = 'grievance_id'
      AND NOT attisdropped;

    SELECT attnum
    INTO STRICT target_id_attnum
    FROM pg_catalog.pg_attribute
    WHERE attrelid =
        'app.mock_grievance_history'::regclass
      AND attname = 'grievance_id'
      AND NOT attisdropped;

    -- Verify primary key.

    IF NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_constraint c
        WHERE c.conrelid = embedding_table_oid
          AND c.contype = 'p'
          AND c.convalidated
          AND c.conkey =
              ARRAY[embedding_id_attnum]::smallint[]
    ) THEN
        RAISE EXCEPTION
            'Embedding primary key verification failed';
    END IF;

    -- Verify exact foreign key source and target.

    IF NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_constraint c
        WHERE c.conrelid = embedding_table_oid
          AND c.contype = 'f'
          AND c.convalidated
          AND c.confrelid =
              'app.mock_grievance_history'::regclass
          AND c.conkey =
              ARRAY[source_id_attnum]::smallint[]
          AND c.confkey =
              ARRAY[target_id_attnum]::smallint[]
          AND c.confdeltype = 'r'
    ) THEN
        RAISE EXCEPTION
            'Embedding foreign key verification failed';
    END IF;

    -- Verify exact composite unique constraint ordering.

    IF NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_constraint c
        WHERE c.conrelid = embedding_table_oid
          AND c.contype = 'u'
          AND c.convalidated
          AND ARRAY(
              SELECT a.attname::text
              FROM pg_catalog.unnest(c.conkey)
                  WITH ORDINALITY AS k(attnum, position)
              JOIN pg_catalog.pg_attribute a
                ON a.attrelid = c.conrelid
               AND a.attnum = k.attnum
              ORDER BY k.position
          ) = ARRAY[
              'grievance_id',
              'embedding_model',
              'model_version',
              'preprocessing_version'
          ]::text[]
    ) THEN
        RAISE EXCEPTION
            'Embedding composite uniqueness verification failed';
    END IF;

    -- Verify all seven freshly created CHECK constraints.

    SELECT COUNT(*)
    INTO valid_check_count
    FROM pg_catalog.pg_constraint c
    WHERE c.conrelid = embedding_table_oid
      AND c.contype = 'c'
      AND c.convalidated
      AND c.conname IN (
          'grievance_history_embeddings_dimension_check',
          'grievance_history_embeddings_vector_dims_check',
          'grievance_history_embeddings_vector_norm_check',
          'grievance_history_embeddings_model_check',
          'grievance_history_embeddings_model_version_check',
          'grievance_history_embeddings_preprocessing_version_check',
          'grievance_history_embeddings_content_hash_check'
      );

    IF valid_check_count <> 7 THEN
        RAISE EXCEPTION
            'Embedding CHECK constraint verification failed';
    END IF;

    RAISE NOTICE
        'Embedding schema and constraint verification passed';

END;
$verification$;

-- ============================================================
-- SECTION 08 — INDEX VERIFICATION
-- ============================================================

DO $verification$
BEGIN

    IF NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_index i

        JOIN pg_catalog.pg_class idx
            ON idx.oid = i.indexrelid

        JOIN pg_catalog.pg_namespace n
            ON n.oid = idx.relnamespace

        JOIN pg_catalog.pg_am am
            ON am.oid = idx.relam

        WHERE i.indrelid =
            'app.grievance_history_embeddings'::regclass

          AND n.nspname = 'app'

          AND idx.relname =
              'grievance_history_embeddings_contract_lookup_idx'

          AND am.amname = 'btree'

          AND i.indisvalid
          AND i.indisready
          AND i.indislive

          AND i.indnkeyatts = 4
          AND i.indnatts = 4

          AND NOT i.indisunique

          AND i.indpred IS NULL
          AND i.indexprs IS NULL

          AND ARRAY(
              SELECT a.attname::text
              FROM pg_catalog.unnest(i.indkey)
                  WITH ORDINALITY AS k(attnum, position)

              JOIN pg_catalog.pg_attribute a
                ON a.attrelid = i.indrelid
               AND a.attnum = k.attnum

              ORDER BY k.position

          ) = ARRAY[
              'embedding_model',
              'model_version',
              'preprocessing_version',
              'grievance_id'
          ]::text[]
    ) THEN

        RAISE EXCEPTION
            'Embedding lookup index verification failed';

    END IF;

    RAISE NOTICE
        'Embedding index configuration verified';

END;
$verification$;

-- ============================================================
-- SECTION 09 — TRIGGER AND FUNCTION VERIFICATION
-- ============================================================

DO $verification$
BEGIN

    -- tgtype = 19 means ROW + BEFORE + UPDATE.

    IF NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_trigger t

        WHERE t.tgrelid =
            'app.grievance_history_embeddings'::regclass

          AND t.tgname =
              'grievance_history_embeddings_set_updated_at'

          AND t.tgfoid =
              'app.set_history_embeddings_updated_at()'::regprocedure

          AND NOT t.tgisinternal

          AND t.tgenabled = 'O'

          AND t.tgtype = 19

          AND t.tgqual IS NULL

          AND t.tgnargs = 0

          AND pg_catalog.cardinality(
              t.tgattr::smallint[]
          ) = 0
    ) THEN

        RAISE EXCEPTION
            'Embedding timestamp trigger verification failed';

    END IF;

    -- Verify function security configuration.

    IF NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_proc p

        WHERE p.oid =
            'app.set_history_embeddings_updated_at()'::regprocedure

          AND p.prorettype =
              'pg_catalog.trigger'::regtype

          AND NOT p.prosecdef

          AND EXISTS (
              SELECT 1
              FROM pg_catalog.unnest(
                  p.proconfig
              ) AS cfg(setting)

              WHERE cfg.setting IN (
                  'search_path=""',
                  'search_path='
              )
          )
    ) THEN

        RAISE EXCEPTION
            'Embedding timestamp function security verification failed';

    END IF;

    RAISE NOTICE
        'Embedding trigger and function verification passed';

END;
$verification$;

-- ============================================================
-- SECTION 10 — SECURITY AND PRIVILEGE VERIFICATION
-- ============================================================

DO $verification$
DECLARE

    client_role text;
    table_privilege text;
    column_privilege text;

BEGIN

    -- Verify Row Level Security.

    IF NOT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_class c
        WHERE c.oid =
            'app.grievance_history_embeddings'::regclass
          AND c.relrowsecurity
    ) THEN

        RAISE EXCEPTION
            'Row Level Security is not enabled';

    END IF;

    -- No client policies should exist at installation.

    IF EXISTS (
        SELECT 1
        FROM pg_catalog.pg_policy p
        WHERE p.polrelid =
            'app.grievance_history_embeddings'::regclass
    ) THEN

        RAISE EXCEPTION
            'Unexpected RLS policies exist on the embedding table';

    END IF;

    -- Verify effective privileges for both client roles.

    FOREACH client_role IN ARRAY ARRAY[
        'anon',
        'authenticated'
    ]

    LOOP

        -- Verify effective table-level privileges.

        FOREACH table_privilege IN ARRAY ARRAY[
            'SELECT',
            'INSERT',
            'UPDATE',
            'DELETE',
            'TRUNCATE',
            'REFERENCES',
            'TRIGGER'
        ]

        LOOP

            IF pg_catalog.has_table_privilege(
                client_role,
                'app.grievance_history_embeddings',
                table_privilege
            ) IS DISTINCT FROM FALSE THEN

                RAISE EXCEPTION
                    'Role % retains unexpected table privilege %',
                    client_role,
                    table_privilege;

            END IF;

        END LOOP;

        -- Verify effective column-level privileges.

        FOREACH column_privilege IN ARRAY ARRAY[
            'SELECT',
            'INSERT',
            'UPDATE',
            'REFERENCES'
        ]

        LOOP

            IF pg_catalog.has_any_column_privilege(
                client_role,
                'app.grievance_history_embeddings',
                column_privilege
            ) IS DISTINCT FROM FALSE THEN

                RAISE EXCEPTION
                    'Role % retains unexpected column privilege %',
                    client_role,
                    column_privilege;

            END IF;

        END LOOP;

        -- Verify direct function execution is restricted.

        IF pg_catalog.has_function_privilege(
            client_role,
            'app.set_history_embeddings_updated_at()',
            'EXECUTE'
        ) IS DISTINCT FROM FALSE THEN

            RAISE EXCEPTION
                'Role % retains unexpected trigger function execution',
                client_role;

        END IF;

    END LOOP;

    RAISE NOTICE
        'RLS and effective client privilege verification passed';

END;
$verification$;

-- ============================================================
-- SECTION 11 — PGVECTOR COSINE SIMILARITY SMOKE TEST
-- ============================================================

DO $verification$
DECLARE

    ext_schema text;
    identical_similarity double precision;
    orthogonal_similarity double precision;
    opposite_similarity double precision;

BEGIN

    SELECT n.nspname
    INTO STRICT ext_schema
    FROM pg_catalog.pg_extension e
    JOIN pg_catalog.pg_namespace n
        ON n.oid = e.extnamespace
    WHERE e.extname = 'vector';

    -- Test the cosine operator using synthetic literal vectors.
    -- These values are never inserted into application tables.

    EXECUTE pg_catalog.format(
        $sql$

        SELECT

            1 - (
                '[1,0,0]'::%1$I.vector(3)
                OPERATOR(%1$I.<=>)
                '[1,0,0]'::%1$I.vector(3)
            ),

            1 - (
                '[1,0,0]'::%1$I.vector(3)
                OPERATOR(%1$I.<=>)
                '[0,1,0]'::%1$I.vector(3)
            ),

            1 - (
                '[1,0,0]'::%1$I.vector(3)
                OPERATOR(%1$I.<=>)
                '[-1,0,0]'::%1$I.vector(3)
            )

        $sql$,
        ext_schema
    )

    INTO
        identical_similarity,
        orthogonal_similarity,
        opposite_similarity;

    IF identical_similarity IS NULL
       OR pg_catalog.abs(
           identical_similarity - 1.0
       ) > 0.000001 THEN

        RAISE EXCEPTION
            'Identical vector similarity verification failed';

    END IF;

    IF orthogonal_similarity IS NULL
       OR pg_catalog.abs(
           orthogonal_similarity
       ) > 0.000001 THEN

        RAISE EXCEPTION
            'Orthogonal vector similarity verification failed';

    END IF;

    IF opposite_similarity IS NULL
       OR pg_catalog.abs(
           opposite_similarity + 1.0
       ) > 0.000001 THEN

        RAISE EXCEPTION
            'Opposite vector similarity verification failed';

    END IF;

    RAISE NOTICE
        'Cosine similarity operator verification passed';

END;
$verification$;

-- ============================================================
-- SECTION 12 — FINAL EMPTY-TABLE CONFIRMATION
-- ============================================================

DO $verification$
DECLARE

    initial_embedding_count bigint;

BEGIN

    SELECT COUNT(*)
    INTO initial_embedding_count
    FROM app.grievance_history_embeddings;

    IF initial_embedding_count <> 0 THEN

        RAISE EXCEPTION
            'Fresh embedding table unexpectedly contains records';

    END IF;

    RAISE NOTICE
        'Initial embedding count: %',
        initial_embedding_count;

    RAISE NOTICE
        'Embedding infrastructure migration completed';

    RAISE NOTICE
        'Embedding data readiness: EMPTY';

END;
$verification$;

-- ============================================================
-- SECTION 13 — COMMIT
-- ============================================================

COMMIT;