# Vector Database Architecture (Phase 4A.1)

## Overview

Phase 4A.1 introduces pgvector-backed vector storage and deterministic cosine-distance retrieval inside PostgreSQL 17 (`app.grievance_history_embeddings`), keeping the authoritative historical corpus (`app.mock_grievance_history`) untouched and read-only for normal metadata queries.

## Architecture

```mermaid
erDiagram
    GRIEVANCE_CATEGORY_MASTER ||--o{ MOCK_GRIEVANCE_HISTORY : classifies
    DEPARTMENT_DIRECTORY ||--o{ MOCK_GRIEVANCE_HISTORY : handles
    TALUKAS ||--o{ MOCK_GRIEVANCE_HISTORY : locates
    MOCK_GRIEVANCE_HISTORY ||--o{ GRIEVANCE_HISTORY_EMBEDDINGS : embeds
```

- **Separate vector table**: Vectors live in `app.grievance_history_embeddings`, referenced by `grievance_id` (`ON DELETE RESTRICT`).
- **No duplicate source of truth**: Categories, departments, talukas, sensitivity flags, resolution text, and dates remain in `app.mock_grievance_history` and `app.grievance_category_master` and are joined dynamically at query time.
- **Lazy ORM isolation**: `HistoricalGrievanceEmbedding.embedding` is marked `deferred=True`, and `grievance` uses `lazy="raise"`, ensuring ordinary history queries never pull 768-dimensional vectors.

## Table Design (`app.grievance_history_embeddings`)

| Column | PostgreSQL Type | Constraints / Default |
|---|---|---|
| `id` | `uuid` | `PRIMARY KEY DEFAULT gen_random_uuid()` |
| `grievance_id` | `text` | `NOT NULL`, `REFERENCES app.mock_grievance_history(grievance_id) ON DELETE RESTRICT` |
| `embedding` | `<ext_schema>.vector(768)` | `NOT NULL`, `vector_dims = 768`, `vector_norm > 0` and `BETWEEN 0.999 AND 1.001` |
| `embedding_model` | `text` | `NOT NULL`, trimmed non-empty |
| `model_version` | `text` | `NOT NULL`, trimmed non-empty |
| `preprocessing_version` | `text` | `NOT NULL`, trimmed non-empty |
| `embedding_dimension` | `integer` | `NOT NULL DEFAULT 768`, `CHECK (embedding_dimension = 768)` |
| `content_hash` | `text` | `NOT NULL`, `CHECK (content_hash ~ '^[0-9a-f]{64}$')` |
| `created_at` | `timestamptz` | `NOT NULL DEFAULT now()`, preserved on updates |
| `updated_at` | `timestamptz` | `NOT NULL DEFAULT now()`, updated only on meaningful content/vector changes |

Composite uniqueness: `(grievance_id, embedding_model, model_version, preprocessing_version)`.

## Initial Model Contract & Contract Isolation

- **Model**: `intfloat/multilingual-e5-base`
- **Dimension**: `768` (physical `vector(768)` column; changing dimension requires a controlled schema migration or a new table)
- **Distance metric**: Cosine distance (`<=>`), cosine similarity `1 - cosine_distance` in `[-1.0, 1.0]`
- **Normalization**: L2-normalized vectors (`||v||_2` within `1.0 ± 1e-3`)
- **Initial preprocessing version**: `v1`
- **Prefixes**: `"passage: "` for historical documents, `"query: "` for incoming citizen complaints
- **Contract isolation**: Every lookup, search, missing/stale candidate query, and coverage calculation isolates rows by `(embedding_model, model_version, preprocessing_version, embedding_dimension)`. Reputable readiness can never combine or pick across different model revisions.

## Extension Schema Placement

Supabase typically installs `vector` in the `extensions` schema, whereas local PostgreSQL setups may use `public` or `extensions`.
- Migration `005_history_embeddings.sql` inspects `pg_catalog.pg_extension` to resolve the actual schema and qualifies `vector(768)`, `vector_dims()`, and `vector_norm()` explicitly.
- `HistoricalEmbeddingRepository` inspects `pg_extension` and `pg_catalog.current_schemas(false)` to use `embedding.cosine_distance(...)` when visible on `search_path` and `OPERATOR(<ext_schema>.<=>)` when `vector` lives in a schema outside `search_path`.

