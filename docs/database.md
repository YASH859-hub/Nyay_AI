# Database connectivity foundation

## Architecture

The existing FastAPI application continues to serve its CSV-backed category,
department, policy-preview, and `/health` endpoints. PostgreSQL connectivity is
an additional, lazy SQLAlchemy 2.x layer using the synchronous Psycopg 3 driver.
It creates one pooled engine per process and request-scoped SQLAlchemy sessions.
The connectivity phase does not replace CSV-backed business behavior, create ORM
models for the application tables, create tables, or run migrations.

Configuration is centralized in `backend/app/core/config.py`. Settings read
`backend/.env`, resolved relative to that module, and then allow process
environment variables to override file values. Unrelated environment entries
are ignored. The application imports and its existing routes work without a
database URL; database-dependent requests fail explicitly and safely.

The verified package versions in the development environment are SQLAlchemy
2.1.10, Psycopg 3.3.10 (`psycopg[binary]`), Pydantic Settings 2.16.4, and
python-dotenv 1.2.4. These versions are pinned in `backend/requirements.txt`.

## Environment variables

Copy `backend/.env.example` to `backend/.env` and replace placeholders locally.
Never commit `.env` files or paste their contents into logs, tickets, or chat.
The actual `.env` is ignored by Git and excluded from Docker build contexts.

Supported settings:

| Variable | Default / purpose |
|---|---|
| `APP_NAME` | `Nyay Saathi` |
| `APP_ENV` | `development` |
| `DEBUG` | `false` |
| `DATABASE_URL` | Required only for PostgreSQL operations; stored as a secret |
| `DATABASE_POOL_SIZE` | `2` |
| `DATABASE_MAX_OVERFLOW` | `1` |
| `DATABASE_POOL_TIMEOUT` | `10` seconds |
| `DATABASE_CONNECT_TIMEOUT` | `10` seconds |
| `DATABASE_POOL_RECYCLE` | `1800` seconds |
| `SUPABASE_URL` | Optional Supabase project URL |
| `SUPABASE_PUBLISHABLE_KEY` | Optional key; treated as secret in settings |
| `SUPABASE_SECRET_KEY` | Optional secret key; treated as secret in settings |

Use the Supabase **session pooler** connection details, preserving the hostname,
port, and complete username (often `postgres.<project-reference>`). The URL
shape is:

```text
postgresql+psycopg://USERNAME:URL_ENCODED_PASSWORD@SESSION_POOLER_HOST:5432/postgres?sslmode=require
```

The application also accepts the `postgresql://` scheme and normalizes it to
Psycopg 3. Remote PostgreSQL URLs require SSL (`sslmode=require` or stronger).
If a trusted `sslrootcert` is configured and the URL has no `sslmode`, the
application uses `verify-full` for certificate and hostname verification.
Local loopback PostgreSQL can omit SSL settings. The application never disables
SSL to work around connectivity problems.

URL-encode database usernames/passwords that contain reserved URL characters.
For example, `@`, `:`, `/`, `?`, `#`, `%`, and spaces must be encoded as URL
components. Encode the password locally (for example with Python's
`urllib.parse.quote(password, safe="")`) before building the URL; do not print,
log, or share the unencoded value. Do not confuse a Supabase publishable or
secret API key with the PostgreSQL database password.

## Install and run

From the repository root, using the existing Python 3.12 environment and `uv`:

```powershell
. .\.venv\Scripts\Activate.ps1
uv pip install --python .venv\Scripts\python.exe -r backend\requirements.txt
uv pip check --python .venv\Scripts\python.exe
uv run --no-project python -m pytest backend\tests -v -m "not integration"
uv run --no-project python -m uvicorn backend.app.main:app --reload
```

Run the read-only database verification when a valid database URL is available:

```powershell
uv run --no-project python -m scripts.check_database
```

The optional live connection test is read-only and requires explicit opt-in:

```powershell
$env:RUN_DB_INTEGRATION_TESTS = "true"
uv run --no-project python -m pytest backend\tests -m integration
```

## Health endpoints

- `GET /health` reports application health and the loaded CSV catalog counts. It
  does not connect to PostgreSQL.
- `GET /api/v1/health/database` runs a bounded `SELECT 1`, returning
  `{"status":"healthy","database":"connected"}` with HTTP 200 when connected, or
  `{"status":"unhealthy","database":"unavailable"}` with HTTP 503 otherwise.

The database health response never includes hostnames, usernames, schema
contents, credentials, or raw exception messages.

## Read-only verification and current tables

`scripts/check_database.py` uses the application's settings and engine, starts a
read-only transaction, and checks server connectivity/version, the `app`
schema, expected reference tables, row counts, pgvector, RLS status on each
reference table, reference integrity, primary keys, duplicate identifiers,
policy distribution, and positive category SLAs. Dataset count mismatches are
reported as sample-data warnings rather than application invariants. The SQL
equivalent checks are in `scripts/verify_reference.sql`; all statements are
read-only.

The expected existing tables are:

- `app.department_directory`
- `app.grievance_category_master`
- `app.mock_grievance_history`
- `app.talukas`

The supplied synthetic CSV snapshot covers three of these tables; the fourth
table and the hosted database remain subject to live verification.

## Troubleshooting and security

- Missing `DATABASE_URL`: set it in `backend/.env` or the process environment.
- Authentication failure: recheck the Supabase session-pooler username and
  password locally; do not expose either in diagnostics.
- URL parse/authentication failures with reserved password characters: URL-encode
  the username/password components before placing them in the URL.
- DNS, network, timeout, or refusal: confirm the pooler host/port, network
  access, and configured connection timeout.
- SSL failure: retain `sslmode=require` or stronger and configure the trusted CA
  when certificate verification is available; never turn SSL off.
- Missing schema/tables or permission errors: inspect through an authorized
  read-only role and the Supabase dashboard. The application does not mutate
  hosted database state to repair it.

RLS being enabled is not proof that role-specific policies authorize access
correctly. This phase checks RLS flags only; role-based authorization testing is
separate. Database URLs and Supabase keys are secret/redacted settings. SQL
parameter values are hidden by SQLAlchemy, SQL echo is disabled, and API errors
are deliberately generic.

## Migration history and next phase

The initial SQL and synthetic data were manually applied through the Supabase
SQL Editor. No original schema/migration SQL or applied migration history is
available in this repository, and the hosted schema has not been compared here.
Therefore this work does not fabricate a baseline migration, mark one as
applied, run Supabase migrations, or re-seed data.

Before adding migration-managed changes, obtain and compare the authoritative
hosted schema, constraints, indexes, extensions, and RLS policies; then create
a verified baseline and an explicit migration plan. The remaining application
tables and repository-backed business endpoints are outside this connectivity
phase.
