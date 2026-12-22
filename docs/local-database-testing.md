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

Run the disposable pytest fixture or execute the migration manually in SQL Editor
only in this container.

Set mutation-test variables explicitly:

```powershell
$env:TEST_DATABASE_URL = "postgresql://nyay_test:nyay_local_disposable_password@127.0.0.1:54329/nyay_identity_test"
$env:TEST_DATABASE_MARKER = "nyay_identity_test_v1"
$env:TEST_DISPOSABLE_MUTATION = "true"
$env:RUN_DB_INTEGRATION_TESTS = "true"
```

The test harness rejects non-loopback hosts, unknown database names, missing
markers, missing mutation opt-in, unsafe query settings, and ordinary application
database targets.

## Run tests

```powershell
uv run python -m pytest backend/tests -q -m "not integration"
uv run python -m pytest backend/tests/test_identity_integration.py -q -rs
$env:DATABASE_URL = $env:TEST_DATABASE_URL
uv run python -m scripts.verify_identity
```

Restore database environment variables before validation against another target.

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

```powershell
docker compose -f docker-compose.test.yml down -v --remove-orphans
Remove-Item Env:TEST_DATABASE_URL -ErrorAction SilentlyContinue
Remove-Item Env:TEST_DATABASE_MARKER -ErrorAction SilentlyContinue
Remove-Item Env:TEST_DISPOSABLE_MUTATION -ErrorAction SilentlyContinue
Remove-Item Env:DATABASE_URL -ErrorAction SilentlyContinue
Remove-Item Env:RUN_DB_INTEGRATION_TESTS -ErrorAction SilentlyContinue
```
