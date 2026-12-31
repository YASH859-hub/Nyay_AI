# Local Vector Database Testing (Phase 4A.1)

## Protected Reusable Bootstrap vs Session-Owned Test Databases

- **Compose file**: `docker-compose.vector-test.yml`
- **Project**: `nyay-saathi-vector-test`
- **Image**: `pgvector/pgvector:pg17` (`vector` installed in `extensions` schema)
- **Endpoint**: `127.0.0.1:54330`
- **Protected Bootstrap / Dev Database**: `nyay_vector_test` (Role: `nyay_vector_test`, Marker: `nyay_vector_test_v1`)

The reusable `nyay_vector_test` database is a **protected local development and bootstrap target**:
- Ordinary pytest integration, fault-injection, and migration-lifecycle suites **never** delete, truncate, alter, or drop `nyay_vector_test` (or any developer embeddings stored inside it).
- Instead, `backend/tests/conftest.py` and `backend/tests/vector_db_support.py` validate `nyay_vector_test` read-only and dynamically create a **session-owned isolated child database** (`nyay_vec_session_<16_hex>` or `nyay_vec_lifecycle_<16_hex>`) via `CREATE DATABASE ... TEMPLATE template0`.
- Each child database records its `pg_database.oid` and an internal `app.test_session_ownership` marker (`nyay_vector_owned_v1:<token>`). Cleanup disposes pooled connections and drops **only** the confirmed session-owned database after verifying both OID and ownership marker.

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

## 3. Running Isolation, Integration, Fault-Injection, Lifecycle & Verifier Suites

Mutation tests require `TEST_VECTOR_DATABASE_URL` pointing to the `nyay_vector_test` bootstrap target, `TEST_VECTOR_DATABASE_MARKER=nyay_vector_test_v1`, `TEST_VECTOR_DISPOSABLE_MUTATION=true`, and `RUN_DB_INTEGRATION_TESTS=true`. Always clear inherited `PG*` variables and restore all environment variables in a `finally` block:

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

    # Bootstrap guard validation (read-only against nyay_vector_test)
    uv run python -c "from backend.tests.vector_db_support import open_validated_disposable_vector_database; target = open_validated_disposable_vector_database(); target.engine.dispose(); print('Bootstrap vector target validated')"
    if ($LASTEXITCODE) { throw 'Bootstrap target validation failed.' }

    # Data-preservation & ownership regression suite
    uv run python -m pytest backend/tests/test_embedding_test_isolation.py -v -rs
    if ($LASTEXITCODE) { throw 'Isolation regression tests failed.' }

    # Migration lifecycle, integration & fault-injection suites
    uv run python -m pytest backend/tests/test_embedding_migration_lifecycle.py -v -rs
    if ($LASTEXITCODE) { throw 'Migration lifecycle tests failed.' }

    uv run python -m pytest backend/tests/test_embedding_integration.py -v -rs
    if ($LASTEXITCODE) { throw 'Vector integration tests failed.' }

    uv run python -m pytest backend/tests/test_embedding_fault_injection.py -v -rs
    if ($LASTEXITCODE) { throw 'Vector fault-injection tests failed.' }

    # Combined & reverse-order repeatability checks
    uv run python -m pytest backend/tests/test_embedding_integration.py backend/tests/test_embedding_fault_injection.py backend/tests/test_embedding_migration_lifecycle.py -q -rs
    if ($LASTEXITCODE) { throw 'Combined vector suite failed.' }

    uv run python -m pytest backend/tests/test_embedding_fault_injection.py backend/tests/test_embedding_integration.py backend/tests/test_embedding_migration_lifecycle.py -q -rs
    if ($LASTEXITCODE) { throw 'Reverse-order vector suite failed.' }

    # Read-only infrastructure verification against bootstrap DB (if initialized)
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

## 5. Handling Interrupted Sessions & Leftover Test Databases

- If pytest is forcibly terminated (`Ctrl+C` or killed process) mid-session, an orphaned `nyay_vec_session_*`, `nyay_vec_lifecycle_*`, or `nyay_vec_parent_*` database could remain on the local PostgreSQL server.
- Because `cleanup_isolated_vector_database()` enforces strict OID and ownership-marker validation, the test framework **never** drops unknown leftover databases automatically.
- Inspect databases manually (read-only):
  ```powershell
  docker compose -f docker-compose.vector-test.yml exec -T vector-postgres `
    psql -U nyay_vector_test -d nyay_vector_test -c "SELECT datname, oid FROM pg_database WHERE datname LIKE 'nyay_vec_%' ORDER BY datname;"
  ```
- Drop a confirmed leftover test database manually only after verifying its name and ownership marker (`SELECT * FROM app.test_session_ownership;`) and confirming it does not belong to an active session.

## 6. Stop Disposable Container Safely

```powershell
docker compose -f docker-compose.vector-test.yml stop
```
