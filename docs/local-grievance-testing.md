# Local Disposable Docker Grievance Testing & Manual Supabase Deployment (Phase 5A)

All database mutation, migration reapplication, rollback, concurrency, and fault-injection tests execute exclusively against isolated child databases inside `nyay-saathi-grievance-test` (`127.0.0.1:54331`), leaving hosted Supabase, `nyay_identity_test` (`127.0.0.1:54329`), and `nyay_vector_test` (`127.0.0.1:54330`) untouched.

## Disposable Environment Contract

- **Compose file**: `docker-compose.grievance-test.yml`
- **Project**: `nyay-saathi-grievance-test`
- **Service**: `grievance-postgres` (`pgvector/pgvector:pg17`)
- **Host / Port**: `127.0.0.1:54331`
- **Database / Role**: `nyay_grievance_test` / `nyay_grievance_test`
- **Bootstrap Marker**: `nyay_grievance_test_v1` (created by `scripts/sql/test/init_grievance_test.sql`)

## Windows PowerShell 5.1 Commands

```powershell
# Offline regression & verifier (safe without Docker)
uv pip check
uv run python -m compileall -q backend/app backend/tests scripts
uv run python -m pytest backend/tests -q -m "not integration"
uv run python -m scripts.verify_grievances

# Start disposable grievance Postgres (never use docker compose down -v on identity/vector)
docker compose -f docker-compose.grievance-test.yml up -d --wait

# Scoped Docker verification (restore/clear env vars in finally block)
$prevRun = $env:RUN_DB_INTEGRATION_TESTS
$prevMut = $env:TEST_DISPOSABLE_MUTATION
$prevMrk = $env:TEST_DATABASE_MARKER
$prevUrl = $env:TEST_DATABASE_URL
try {
    $env:RUN_DB_INTEGRATION_TESTS = "true"
    $env:TEST_DISPOSABLE_MUTATION = "true"
    $env:TEST_DATABASE_MARKER = "nyay_grievance_test_v1"
    $env:TEST_DATABASE_URL = "postgresql+psycopg://nyay_grievance_test:nyay_local_grievance_password@127.0.0.1:54331/nyay_grievance_test"

    uv run python -m scripts.verify_grievances --docker
    uv run python -m pytest backend/tests/test_grievance_integration.py backend/tests/test_grievance_fault_injection.py backend/tests/test_grievance_verifier_fault_injection.py -vv -rs
}
finally {
    $env:RUN_DB_INTEGRATION_TESTS = $prevRun
    $env:TEST_DISPOSABLE_MUTATION = $prevMut
    $env:TEST_DATABASE_MARKER = $prevMrk
    $env:TEST_DATABASE_URL = $prevUrl
}
```

## Manual Supabase Deployment & Read-Only Verification

1. **Copy Migration 006** in PowerShell 5.1:
   ```powershell
   Get-Content scripts\sql\migrations\006_grievance_foundation.sql -Raw | Set-Clipboard
   ```
2. **Pre-check & Apply** in Supabase SQL Editor (`app.profiles`, `app.department_directory`, `app.grievance_category_master`, `app.talukas`, roles `anon` & `authenticated` must already exist), then paste and run `006_grievance_foundation.sql`.
3. **Post-migration Read-Only Verification**:
   ```powershell
   Get-Content scripts\sql\verification\phase_5a_grievances.sql -Raw | Set-Clipboard
   ```
   Paste and run in Supabase SQL Editor (`BEGIN TRANSACTION READ ONLY; ... ROLLBACK;`) and confirm `phase_5a_schema_and_security_ready = true` and `data_integrity_ready = true`.

## Automated GitHub Actions PostgreSQL 17 Verification

When local Docker Desktop is unavailable on Windows, use `.github/workflows/phase-5a-postgres.yml` (`Phase 5A PostgreSQL Integration`) on GitHub-hosted Ubuntu runners to run the full PostgreSQL 17 + pgvector live suite (`init_grievance_test.sql`, `004_identity_schema.sql`, `006_grievance_foundation.sql` apply/reapply, `phase_5a_grievances.sql`, all three live pytest grievance suites, `verify_grievances --docker` x2, and preservation verification). See `docs/phase-5a-ci-verification.md` for full workflow details and pre-deployment requirements.
