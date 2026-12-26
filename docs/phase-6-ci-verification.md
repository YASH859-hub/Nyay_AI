# Phase 6 — AI Orchestration, PostgreSQL Checkpoints & CI Verification

## Architecture & Schema Summary

- **Checkpointer**: Production runtime paths use `langgraph-checkpoint-postgres==3.3.0` with `psycopg-pool==3.3.4` (`get_postgres_checkpointer`) scoped strictly to schema `app` via connection `configure` (`SET search_path TO app, pg_catalog`), `prepare_threshold=0`, `autocommit=True`, and `dict_row`.
- **No Runtime DDL**: The FastAPI application never runs `PostgresSaver.setup()` at runtime. `verify_checkpoint_schema()` inspects `app.checkpoint_migrations` (`v=0..9`), `app.checkpoints`, `app.checkpoint_blobs`, `app.checkpoint_writes`, primary keys, indexes, column contracts, and `search_path`, failing closed with `ServiceUnavailableError` (`HTTP 503`) if unconfigured or unmigrated, with zero silent fallback to `MemorySaver`.
- **Migration 009 (`scripts/sql/migrations/009_ai_checkpoints.sql`)**:
  - Creates the 4 `PostgresSaver` v0..9 compatible tables inside `app` with no `CREATE INDEX CONCURRENTLY` (safe in Supabase SQL Editor transactions).
  - Enables Row Level Security (`ENABLE ROW LEVEL SECURITY`) on all 4 tables with zero `PUBLIC`, `anon`, or `authenticated` table/column privileges.
- **Least-Privileged Runtime Role**:
  - Operational runtime connections do not require `SUPERUSER`, `CREATEDB`, `CREATEROLE`, schema `CREATE`, table DDL, or `checkpoint_migrations` mutation rights—only `USAGE` on `app`, `SELECT` on `app.checkpoint_migrations`, and `SELECT, INSERT, UPDATE, DELETE` on `app.checkpoints`, `app.checkpoint_blobs`, `app.checkpoint_writes` (plus read-only `SELECT` on master/reference/grievance/history tables).

## Privacy, Authorization & Secret Protection

- **Pre-Checkpoint Redaction**: `NyaySaathiOrchestrator` and `execute_citizen_intake_released` pass user-supplied `raw_text`, `title`, `location_description`, `proposed_resolution_summary`, and `clarifications` through `redact_text()` prior to graph invocation or resume so JWTs, Bearer tokens, database URLs, API keys, passwords, emails, phone numbers, and ID numbers are never written into `app.checkpoint_blobs` or `app.checkpoints`.
- **Resume Re-Authorization**: Every confirmation/clarification resume re-validates `caller_id`, `is_active`, platform role, and authorized department scope against live identity context before continuing the graph, and rejects replayed confirmations once the thread has exited the interrupt gate (`snapshot.next == ()`).
- **Citizen Privacy Projection**: Citizen responses strip internal peer cluster IDs (`candidate_incident_id`), `review_recommendation`, and peer grievance references (`member_grievance_refs`, `A04` trace `evidence_refs`), and confirmation interrupts use an explicit allowlist excluding `is_sensitive`, `identity_hiding`, `policy_decision`, `policy_rules`, `evidence_refs`, and `incident_review_recommendation`.
- **Speech Intake Trust Boundary**: The two-field HTTP intake contract (`raw_text`, `locale`) intentionally excludes client-side speech metadata (`uncertainty`, `editable`, `needs_review`, `fallback`, `language_fallback_used`) and cannot prove human transcript review over the wire; the frontend MUST enforce interactive citizen review of speech transcripts prior to submission, and the backend independently enforces the `/intake/{thread_id}/confirm` gate and `GrievanceCreateRequest` confirmation rules. Note: `backend/app/intelligence/speech/phase6_mapper.py` (commit `68a863d`) is not yet present on `dev/yash`; existing PR #20 `submission_mapper.py` and `handoff_request.py` contracts remain compatible and preserved.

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
- Live `PostgresSaver` lifecycle, pool close/recreate, Unicode (Marathi/Hindi/English), concurrent threads, and 6-agent regression (`backend/tests/test_ai_checkpoints_integration.py`) under least-privileged role `nyay_ai_runtime`.
- Isolated disposable database fault injections (`backend/tests/test_ai_checkpoints_fault_injection.py`).
- Repeated `python -m scripts.verify_ai_checkpoints --docker` passes, JUnit XML zero-skip enforcement, and Baseline B canonical row/digest preservation.

### Hosted Supabase Manual Rollout (Separate Human Step)

1. Review and run `scripts/sql/migrations/009_ai_checkpoints.sql` manually in the Supabase SQL Editor (never automated from CI).
2. Run `scripts/sql/verification/phase_6_ai_checkpoints.sql` in the SQL Editor and confirm all checks pass in the read-only transaction.
