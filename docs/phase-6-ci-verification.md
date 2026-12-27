# Phase 6 & Phase 6.1 — AI Orchestration, PostgreSQL Checkpoints & CI Verification

## Six-Agent Ownership & Integration Boundaries

| Agent | Owner | Scope & Integration Contract |
|---|---|---|
| **A01** | Yash | Multilingual intake (EN/HI/MR), Ollama (`qwen3:8b`) structured extraction, deterministic offline fallback, taluka/location consistency & clarification loop |
| **A02** | Yash | Deterministic policy & sensitive/hardship/risk gatekeeper (`CURRENT_MASTER`, `R1`–`R6`, never overridden by LLM or client hints) |
| **A03** | Deven | Scoped historical precedent retrieval (`PgVectorRetrievalSearchAdapter` + E5 + pgvector/hybrid/rerank), preserves true `score_type` (`cosine_similarity`, `rrf_rank_score`, `rerank_score`, `lexical_score`) & `cosine_similarity` |
| **A04** | Deven | Active incident & recurrence matching (`GrievanceIncidentSearchAdapter`), receives authoritative verified case metadata (`title`, `description_redacted`, `location_description_redacted`, `status`, `priority`, `submitted_at`, `is_sensitive`, `identity_hiding`), never auto-merges |
| **A05** | Yash (SLA) / Raj (Prediction) | Authoritative SLA countdown (`compute_sla_metrics`) + advisory `predict_deadline` cohort integration, survival-risk urgent review (`effective_review_priority`) without mutating `stored_priority`, `CLOSED` guard |
| **A06** | Yash | Resolution verification & accountability guard (`can_close=False`, enforces sensitive, survival-risk, reopened, and citizen-confirmation vetoes) |
| **Speech** | Raj / Yash | Server-side Sarvam adapter (`prepare_input`) + authenticated `POST /api/v1/ai/speech/transcribe` (releases auth DB session before Sarvam HTTP) returning an editable redacted draft |
| **Frontend** | Haroon | React portals consuming allowlisted `CitizenAIIntakeResponse` on `/api/v1/ai/intake/*` and `AIOrchestrationResponse` on `/api/v1/ai/copilot/analyze` |

## Architecture, Pool & Hosted Database Compatibility

- **Checkpointer**: Production runtime paths use `langgraph-checkpoint-postgres==3.3.0` with `psycopg-pool==3.3.4` (`get_postgres_checkpointer`) scoped strictly to schema `app` via connection `configure` (`SET search_path TO app, pg_catalog`), `prepare_threshold=0`, `autocommit=True`, and `dict_row`.
- **Session-Pooler vs Transaction-Pooler Compatibility**: `PostgresSaver` relies on session-level `SET search_path TO app, pg_catalog` (`_configure_app_connection`) and pooled multi-statement lifecycle. Use a **direct PostgreSQL connection** or **Supabase Session Pooler (port `5432`)**. **Transaction poolers (port `6543`) are unsupported** and are explicitly rejected with `DatabaseNotConfiguredError`.
- **No Runtime DDL**: The FastAPI application never runs `PostgresSaver.setup()` at runtime. `verify_checkpoint_schema()` inspects `app.checkpoint_migrations` (`v=0..9` exact set), absence of shadow tables in `public`, exact ordered primary keys, index parent tables & `thread_id` keys, column types/nullability/defaults (`parent_checkpoint_id`, `checkpoints.type`, `checkpoint_blobs.blob`, `checkpoint_writes.type` nullable; `checkpoint_ns`, `metadata`, `task_path` defaults), RLS enabled, zero `PUBLIC`/`anon`/`authenticated` access, and effective runtime RLS visibility, failing closed with `ServiceUnavailableError` (`HTTP 503`) with zero silent `MemorySaver` fallback.
- **Migration 009 Hosted Status**: `scripts/sql/migrations/009_ai_checkpoints.sql` is reported by the project owner as already applied to the hosted Supabase database (not independently executed or modified during Phase 6.1 verification). It remains immutable: `ENABLE ROW LEVEL SECURITY` with zero policies and all `PUBLIC`/`anon`/`authenticated` privileges revoked. Note: a non-owner, non-`BYPASSRLS` runtime role with table `GRANT`s cannot read/write RLS-enabled tables without explicit role-scoped policies; keep `app.checkpoints` access restricted to the backend role (`BYPASSRLS` or dedicated owner/policy) and never use the Supabase service-role HTTP secret key as a database login.
- **Short-Lived DB Sessions Before External Inference**: `require_citizen_released` closes the authentication DB session before endpoint execution begins, and `execute_citizen_intake_released` snapshots master catalogues and computes E5 query embeddings outside any open DB transaction (`0` checked-out sessions during Ollama HTTP inference, Sarvam transcription, or embedding init).

## Privacy, Response Separation & Fallback Contracts

- **Dedicated Citizen vs Staff Schemas**:
  - Citizen endpoints (`POST /api/v1/ai/intake/analyze`, `POST /api/v1/ai/intake/{thread_id}/confirm`) return strict allowlist `CitizenAIIntakeResponse` (`draft`, `clarification`, `submission_ready`, `requires_clarification`, `requires_confirmation`, `human_review_required`) excluding historical grievance IDs, resolution text, retrieval scores, `a02` rules/decisions, `a03`/`a04`/`a05`/`a06` payloads, and internal `trace` entries.
  - Staff copilot (`POST /api/v1/ai/copilot/analyze`) returns `AIOrchestrationResponse` strictly within authorized departments (`require_staff`).
