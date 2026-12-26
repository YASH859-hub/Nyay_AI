# Pydantic schemas and application services

Phase 2C adds typed Pydantic v2 contracts and synchronous application
services over the existing read-only repositories. It does not add HTTP routes,
authentication, database writes, agents, retrieval, or external actions.

## Architecture

Future HTTP, workflow, and agent callers should construct services with
repository instances. Repositories own database access; services own contract
mapping and domain exceptions. The caller owns SQLAlchemy session and
transaction lifetime.

```text
Pydantic schemas
      ^
application services
      ^
read-only repositories
      ^
SQLAlchemy / Supabase PostgreSQL
```

## Schema inventory

- Common: `PaginationParams`, `PaginationMeta`, `PaginatedResponse`.
- Category: summaries, details, filters, policy/routing contexts.
- Department: summaries, details, category-ID projections, jurisdiction result.
- Taluka: lookup, summary, validation result.
- History: restricted summaries, filters, resolution/SLA statistics,
  performance summary, evidence metadata.

Citizen discovery responses use summaries. Category policy, department
metadata, historical analytics, and evidence references are internal contracts.

## Pagination

The page is 1-based and the page size defaults to 20 with a maximum of 100.
Boolean and floating-point pagination values are rejected. Numeric strings
are accepted for future query-string callers. Repository metadata is mapped
directly; services do not execute a second database page.

Pydantic `PaginationParams` values are converted centrally by the service
`repository_pagination()` helper into `PaginationRequest`. Existing
`PaginationRequest` callers remain supported. Services do not calculate SQL
offsets or execute a second pagination query.

## Filters and validation

Category, department, taluka, and historical filters are explicit Pydantic
models. Unexpected fields are rejected. Historical date ranges are inclusive,
and start dates cannot follow end dates. `datetime` values are rejected for
date-only fields.

## Policy and privacy

The category master remains authoritative. Sensitive or identity-hidden
categories can never be reported as automatic-resolution candidates. Candidate
eligibility is metadata only and does not authorize closure or rejection.

Department contact fields and historical free text are excluded from service
responses. Evidence metadata contains references only. Full PII redaction,
role authorization, and external AI safeguards remain future tasks.

## Decimals and serialization

Repository Decimal values remain `Decimal` in Pydantic contracts. JSON
serialization uses Pydantic's configured JSON representation; callers should
not convert values to binary floats. Historical breach values are descriptive
historical statistics, not prediction probabilities.

## Exceptions

- `ServiceValidationError`: invalid or contradictory service input.
- `ResourceNotFoundError`: required master or reference record missing.
- `ServiceDataIntegrityError`: inconsistent required repository data.
- `ServiceUnavailableError`: repository/database unavailable.

Future HTTP mapping can use 422/400, 404, 500, and 503 respectively.

## Service construction

```python
CategoryService(category_repository, department_repository)
DepartmentService(department_repository, taluka_service)
TalukaService(taluka_repository)
HistoricalGrievanceService(history_repository)
```

Services do not commit, close sessions, create engines, or execute SQL.

## Verification

Offline:

```powershell
uv run python -m pytest backend/tests -q -m "not integration"
```

Opt-in integration:

```powershell
$env:RUN_DB_INTEGRATION_TESTS = "true"
uv run python -m pytest backend/tests -q -m integration
Remove-Item Env:RUN_DB_INTEGRATION_TESTS
```

Service and database verification:

```powershell
uv run python -m scripts.verify_services
uv run python -m scripts.verify_repositories
uv run python -m scripts.verify_orm
uv run python -m scripts.check_database
```

The hosted SQL verification file is
`scripts/sql/verification/phase_2c_services.sql`. It uses a read-only
transaction and must not select raw evidence text or contact fields.
