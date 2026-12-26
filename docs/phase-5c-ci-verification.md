# Phase 5C — GitHub Actions & Local Verification Guide

## Offline Verification (No Docker Required)

Run all offline checks with PostgreSQL integration opt-in disabled:

```powershell
$env:RUN_DB_INTEGRATION_TESTS = "false"
uv run python -m scripts.export_openapi
uv run python -m scripts.verify_grievance_feedback
uv run python -m scripts.verify_grievance_workflow
uv run python -m scripts.verify_grievances
uv run python -m pytest backend/tests -q -m "not integration"
```

Targeted Phase 5C offline modules:
- `backend/tests/test_grievance_feedback_schemas.py`
- `backend/tests/test_grievance_feedback_policy.py`
- `backend/tests/test_grievance_feedback_repository.py`
- `backend/tests/test_grievance_feedback_service.py`
- `backend/tests/test_grievance_feedback_api.py`
- `backend/tests/test_grievance_feedback_authorization.py`
- `backend/tests/test_grievance_feedback_privacy.py`
- `backend/tests/test_grievance_feedback_verifier.py`
- `backend/tests/test_grievance_feedback_ci.py`

## Dedicated GitHub Actions PostgreSQL 17 CI (`.github/workflows/phase-5c-postgres.yml`)

Triggers on `push` / `pull_request` to `develop`, `main`, or `dev/**` (and manual `workflow_dispatch`), spinning up an isolated `pgvector/pgvector:pg17` service container and running `scripts/ci/verify_phase_5c_postgres.py`:
1. Bootstraps disposable database and applies baseline Migrations `004`, `006`, `007` plus synthetic reference data (`20` departments, `30` categories, `800` history rows, `16` talukas, canonical `NYAY-YYYY-[A-Z0-9]{12}` tracking numbers), then captures Baseline A (`scope="shared"`).
2. Applies `scripts/sql/migrations/008_grievance_feedback.sql` twice inside a single `BEGIN ... COMMIT` transaction with `psql -v ON_ERROR_STOP=1` and confirms Baseline A shared-table preservation (tolerating newly created Phase 5C tables).
3. Executes `scripts/sql/verification/phase_5c_grievance_feedback.sql` (`READ ONLY`) via `verify_phase_5c_sql` with separated verification signals (`sql_execution_ok`, `sql_structure_ok`, `sql_schema_and_security_ready`, `sql_feedback_integrity_ready`, `python_schema_and_security_ready`, `python_feedback_integrity_ready`, combined `schema_and_security_ready`, `feedback_integrity_ready`, and `overall_ready`). A data-only fault leaves schema readiness `true` while failing `feedback_integrity_ready` and `overall_ready`; missing/malformed result sets or SQL errors fail closed (`overall_ready = false`, nonzero exit code).
4. Captures Baseline B full-row SHA-256 fingerprints across all `37` persisted columns of `app.grievance_feedback`, `app.grievance_reopenings`, and `app.grievance_feedback_requests` (canonical typed JSON cell encoding normalizing `NULL` vs `""`, booleans, UTC timestamps, and UTF-8/Marathi text) without ever logging raw row contents or PII.
5. Runs live PostgreSQL 17 suites (`RUN_DB_INTEGRATION_TESTS=true`):
   - `backend/tests/test_grievance_feedback_integration.py` (multi-cycle workflow, RLS/privileges, SLA & sequence invariants)
   - `backend/tests/test_grievance_feedback_concurrency.py` (simultaneous confirm vs dispute, double reopen, idempotency replay races under real PG locks)
   - `backend/tests/test_grievance_feedback_fault_injection.py` (rollback guards, FK `0A000` vs immutability trigger `P0001` truncation probes, dispute/reopening ordering, `result_reference` outcome integrity matrix, content-only fingerprint mutation detection)
   - `backend/tests/test_grievance_feedback_verifier_fault_injection.py` (independent SQL & Python checks for schema default/FK drift, disabled behavioral trigger probe, and corrupted persisted outcome detection with healthy schema readiness preserved)
6. Runs `uv run python -m scripts.verify_grievance_feedback --docker` twice to guarantee deterministic idempotent `25/25 PASS` (using a no-op `UPDATE` behavioral probe requiring SQLSTATE `P0001`).
7. Verifies final read-only SQL audit, JUnit XML completeness, zero residual isolated DBs/leaked connections, and full Baseline B content preservation (`scope="full"`).