- **Pre-Checkpoint Redaction & Canonicalization**: Centralized helpers (`prepare_initial_checkpoint_state`, `prepare_resume_clarifications`, `sanitize_verified_case_for_checkpoint`) redact free text and canonicalize `category_id`, `taluka_name`, and `locale` against `CURRENT_MASTER` **prior** to `graph.invoke(...)` or `Command(resume=...)`, storing only boolean invalidation flags instead of unvalidated input strings.
- **Advisory Prediction Limitations**: A05 `predict_deadline` integrates historical cohort metadata (`list_evidence_metadata`, zero complaint/resolution text) strictly as advisory context (`prediction_available`, `deadline_risk`, `risk_level`, `prediction_reason`, `historical_sample_size`, `fallback_used`). When `submitted_at` is missing or the cohort fails/is empty, A05 falls back cleanly (`fallback_used=True`) while retaining authoritative `compute_sla_metrics` deadlines and survival-risk urgent escalation (`effective_review_priority="CRITICAL"` without altering `stored_priority`).
- **Speech & AI Fallbacks**: When Sarvam is unconfigured or fails, `/api/v1/ai/speech/transcribe` returns `fallback="text_or_retry"` with `editable=True`. When Ollama is unavailable or times out, A01 falls back deterministically (`fallback_used=True`) and requests citizen clarification without auto-submitting or auto-closing (`can_close=False`).

## Checkpoint Retention and Cleanup Requirements

1. **Completed Draft Threads**: Interactive citizen intake checkpoint threads (`track=INTAKE_DRAFT`) are short-lived draft coordination state. Completed or abandoned `checkpoints`, `checkpoint_blobs`, and `checkpoint_writes` rows older than **30 days** (where no active pending interrupt remains) should be pruned cleanly by a scheduled maintenance batch keyed strictly on `thread_id`, never by runtime endpoints and never by `TRUNCATE`.
2. **Never Truncate Live Tables**: `TRUNCATE` on `app.checkpoint_*` tables is forbidden outside disposable local test databases; retention cleanup must delete expired `thread_id` records atomically across `checkpoint_writes`, `checkpoint_blobs`, and `checkpoints` inside bounded transactions.
3. **Preservation Across Rollouts**: Applying `009_ai_checkpoints.sql` uses `CREATE TABLE IF NOT EXISTS` and `ON CONFLICT (v) DO NOTHING`, preserving existing checkpoint state during reapplication. Guarded rollback (`scripts/sql/rollback/009_ai_checkpoints.sql`) refuses execution unless `app.allow_ai_checkpoint_rollback = 'true'` is explicitly set AND checkpoint tables are empty.
4. **Zero Sensitive Artifacts**: Diagnostic scripts, CI summaries, and artifacts must never dump raw checkpoint JSON/bytes, vector payloads, credentials, or raw grievance descriptions.

## Offline & PostgreSQL 17 CI Verification

### Local Offline Verification (No Docker Required)

```powershell
$env:RUN_DB_INTEGRATION_TESTS = "false"
uv pip check
uv run python -m scripts.export_openapi
uv run python -m scripts.verify_ai_checkpoints --offline
uv run python -m pytest -q backend/tests/test_ai_checkpoints.py backend/tests/test_ai_agent_imports.py backend/tests/test_langgraph_orchestration.py backend/tests/test_ai_checkpoints_ci.py
uv run python -m pytest -q backend/tests -m "not integration"
```

### Dedicated GitHub Actions Workflow (`.github/workflows/phase-6-postgres.yml`)

Runs on `ubuntu-24.04` with `pgvector/pgvector:pg17` (`nyay_grievance_test`), verifying:
- Migration `009` fresh install, idempotent reapplication, and Baseline A shared/embedding preservation.
- Strictly read-only SQL verification (`scripts/sql/verification/phase_6_ai_checkpoints.sql`).
- Live `PostgresSaver` lifecycle, pool close/recreate, Unicode (Marathi/Hindi/English), concurrent threads, 6-agent regression (`backend/tests/test_ai_checkpoints_integration.py`), and Phase 6.1 Postgres regression (`backend/tests/test_ai_phase_6_1_integration.py`) under least-privileged role `nyay_ai_runtime`.
- Isolated disposable database fault injections (`backend/tests/test_ai_checkpoints_fault_injection.py` and `backend/tests/test_ai_phase_6_1_fault_injection.py`).
- Repeated `python -m scripts.verify_ai_checkpoints --docker` passes, JUnit XML zero-skip enforcement, and Baseline B canonical row/digest preservation.

### Dedicated GitHub Actions Workflow (`.github/workflows/phase-6-2-postgres.yml`)

Runs on `ubuntu-24.04` with `pgvector/pgvector:pg17` on port `54331` (`nyay_grievance_test`), verifying:
- Prerequisite Migrations `004`–`009` + pre-010 Baseline A fingerprint.
- Migration `010` fresh install, idempotent reapplication (`DO $drift$` contract check), guarded empty rollback & reinstall, populated rollback refusal, and strictly read-only SQL verification (`scripts/sql/verification/phase_6_2_notifications.sql`).
- Live PG17 integration & fault-injection suites (`test_notification_integration.py`, `test_notification_fault_injection.py`) plus unit/contract suites under `nyay_notify_runtime` (`NOBYPASSRLS`).
- Repeated `python -m scripts.verify_notifications --docker` runs, JUnit XML zero-skip enforcement, and Baseline B preservation.

### Hosted Supabase Manual Verification (Read-Only Check)

1. Run `scripts/sql/verification/phase_6_ai_checkpoints.sql` inside the Supabase SQL Editor (`BEGIN TRANSACTION READ ONLY;`) and confirm all 7 result sets pass.
