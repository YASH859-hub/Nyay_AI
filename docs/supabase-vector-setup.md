# Hosted Supabase Vector Setup (Phase 4A.1)

Do **not** run automatic migrations against hosted Supabase. Execute the steps below manually in the Supabase SQL Editor.

## 1. Pre-Migration Inspection

Run `SQL-01` through `SQL-03` from `scripts/sql/verification/phase_4a1_embeddings.sql` inside a read-only transaction:

```sql
BEGIN TRANSACTION READ ONLY;

SELECT current_setting('server_version') AS postgres_version;

SELECT e.extname, n.nspname AS extension_schema, e.extversion AS extension_version
FROM pg_catalog.pg_extension e
JOIN pg_catalog.pg_namespace n ON n.oid = e.extnamespace
WHERE e.extname = 'vector';

SELECT c.column_name, c.data_type, c.udt_name, c.is_nullable, tc.constraint_name, tc.constraint_type
FROM information_schema.columns c
LEFT JOIN information_schema.key_column_usage kcu
  ON kcu.table_schema = c.table_schema AND kcu.table_name = c.table_name AND kcu.column_name = c.column_name
LEFT JOIN information_schema.table_constraints tc
  ON tc.constraint_schema = kcu.constraint_schema AND tc.constraint_name = kcu.constraint_name AND tc.constraint_type = 'PRIMARY KEY'
WHERE c.table_schema = 'app' AND c.table_name = 'mock_grievance_history' AND c.column_name = 'grievance_id';

ROLLBACK;
```

Confirm:
- `vector` extension is installed (typically in `extensions` schema) and its version (e.g., `0.8.2`).
- `app.mock_grievance_history.grievance_id` is `text`, `is_nullable = 'NO'`, and has `PRIMARY KEY`.

## 2. Apply Migration 005

Execute the full contents of [`scripts/sql/migrations/005_history_embeddings.sql`](../scripts/sql/migrations/005_history_embeddings.sql) in the Supabase SQL Editor.
- Migration 005 automatically detects the `vector` extension schema (`extensions` or `public`), creates `app.grievance_history_embeddings`, attaches check constraints and indexes, enables RLS, and revokes `PUBLIC`, `anon`, and `authenticated` privileges.
- Do **not** run `scripts/sql/optional/005_history_embeddings_hnsw.sql` automatically; exact cosine search is the baseline for ~800 rows.

## 3. Post-Migration Read-Only Verification

1. Run the entire [`scripts/sql/verification/phase_4a1_embeddings.sql`](../scripts/sql/verification/phase_4a1_embeddings.sql) in the Supabase SQL Editor.
2. Expected initial state (zero embeddings):
   - `embedding_table_exists = true`, `rls_enabled = true`, `policy_count = 0`
   - `anon` and `authenticated` have `false` for `SELECT/INSERT/UPDATE/DELETE` and zero column grants
   - `embedding_count = 0`, `data_readiness = 'EMPTY'`
   - `duplicate_contract_groups = 0`, `orphan_embedding_count = 0`, `invalid_dimension_count = 0`, `invalid_norm_count = 0`
   - `SQL-20` returns `similarity_a = 1.000000`, `similarity_b = 0.800000`, `similarity_c = 0.000000`, `similarity_d = -1.000000`
3. Optionally run the Python verifier locally against a read-only connection:
   ```powershell
   uv run python -m scripts.verify_embeddings
   ```
   Confirm `Infrastructure readiness: PASS`, `Embedding data readiness: EMPTY`, `FINAL RESULT: PASS`.

## 4. Verification After Authorized Ingestion

Once Deven completes authorized batch ingestion, re-run `phase_4a1_embeddings.sql` and `python -m scripts.verify_embeddings`:
- `embedding_count > 0`
- `missing_eligible_count = 0`, `coverage_percentage = 100.00` (when `READY`)
- `duplicate_contract_groups = 0`, `orphan_embedding_count = 0`, `invalid_dimension_count = 0`, `invalid_norm_count = 0`
- `SQL-22` returns top-5 eligible completed matches with zero sensitive/identity-hidden rows.
