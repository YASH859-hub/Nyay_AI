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
1. Bootstraps disposable database and applies baseline Migrations `004`, `006`, `007` plus synthetic reference data (`20` departments, `30` categories, `800` history rows, `16` talukas).
2. Applies `scripts/sql/migrations/008_grievance_feedback.sql` inside a single `BEGIN ... COMMIT` transaction with `psql -v ON_ERROR_STOP=1`.
3. Executes `scripts/sql/verification/phase_5c_grievance_feedback.sql` (`READ ONLY`) and asserts `phase_5c_schema_and_security_ready = true` and `phase_5c_feedback_integrity_ready = true` (including zero counts for `missing_feedback_request_outcomes`, `missing_reopening_request_outcomes`, `cross_scope_request_outcomes`, `mismatched_request_outcomes`, `dispute_requests_missing_reopening`, and `reopen_requests_invalid_feedback`).
4. Runs live PostgreSQL 17 suites (`RUN_DB_INTEGRATION_TESTS=true`):
   - `backend/tests/test_grievance_feedback_integration.py` (multi-cycle workflow, RLS/privileges, SLA & sequence invariants)
   - `backend/tests/test_grievance_feedback_concurrency.py` (simultaneous confirm vs dispute, double reopen, idempotency replay races under real PG locks)
   - `backend/tests/test_grievance_feedback_fault_injection.py` (rollback guards, FK `0A000` vs immutability trigger `P0001` truncation probes, `result_reference` outcome integrity matrix)
   - `backend/tests/test_grievance_feedback_verifier_fault_injection.py` (schema default/FK drift, disabled behavioral trigger probe, and corrupted persisted outcome detection fail-closed)
5. Runs `uv run python -m scripts.verify_grievance_feedback --docker` twice to guarantee deterministic idempotent `25/25 PASS` (using a no-op `UPDATE` behavioral probe requiring SQLSTATE `P0001`).
6. Verifies zero cross-phase regressions across `004`/`006`/`007` shared table counts.
