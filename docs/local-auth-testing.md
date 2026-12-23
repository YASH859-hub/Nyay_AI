# Local Authentication Testing Guide (Phase 4B)

## 1. Offline Verification (No Docker Required)

Run all offline unit and auth tests plus the offline verifier:

```powershell
uv run python -m pytest backend/tests -q -m "not integration"
uv run python -m scripts.verify_auth --offline
```

### Configuration Isolation During Verification

`scripts/verify_auth.py` isolates `unconfigured_auth_503` using an internal `Settings` subclass that ignores both `backend/.env` and process environment variables (`SUPABASE_URL`, `SUPABASE_JWT_ISSUER`, `SUPABASE_JWKS_URL`, `SUPABASE_PUBLISHABLE_KEY`, `SUPABASE_AUTH_VERIFICATION_MODE`, `SUPABASE_JWT_ALLOWED_ALGORITHMS`), blocks outbound HTTP and database calls during that check, sends a structurally valid synthetic ES256 token, and restores cached settings, verifier state, and FastAPI dependency overrides in a `finally` block. Developers do **not** need to clear or edit `backend/.env` before running offline or Docker verification.

## 2. Isolated Disposable Docker Verification

Start the disposable Phase 4A identity PostgreSQL container (`127.0.0.1:54329`, database `nyay_identity_test`):

```powershell
docker compose -f docker-compose.test.yml up -d --wait
```

Configure explicit local test environment variables for your PowerShell session:

```powershell
$env:RUN_DB_INTEGRATION_TESTS = "true"
$env:TEST_DATABASE_URL = "postgresql+psycopg://nyay_test:<disposable-password>@127.0.0.1:54329/nyay_identity_test"
$env:TEST_DATABASE_MARKER = "nyay_identity_test_v1"
$env:TEST_DISPOSABLE_MUTATION = "true"
```

Run integration tests and the Docker verifier (`14/14` mandatory checks):

```powershell
uv run python -m pytest -q backend/tests/test_auth_integration.py backend/tests/test_identity_integration.py
uv run python -m scripts.verify_auth --docker
```

When finished, restore/clear the temporary PowerShell environment variables:

```powershell
Remove-Item Env:RUN_DB_INTEGRATION_TESTS, Env:TEST_DATABASE_URL, Env:TEST_DATABASE_MARKER, Env:TEST_DISPOSABLE_MUTATION -ErrorAction SilentlyContinue
```

Each Docker verification run provisions an isolated `nyay_auth_session_<uuid>` child database from `template0`, applies `004_identity_schema.sql`, verifies OID/ownership before `DROP DATABASE`, and leaves the parent `nyay_identity_test` database intact.

## 3. Read-Only Hosted Verification (Explicit Opt-In Only)

Never mutate hosted Supabase during local verification. Read-only hosted checks run **only** when explicitly opted in:

```powershell
$env:RUN_HOSTED_AUTH_VERIFICATION = "true"
uv run python -m scripts.verify_auth --hosted
Remove-Item Env:RUN_HOSTED_AUTH_VERIFICATION -ErrorAction SilentlyContinue
```

You can also run `scripts/sql/verification/phase_4b_auth.sql` manually inside the Supabase SQL Editor for read-only structural and aggregated role counts.
