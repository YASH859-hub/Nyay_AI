# Hosted Supabase Vector Setup (Phase 4A.1)

> [!IMPORTANT]
> Migration `005_history_embeddings.sql` is **already deployed** to the project's hosted Supabase database and is deliberately a **fresh-installation-only** script. **Do not reapply Migration 005 to the existing hosted Supabase table**, and never execute automatic migrations or mutations against hosted Supabase.

## 1. Existing Hosted Verification (Read-Only)

1. Run [`scripts/sql/verification/phase_4a1_embeddings.sql`](../scripts/sql/verification/phase_4a1_embeddings.sql) inside the Supabase SQL Editor (`BEGIN TRANSACTION READ ONLY; ... ROLLBACK;`).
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

## 2. Verification After Authorized Ingestion

Once Deven completes authorized batch ingestion for a specific model revision, pass `--model-version` explicitly:

```powershell
uv run python -m scripts.verify_embeddings `
  --embedding-model intfloat/multilingual-e5-base `
  --model-version "<pinned-e5-revision>" `
  --preprocessing-version v1 `
  --evaluate-freshness
```

And inspect `SQL-21` (per-contract coverage) and `SQL-22` (privacy-filtered metadata search) in `phase_4a1_embeddings.sql`:
- `missing_eligible_count = 0`, `coverage_percentage = 100.00` for the target contract (`READY`, `Freshness: CURRENT`)
- `duplicate_contract_groups = 0`, `orphan_embedding_count = 0`, `invalid_dimension_count = 0`, `invalid_norm_count = 0`
- `SQL-22` returns eligible completed matches with zero sensitive/identity-hidden rows.

## 3. Fresh Installation on an Independent New Environment

If provisioning a brand-new Supabase/PostgreSQL environment where `app.grievance_history_embeddings` does not yet exist:

1. Run `SQL-01` through `SQL-03` from `scripts/sql/verification/phase_4a1_embeddings.sql` inside `BEGIN TRANSACTION READ ONLY; ... ROLLBACK;` to verify PostgreSQL 17, `vector` extension schema/version, and `app.mock_grievance_history.grievance_id` (`text`, `NOT NULL`, `PRIMARY KEY`).
2. Execute [`scripts/sql/migrations/005_history_embeddings.sql`](../scripts/sql/migrations/005_history_embeddings.sql) once in the SQL Editor.
3. Do **not** run `scripts/sql/optional/005_history_embeddings_hnsw.sql` automatically; exact cosine search is the baseline for ~800 rows.
4. Run `phase_4a1_embeddings.sql` and `python -m scripts.verify_embeddings` to confirm `Infrastructure readiness: PASS`.
