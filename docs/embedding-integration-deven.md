# Embedding Integration Guide for Deven (Phase 4A.1)

This document defines the Python storage, ingestion, and semantic retrieval contract for the AI/RAG layer.

## 1. Branch & Environment

- **Branch**: `dev/yash` (phase 4A.1 storage & retrieval foundation)
- **Dependency**: `pgvector==0.5.1` (pinned in `backend/requirements.txt`)
- **Install / sync**:
  ```powershell
  uv pip install -r backend/requirements.txt
  uv pip check
  ```

## 2. Imports

```python
from sqlalchemy.orm import Session

from backend.app.database.session import get_session_factory
from backend.app.repositories import HistoricalEmbeddingRepository
from backend.app.schemas import (
    DEFAULT_EMBEDDING_DIMENSION,
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_PREPROCESSING_VERSION,
    EmbeddingCreate,
    build_canonical_passage,
    compute_content_hash,
    format_query_input,
)
from backend.app.services import HistoricalEmbeddingService
from backend.app.services.exceptions import (
    ServiceUnavailableError,
    ServiceValidationError,
)
```

## 3. Model & Preprocessing Contract

| Parameter | Value |
|---|---|
| `embedding_model` | `"intfloat/multilingual-e5-base"` |
| `model_version` | Exact pinned revision string (e.g. HuggingFace commit SHA or release tag, non-empty) |
| `preprocessing_version` | `"v1"` |
| `embedding_dimension` | `768` |
| Normalization | L2-normalized (`||v||_2 ≈ 1.0`, tolerance `±1e-3`) |
| Document prefix | `"passage: <sanitized complaint>"` |
| Query prefix | `"query: <sanitized citizen complaint>"` |
| Content hash | Lowercase SHA-256 hex digest of UTF-8 `canonical_passage` |

- Always normalize text with `build_canonical_passage` (applies NFC Unicode normalization preserving Marathi/Hindi Devanagari characters, collapses whitespace, applies deterministic PII redaction, and prepends `"passage: "`).
- Compute `content_hash = compute_content_hash(canonical_passage)`.
- For live queries, format with `format_query_input(sanitized_query_text)` before encoding with E5.

## 4. Discovering Missing & Stale Candidates

```python
session_factory = get_session_factory()
with session_factory() as session:
    service = HistoricalEmbeddingService(HistoricalEmbeddingRepository(session))

    missing = service.get_missing_candidates(
        embedding_model="intfloat/multilingual-e5-base",
        model_version="e5-base-rev-2026-01",
        preprocessing_version="v1",
        limit=50,
        offset=0,
    )
    # Each item provides:
    #   item.grievance_id
    #   item.sanitized_complaint_text
    #   item.canonical_passage   ("passage: ...")
    #   item.content_hash        (64-char SHA-256)

    stale = service.check_embedding_freshness(
        embedding_model="intfloat/multilingual-e5-base",
        model_version="e5-base-rev-2026-01",
        preprocessing_version="v1",
        limit=50,
        offset=0,
    )
```

`get_missing_candidates` and `check_embedding_freshness` automatically restrict candidates to **eligible** non-sensitive, non-identity-hidden categories evaluated against `app.grievance_category_master`.

## 5. Storing Single & Batch Embeddings

```python
def synthetic_unit_vector(dim: int = 0) -> list[float]:
    """Synthetic test vector only — replace with real L2-normalized E5 output."""
    vec = [0.0] * 768
    vec[dim] = 1.0
    return vec

with session_factory() as session:
    service = HistoricalEmbeddingService(HistoricalEmbeddingRepository(session))

    passage, digest = service.prepare_passage("Water supply disrupted in ward 3")
    vector = synthetic_unit_vector(0)  # encode(passage, normalize_embeddings=True)

    metadata = service.store_embedding(
        grievance_id="H0001",
        embedding=vector,
        embedding_model="intfloat/multilingual-e5-base",
        model_version="e5-base-rev-2026-01",
        preprocessing_version="v1",
        content_hash=digest,
    )
```

