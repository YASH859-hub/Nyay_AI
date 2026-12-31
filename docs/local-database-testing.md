# Local Identity Database Testing

## Primitives

Docker Desktop and Docker Compose are required for disposable PostgreSQL mutation
tests. Ordinary offline tests do not start Docker or load database credentials.

The test stack uses:

- PostgreSQL 17 with pgvector: `pgvector/pgvector:pg17`
- Dedicated project: `nyay-saathi-identity-test`
- Loopback-only port: `127.0.0.1:54329`
- Disposable volume: `nyay_identity_test_data`
- Test database: `nyay_identity_test`

The trusted Docker bootstrap creates `app.test_environment_marker`.
The mutation harness requires `TEST_DATABASE_MARKER=nyay_identity_test_v1`
and verifies `current_database()`, `current_user`, and the server-side marker
before any mutation operation.

## Start

```powershell
docker compose -f docker-compose.test.yml up -d --wait
docker compose -f docker-compose.test.yml ps
```

## Initialize and migrate

The initialization script creates an emulated `auth.users` fixture, `anon` and
`authenticated` roles, the existing reference tables, and synthetic reference
counts. It is not a complete Supabase Auth emulator.

The identity integration fixture applies migration 004 after validating the target.
Use a checkout without a hosted `backend/.env` for test runs. Start from a shell
without PostgreSQL connection overrides or hosted credentials.

## Run tests

Run the offline suite with integration and mutation opt-ins unset.

```powershell
uv run python -m pytest backend/tests -q -m "not integration"
```

For Docker tests, use the Psycopg 3 URL and the password from the disposable
Compose configuration. The fault suite runs serially. It covers exact role and
language literals, including case, whitespace, empty strings, and reordered
members. Its replacement-role case requires fixtures without an `ADMIN` row.

```powershell
$testConfig = docker compose -f docker-compose.test.yml config --format json | ConvertFrom-Json
$localPassword = $testConfig.services.'identity-postgres'.environment.POSTGRES_PASSWORD
$names = 'TEST_DATABASE_URL','TEST_DATABASE_MARKER','TEST_DISPOSABLE_MUTATION','RUN_DB_INTEGRATION_TESTS','DATABASE_URL'
$saved = @{}
foreach ($name in $names) {
    $saved[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}
try {
    if (Get-ChildItem Env:PG*) { throw 'Use a shell without libpq overrides.' }
    $env:TEST_DATABASE_URL = "postgresql+psycopg://nyay_test:${localPassword}@127.0.0.1:54329/nyay_identity_test"
    $env:TEST_DATABASE_MARKER = 'nyay_identity_test_v1'
    $env:TEST_DISPOSABLE_MUTATION = 'true'
    $env:RUN_DB_INTEGRATION_TESTS = 'true'
    $env:DATABASE_URL = $env:TEST_DATABASE_URL

    uv run python -m pytest backend/tests/test_identity_integration.py -v -rs
    if ($LASTEXITCODE) { throw 'Identity integration failed.' }
    uv run python -m pytest backend/tests/test_identity_fault_injection.py -v -rs
    if ($LASTEXITCODE) { throw 'Fault injection failed.' }
    uv run python -m scripts.verify_identity
    if ($LASTEXITCODE) { throw 'Identity verification failed.' }
} finally {
    foreach ($name in $names) {
        [Environment]::SetEnvironmentVariable($name, $saved[$name], 'Process')
    }
}
```

Each schema mutation test passes its validated disposable engine URL to the verifier
subprocess. To check isolation, set only `DATABASE_URL` to an unreachable
loopback target during the fault suite and restore it to `TEST_DATABASE_URL`
before running the standalone verifier.

## Verification SQL

Pipe the read-only SQL script into the disposable container:

```powershell
Get-Content -Raw scripts/sql/verification/phase_4a_identity.sql |
  docker compose -f docker-compose.test.yml exec -T identity-postgres `
  psql -v ON_ERROR_STOP=1 -U nyay_test -d nyay_identity_test
```

## Rollback

Rollback is destructive and manual. It refuses missing, false, empty, or invalid
authorization. Explicit authorization is session-only:

```sql
SET app.allow_identity_rollback = 'true';
```

Do not run the rollback on hosted Supabase.

## Cleanup

Stop the service with `docker compose -f docker-compose.test.yml stop` when manual
verification is complete. This preserves the disposable volume.
