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

## 3. Vector Integration, Fault-Injection & Verifiers

The verifier reads `DATABASE_URL` from the process, then `backend/.env`. It does
not use `TEST_VECTOR_DATABASE_URL` by itself. A bare verifier command can target
the database configured in `backend/.env`; set `DATABASE_URL` explicitly to the
validated Docker target for every local verification. Never use a hosted URL for
the mutation tests.

Coverage uses the most populated eligible revision of the default embedding
model and preprocessing version. Rows from different model revisions are never
combined to claim `READY`. With no compatible eligible rows, readiness is
`EMPTY`; with no eligible historical rows, the coverage percentage is `N/A`.

Save and clear inherited `PG*` variables for this process, then restore them:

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

    uv run python -m pytest backend/tests/test_embedding_integration.py -v -rs
    if ($LASTEXITCODE) { throw 'Vector integration tests failed.' }

    uv run python -m pytest backend/tests/test_embedding_fault_injection.py -v -rs
    if ($LASTEXITCODE) { throw 'Vector fault-injection tests failed.' }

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

## 4. Run Read-Only SQL Verification Script

```powershell
Get-Content -Raw scripts/sql/verification/phase_4a1_embeddings.sql |
  docker compose -f docker-compose.vector-test.yml exec -T vector-postgres `
  psql -X -v ON_ERROR_STOP=1 -U nyay_vector_test -d nyay_vector_test
```

## 5. Stop Disposable Container Safely

```powershell
docker compose -f docker-compose.vector-test.yml stop
```
