# Retrieval Profiling & Evaluation Plan (D01 / D03)

Read-only profiling baseline for `data/raw/` on `dev/deven`. Raw CSV files are never modified.

## 1. CSV Encoding & Join Verification (Share with Raj)

Run `python scripts/index_history.py` from the repository root to reproduce these numbers.

- **Encoding:** `utf-8-sig` (UTF-8 with BOM safe)
- **Tables & counts:**
  - `department_directory.csv`: **20** departments (all `is_real_contact == false`)
  - `grievance_category_master.csv`: **30** categories
  - `mock_grievance_history.csv`: **800** rows (`data_origin == SYNTHETIC_DEMO`)
- **Joins:**
  - Unmapped `category_id`: **0**
  - Unmapped `department_id`: **0**
  - `category_id -> responsible_department_id` mismatches: **0**
  - Empty `resolution_text` on `Resolved`/`Closed` rows: **0**
- **Talukas (16):** `Ardhapur`, `Bhokar`, `Biloli`, `Degloor`, `Dharmabad`, `Hadgaon`, `Himayatnagar`, `Kandhar`, `Kinwat`, `Loha`, `Mahur`, `Mudkhed`, `Mukhed`, `Naigaon`, `Nanded`, `Umri`
- **Language finding:** `0` of the 800 history rows contain Devanagari characters. All historical complaints are English, so multilingual dense retrieval (`intfloat/multilingual-e5-base`, 768-dim) is essential for Marathi/Hindi queries.

## 2. Corpus Splits & Record Eligibility

| Pool | Count | Rule | Consumer |
|---|---:|---|---|
| `eligible_non_sensitive_evidence` | **435** | `status in {"Resolved", "Closed"}`, `sensitive == false`, `identity_hiding == false`, non-empty `resolution_text` | A03 historical evidence (non-sensitive scope) |
| `sensitive_resolved_restricted` | **61** | `status in {"Resolved", "Closed"}` and (`sensitive == true` or `identity_hiding == true`) | Excluded from general non-sensitive retrieval; requires authorized scope |
| `active_complaints_for_incidents` | **304** | `status in {"Submitted", "In Progress"}` (`In Progress`: 220, `Submitted`: 84) | A04 incident matching (never returned as resolution evidence) |

Additional audit observation:
- `resolution_actor`: `HUMAN_OFFICER` = 403, `NOT_RESOLVED` = 304, `AI_SYSTEM_DEMO` = 93 (`ai_auto_closed == True`: 93). Historical `AI_SYSTEM_DEMO` rows must remain clearly distinguished from live `AI_SYSTEM` actions.

## 3. Redaction & Hashing Rules

Before indexing or writing any derived JSONL under `data/processed/retrieval/`:
- Email addresses -> `[REDACTED_EMAIL]`
- Aadhaar-like spaced/dashed 12-digit patterns -> `[REDACTED_ID]`
- PAN-like alphanumeric IDs -> `[REDACTED_ID]`
- 10-to-12 digit phone/ID numbers (optional `+91`) -> `[REDACTED_NUMBER]`
- **Note (Phase 4A.1 alignment):** Yash's merged `HistoricalEmbeddingService` (`app.grievance_history_embeddings`) uses **`intfloat/multilingual-e5-base`** (768-dim, immutable commit SHA `model_version`, `preprocessing_version: "v1"`), computes `content_hash` over `build_canonical_passage(...)`, and returns metadata + `evidence_reference: "history:<grievance_id>"` (never raw text or vectors from the vector layer itself). A03 hydrates approved redacted resolution text separately only after scope verification.

## 4. Evaluation Fixture (`data/evaluation/retrieval_queries.jsonl`)

Held-out synthetic queries covering:
- **Positive English matches:** `RET-Q01` (`GRV-00008`), `RET-Q02` (`GRV-00010`)
- **Cross-language Devanagari paraphrases:** `RET-Q03` (Hindi -> `GRV-00008`), `RET-Q04` (Marathi -> `GRV-00010`), `RET-Q05` (Marathi -> `GRV-00005`)
- **Weak / no-match abstentions:** `RET-Q06` (English), `RET-Q07` (Marathi)

Keep expected labels out of prompts and retrieval queries.

## 5. Proposed Interfaces (Confirm with Yash & Haroon)

### A03 Historical Evidence (Yash -> Deven)
- **Input:** `query` (redacted), `locale` (`en`/`hi`/`mr`), verified caller/case `scope` (`category_id`, `taluka`, `include_sensitive`), bounded `k` (default `3`).
- **Output:**
  - `evidence[]`: `history_id`, `resolution_text_redacted`, `score_type` (`cosine`, `rrf_rank`, or `rerank_score`), `score`, `why_relevant`.
  - `abstained`: `bool`, `reason` (`insufficient_evidence` when empty).
  - Never treat past resolutions as verified current diagnoses or RRF ranks as probabilities.

### A04 Incident Candidates (Deven -> Yash)
- **Input:** active grievance metadata + redacted complaint text.
- **Output:** `candidate_incident_id` (or `null`), `matching_factors[]`, `differences[]`, `time_window`, `review_recommendation`.
- Grouping happens only after authorized review; every individual reference ID and dispute right is preserved.

### Examples for Haroon
- **Supported match:** `RET-Q01` -> cites `GRV-00008` (`C025`, Hadgaon, Closed) with redacted rationale.
- **Honest abstention:** `RET-Q06` -> `evidence: []`, `abstained: true`, `reason: "insufficient_evidence"`.
