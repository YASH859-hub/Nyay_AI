# Read-only repository layer

The synchronous SQLAlchemy repositories under `backend/app/repositories/` provide
bounded reads over the existing department, category, taluka, and synthetic
historical-grievance tables. They reuse the application session factory and do
not own, commit, roll back, or close an injected `Session`. Request handlers or
their caller retain transaction and session lifecycle ownership.

The repositories are data-access helpers, not policy or action services.
Category eligibility is only a preliminary policy signal: it never authorizes
an action, submission, rejection, liability finding, or automatic case closure.
Callers must use the current category master for deterministic policy, preserve
individual references and dispute rights, and require explicit confirmation
before any future submission or external action. These repositories perform no
such action.

## Pagination and filters

Use `PaginationRequest(page=1, page_size=20)` and the returned
`PaginatedResult` to inspect items, total count, offset, and page navigation.
Page sizes are bounded to 100 and invalid values are rejected. Repository list
methods order their results deterministically with a unique tie-breaker.
`CategoryFilters` and `HistoricalGrievanceFilters` accept validated optional
criteria; combined criteria are joined with AND. Explicit `False` values are
preserved. History filters that specify a taluka are checked against the
canonical `app.talukas` master rather than trusted as caller-supplied policy
data.

Example:

```python
filters = HistoricalGrievanceFilters(
    category_id=category_id,
    department_id=department_id,
    resolved=False,
)
page = HistoricalGrievanceRepository(session).list_paginated(
    filters,
    PaginationRequest(page=1, page_size=20),
)
```

The count and data page share the same validated predicates. Repository reads
use `session.no_autoflush`; they do not flush pending changes or issue writes.

## Data exposure boundaries

- Department lookup/list methods defer contact placeholders and notes. The
  department repository's taluka resolver reads only the taluka master and
  department jurisdiction identifiers/type/mapping, then returns safe
  directory columns. It accepts known district-wide and taluka-specific
  mapping formats, checks the district mapping against the entire current
  taluka master, and fails closed on malformed or unrecognized mappings.
- Category queries return policy/routing master data. Only the relationship
  methods explicitly eager-load the relevant department data.
- Historical list methods load summary columns only; complaint text,
  resolution text, and citizen feedback are not part of those projections.
  These methods return immutable `HistoricalGrievanceSummary` dataclasses
  built from explicit column selections, not partially loaded ORM entities.
  SQLAlchemy's identity map is therefore unable to reattach excluded free
  text to a summary instance after a full record was loaded in the same
  session. `get_by_id()` remains the explicitly trusted internal full-record
  lookup and must not be serialized publicly.
  - Department lookup, pagination, taluka routing, and category join methods
  use immutable contact-free projections. Department contact placeholders
  are never loaded into those objects. The category join projection exposes
  only the approved department directory fields alongside category policy
  metadata.
  `get_by_id()` intentionally returns a complete ORM record and is restricted
  to trusted internal consumers that have a concrete need for full synthetic
  history. Do not serialize that ORM object or send free text to a model.
- `list_evidence_candidates()` is bounded and filters both historical and
  current category sensitivity/identity-hiding flags. It includes complaint
  and resolution text for trusted internal evidence workflows; callers must
  redact/minimize that text before any model use and must preserve provenance.
  Meaningful resolution text requires PostgreSQL
  `resolution_text ~ '[^[:space:]]'`, so NULL, empty strings, spaces, tabs,
  newlines, and mixed whitespace are excluded rather than accepted by
  `btrim()` alone.
  The result object's representation omits those text fields.
- Directory contact columns are placeholders only. The repository has no
  messaging, webhook, or contact operation.

Never expose identities, credentials, connection URLs, complaint/resolution
text, feedback, or contact details in logs or verification output. Do not trust
client-supplied flags for real actions. Recheck the master and identity before
any future write path, and log any future `AI_SYSTEM` action with a redacted
evidence summary.

## Statistics and verification

Historical resolution/SLA methods return aggregate values only. They are
descriptive sample statistics, not legal determinations, liability findings,
or an automated decision to reject or close a case. Incomplete cases are
excluded from completed-case SLA denominators.

Run the opt-in PostgreSQL integration checks with:

```powershell
$env:RUN_DB_INTEGRATION_TESTS = "true"
uv run --no-project python -m pytest backend/tests -v -m integration
Remove-Item Env:RUN_DB_INTEGRATION_TESTS
```

The tests begin an explicit read-only transaction and assert that observed SQL
contains no write/DDL statements. They use dynamic master values and compare
repository aggregates to independent SQL aggregates; they do not modify the
hosted database. The ordinary offline tests do not require a database.

Run the live repository verifier with:

```powershell
uv run --no-project python -m scripts.verify_repositories
```

It uses the configured application database connection, sets the transaction
read-only, exercises bounded repository operations, and compares counts and
statistics with independent database queries. It prints only labels, aggregate
counts, percentages, and pass/fail states. A missing database configuration is
reported as skipped and returns a nonzero exit status. The complementary
read-only SQL checks are in
[`scripts/sql/verification/phase_2b_repositories.sql`](../scripts/sql/verification/phase_2b_repositories.sql).

## Known limitations

The department schema stores jurisdiction mappings as text rather than a
normalized relation. The repository recognizes the observed district-wide
count-prefixed list and a delimited taluka-specific list; unknown encodings
fail closed rather than using substring matching. Listing all department
mapping strings is appropriate only for the current small reference table; a
larger directory should normalize jurisdiction coverage before introducing
more mapping formats.

The historical data is synthetic demo data. SLA statistics summarize that
sample and must not be used to calculate liability or determine an individual's
rights. This layer has no identity authentication or write authorization; it
must remain behind the application's appropriate trusted boundary.