## Security, Metadata Eligibility & Privacy Boundaries

- **Row Level Security**: Enabled on `app.grievance_history_embeddings` with zero broad policies for `anon` or `authenticated`.
- **Privilege restrictions**: `REVOKE ALL` from `PUBLIC`, `anon`, and `authenticated`.
- **Consistent policy eligibility (`_eligible_history_conditions`)**: Both semantic search (`search_similar_history`) and ordinary metadata/existence lookups (`get_metadata_by_grievance_id`, `embedding_exists`) inner-join `app.mock_grievance_history` and `app.grievance_category_master` and enforce:
  - `grievance_category_master.sensitive IS FALSE`
  - `grievance_category_master.identity_hiding IS FALSE`
  - `mock_grievance_history.sensitive IS FALSE`
  - `mock_grievance_history.identity_hiding IS FALSE`
- **Reclassification safety**: If a previously eligible historical grievance or its category is later marked `sensitive = true` or `identity_hiding = true`, existing embeddings remain stored for auditability, while ordinary metadata lookups, existence checks, candidate discovery, coverage numerator, and retrieval fail closed immediately.
- **Pre-LIMIT policy filtering**: `search_similar_history` applies all policy and metadata filters in SQL *before* `ORDER BY` and `LIMIT`.
- **No raw text or raw vectors in public contracts**: `EmbeddingMetadata`, `EmbeddingSearchResult`, and `EmbeddingSearchResponse` exclude vectors, complaint text, resolution text, citizen feedback, and placeholder contacts.

## Coverage, Freshness & Readiness States

- `Infrastructure readiness`: `PASS` when all 32 mandatory structural, security, and operator checks pass; `FAIL` otherwise.
- `Embedding data readiness`:
  - `EMPTY`: zero compatible eligible embeddings exist.
  - `PARTIAL`: some, but not all, eligible historical grievances are embedded for the explicitly selected contract.
  - `READY`: all eligible historical grievances are covered (and current when `--evaluate-freshness` is enabled) for the explicitly selected contract.
  - `STALE`: all eligible historical grievances have rows for the selected contract, but `--evaluate-freshness` detected outdated `content_hash` digests.
  - `CONTRACT_REQUIRED`: embeddings exist in the table, and the verifier was invoked without `--model-version` (never masks a partial revision behind another complete revision).
  - `NO_ELIGIBLE_DATA`: zero policy-eligible historical grievances exist.
  - `UNAVAILABLE`: infrastructure verification failed or invalid contract CLI options were supplied.
- `Freshness`: `NOT_EVALUATED` by default; `CURRENT`, `STALE`, or `EMPTY` when `--evaluate-freshness` is passed with `--model-version`.

## Exact vs Approximate Search (HNSW)

Exact cosine sequential scan is the baseline for the current ~800-row dataset, delivering 100% recall without HNSW memory/build overhead. An optional HNSW script (`scripts/sql/optional/005_history_embeddings_hnsw.sql`) is provided for future scale-out once corpus size grows and filtered recall is benchmarked against exact search.

## Data Lifecycle & Ingestion Boundaries

- Repositories never call `commit()`, `rollback()`, or `close()`.
- `HistoricalEmbeddingService` provides explicit atomic transaction boundaries (`store_embedding`, `store_embedding_batch`) with `MAX_EMBEDDING_BATCH_SIZE = 100`.
- `ON CONFLICT ... DO UPDATE ... WHERE (content_hash IS DISTINCT FROM ... OR embedding OPERATOR(<schema>.<>) ...)` skips redundant writes and preserves `updated_at` on identical upserts.

## Troubleshooting

- **`operator does not exist: extensions.vector <=> ...`**: Ensure queries use `HistoricalEmbeddingRepository` or `SET LOCAL search_path = public, extensions;` in manual SQL sessions.
- **`vector_norm` check constraint failure**: Ensure embeddings are L2-normalized before calling `store_embedding` / `store_embedding_batch`.
- **Missing or excluded grievance**: Records belonging to `sensitive = true` or `identity_hiding = true` categories are intentionally excluded from default ingestion, metadata lookup, and retrieval.