Batch ingestion (atomic, max 100 items per call, all items sharing one contract):

```python
batch_items = [
    EmbeddingCreate(
        grievance_id=cand.grievance_id,
        embedding=synthetic_unit_vector(0),
        embedding_model="intfloat/multilingual-e5-base",
        model_version="e5-base-rev-2026-01",
        preprocessing_version="v1",
        content_hash=cand.content_hash,
    )
    for cand in missing
]
batch_result = service.store_embedding_batch(batch_items)
# batch_result.inserted_count, batch_result.updated_count, batch_result.unchanged_count
```

## 6. Semantic Similarity Search

```python
with session_factory() as session:
    service = HistoricalEmbeddingService(HistoricalEmbeddingRepository(session))

    results = service.search_similar_cases(
        query_embedding=synthetic_unit_vector(0),  # encode(format_query_input(...))
        embedding_model="intfloat/multilingual-e5-base",
        model_version="e5-base-rev-2026-01",
        preprocessing_version="v1",
        top_k=5,
        min_similarity=0.5,        # optional, in [-1.0, 1.0]
        category_id=None,          # optional filter
        department_id=None,        # optional filter
        taluka=None,               # optional filter (validated against app.talukas)
        completed_only=True,       # default True: completed precedents with resolution text
    )
```

### Returned Structure (`EmbeddingSearchResponse`)

- `items`: tuple of `EmbeddingSearchResult`:
  - `grievance_id`, `category_id`, `category`, `subcategory`, `department_id`, `taluka`
  - `similarity_score` (`1 - cosine_distance`, range `[-1.0, 1.0]`, **not** a calibrated probability or policy decision)
  - `cosine_distance` (`[0.0, 2.0]`)
  - `submission_date`, `resolution_date`, `resolution_days`, `sla_days`, `resolution_status` (`"COMPLETED"` or `"INCOMPLETE"`), `priority`
  - `has_resolution_evidence` (`bool`), `evidence_reference` (`"history:<grievance_id>"`)
- `returned_count`, `requested_top_k`, `embedding_model`, `model_version`, `preprocessing_version`, `completed_only`, `distance_metric` (`"cosine"`).

## 7. Privacy & Evidence Retrieval Rules

1. Sensitive (`sensitive = true`) and identity-hidden (`identity_hiding = true`) records are **always** excluded at the database level before `ORDER BY` and `LIMIT`.
2. `search_similar_cases` never returns raw complaint text, raw resolution text, citizen feedback, or raw vectors.
3. For authorized downstream RAG evidence summaries (after Phase 4B authorization or trusted internal workflows), fetch approved sanitized resolution details separately via `HistoricalGrievanceService.get_evidence_metadata` or `HistoricalGrievanceRepository.list_evidence_candidates` with strict redaction—never fabricate evidence summaries.
4. Do not treat `similarity_score` as classification confidence, SLA risk, or auto-closure authority.

## 8. Error Handling & Retries

- `ServiceValidationError`: invalid dimensions, NaN/Inf, unnormalized vector, unknown/ineligible `grievance_id`, unsupported model/preprocessing version, duplicate batch key. Do **not** retry without fixing inputs.
- `ServiceUnavailableError`: transient PostgreSQL/pooler error. Safe to retry with exponential backoff because `store_embedding` and `store_embedding_batch` are idempotent.

## 9. Local Docker Testing & Quality Benchmarking

- See `docs/local-vector-database-testing.md` to run against the local pgvector container (`127.0.0.1:54330`).
- Synthetic unit-basis vectors validate SQL/pgvector numerical correctness; multilingual semantic recall/MRR benchmarking on real Marathi/Hindi/English queries belongs to Deven's evaluation phase (`evaluation/`).
- Live citizen grievances will follow a compatible table or ingestion hook after Phase 4B auth and Phase 4C workflow orchestration.
