# Local Vector Database Testing (Phase 4A.1)

## Disposable Vector Stack

- **Compose file**: `docker-compose.vector-test.yml`
- **Project**: `nyay-saathi-vector-test`
- **Image**: `pgvector/pgvector:pg17` (`vector` installed in `extensions` schema)
- **Endpoint**: `127.0.0.1:54330`
- **Database / User**: `nyay_vector_test` / `nyay_vector_test`
- **Server-side marker**: `nyay_vector_test_v1` (`app.test_environment_marker`)

## 1. Start & Check Health

```powershell
docker compose -f docker-compose.vector-test.yml config --quiet
docker compose -f docker-compose.vector-test.yml up -d --wait
docker compose -f docker-compose.vector-test.yml ps
```

Verify the server-side marker:

```powershell
docker compose -f docker-compose.vector-test.yml exec -T vector-postgres `
  psql -U nyay_vector_test -d nyay_vector_test -c "SELECT marker FROM app.test_environment_marker;"
```

## 2. Offline Tests (No Docker Required)

```powershell
uv run python -m pytest backend/tests -q -m "not integration"
uv run python -m pytest backend/tests -q
```

## 3. Shared Session-Scoped Migration Lifecycle

- Migration `005_history_embeddings.sql` is intentionally a **fresh-installation-only** script and refuses to execute over an existing `app.grievance_history_embeddings` table, timestamp function, or lookup index.
- The shared pytest fixtures in `backend/tests/conftest.py` and `backend/tests/vector_db_support.py` run a **session-scoped** check (`vector_session_database`):
  - **Fresh database**: applies Migration `005_history_embeddings.sql` once under `AUTOCOMMIT` and runs full verification.
  - **Compatible initialized database**: skips Migration `005_history_embeddings.sql` and verifies full schema, constraints, indexes, RLS, and privileges before continuing.
  - **Partial or incompatible database**: fails closed without overwriting objects.
- Dedicated migration lifecycle tests (`backend/tests/test_embedding_migration_lifecycle.py`) provision an ephemeral isolated database (`nyay_vector_lifecycle_test`) on the same validated Docker server to verify fresh install, reuse, controlled reapplication refusal, data preservation, partial schema rejection, and incompatible schema rejection without removing `nyay_vector_test_data`.

## 4. Running Integration, Fault-Injection, Lifecycle & Verifier Suites

The verifier reads `DATABASE_URL` from the process, then `backend/.env`. Mutation tests require `TEST_VECTOR_DATABASE_URL`, `TEST_VECTOR_DATABASE_MARKER=nyay_vector_test_v1`, `TEST_VECTOR_DISPOSABLE_MUTATION=true`, and `RUN_DB_INTEGRATION_TESTS=true`. Always clear inherited `PG*` variables and restore all environment variables in a `finally` block:

```powershell
$vecConfig = docker compose -f docker-compose.vector-test.yml config --format json | ConvertFrom-Json
$vecPassword = $vecConfig.services.'vector-postgres'.environment.POSTGRES_PASSWORD
$names = 'TEST_VECTOR_DATABASE_URL','TEST_VECTOR_DATABASE_MARKER','TEST_VECTOR_DISPOSABLE_MUTATION','RUN_DB_INTEGRATION_TESTS','DATABASE_URL'
$saved = @{}
foreach ($name in $names) {
    $saved[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}
$savedPg = @(Get-ChildItem Env:PG* | ForEach-Object { @{ Name=$_.Name; Value=$_.Value } })
try {
    foreach ($item in $savedPg) {
        [Environment]::SetEnvironmentVariable($item.Name, $null, 'Process')
    }
    $env:TEST_VECTOR_DATABASE_URL = "postgresql+psycopg://nyay_vector_test:${vecPassword}@127.0.0.1:54330/nyay_vector_test"
    $env:TEST_VECTOR_DATABASE_MARKER = 'nyay_vector_test_v1'
    $env:TEST_VECTOR_DISPOSABLE_MUTATION = 'true'
    $env:RUN_DB_INTEGRATION_TESTS = 'true'
    $env:DATABASE_URL = $env:TEST_VECTOR_DATABASE_URL

    uv run python -c "from backend.tests.vector_db_support import open_validated_disposable_vector_database; target = open_validated_disposable_vector_database(); target.engine.dispose(); print('Disposable vector target validated')"
    if ($LASTEXITCODE) { throw 'Disposable vector target validation failed.' }

    # Individual suites
    uv run python -m pytest backend/tests/test_embedding_integration.py -v -rs
    if ($LASTEXITCODE) { throw 'Vector integration tests failed.' }

    uv run python -m pytest backend/tests/test_embedding_fault_injection.py -v -rs
    if ($LASTEXITCODE) { throw 'Vector fault-injection tests failed.' }

    uv run python -m pytest backend/tests/test_embedding_migration_lifecycle.py -v -rs
    if ($LASTEXITCODE) { throw 'Migration lifecycle tests failed.' }

    # Combined & reverse-order repeatability checks
    uv run python -m pytest backend/tests/test_embedding_integration.py backend/tests/test_embedding_fault_injection.py -q -rs
    if ($LASTEXITCODE) { throw 'Combined vector suite failed.' }

    uv run python -m pytest backend/tests/test_embedding_fault_injection.py backend/tests/test_embedding_integration.py -q -rs
    if ($LASTEXITCODE) { throw 'Reverse-order vector suite failed.' }

    # Verifier (default empty/unselected check and explicit contract check)
    uv run python -m scripts.verify_embeddings
    if ($LASTEXITCODE) { throw 'Vector verifier failed.' }
} finally {
    foreach ($name in $names) {
        [Environment]::SetEnvironmentVariable($name, $saved[$name], 'Process')
    }
    foreach ($item in $savedPg) {
        [Environment]::SetEnvironmentVariable($item.Name, $item.Value, 'Process')
    }
}
```

## 5. Run Read-Only SQL Verification Script

```powershell
Get-Content -Raw scripts/sql/verification/phase_4a1_embeddings.sql |
  docker compose -f docker-compose.vector-test.yml exec -T vector-postgres `
  psql -X -v ON_ERROR_STOP=1 -U nyay_vector_test -d nyay_vector_test
```

## 6. Troubleshooting Existing Embedding Table Errors

- **`Embedding table already exists. Verify existing schema before proceeding.`**: Expected when running Migration `005_history_embeddings.sql` manually against an already-initialized database. Do not force-reapply or drop the volume; run `python -m scripts.verify_embeddings` and `phase_4a1_embeddings.sql` to verify existing objects instead.
- **`Partially initialized vector schema detected`**: Inspect which of `app.grievance_history_embeddings`, `app.set_history_embeddings_updated_at()`, or `app.grievance_history_embeddings_contract_lookup_idx` exists and resolve manually inside the disposable database before re-running tests.

## 7. Stop Disposable Container Safely

```powershell
docker compose -f docker-compose.vector-test.yml stop
```
