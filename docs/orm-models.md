# SQLAlchemy ORM models

## Purpose

Phase 2A adds read-only SQLAlchemy 2.x mappings for the four existing
`app`-schema Supabase reference tables. These models support future repository
and service layers. They do not replace the CSV-backed API or authorize writes.

## Runtime

- Python 3.12
- SQLAlchemy 2.1
- Psycopg 3 synchronous engine
- Pydantic remains separate from the ORM layer

## Structure

- `backend/app/database/base.py`: shared `DeclarativeBase`
- `backend/app/models/department.py`: department reference mapping
- `backend/app/models/category.py`: grievance category policy mapping
- `backend/app/models/history.py`: synthetic historical grievance mapping
- `backend/app/models/taluka.py`: taluka reference mapping
- `backend/app/models/__init__.py`: package exports

## Shared declarative base

All models inherit `backend.app.database.base.Base`. Importing the models
registers them with shared metadata but does not create tables or open a database
connection.

## Model mappings

| SQLAlchemy model | PostgreSQL table | Primary key |
|---|---|---|
| `Department` | `app.department_directory` | `department_id` |
| `GrievanceCategory` | `app.grievance_category_master` | `category_id` |
| `HistoricalGrievance` | `app.mock_grievance_history` | `grievance_id` |
| `Taluka` | `app.talukas` | `name` |

### Department

The department table contains `TEXT`, `BOOLEAN`, and nullable placeholder contact
fields. `department_name` is unique. `is_real_contact` is constrained to false.
Contact fields must not be used to send email or trigger webhooks.

### Grievance category

The category table includes the routing department foreign key, text priority,
policy text, and independent `sensitive`, `identity_hiding`, and
`auto_resolution_allowed` flags. `sla_days` is a positive integer.

### Historical grievance

The historical table contains DATE submission and resolution fields and
nullable resolution, feedback, locality, and actor fields. It includes positive
SLA and valid date ordering constraints plus the synthetic data-origin
constraint. Complaint, resolution, and feedback fields are intentionally not
serialized by an API response model or included in `__repr__`.

### Taluka

`Taluka.name` is the text primary key and has a nonblank-name constraint.

## Relationships

```mermaid
erDiagram
    DEPARTMENT ||--o{ GRIEVANCE_CATEGORY : owns
    DEPARTMENT ||--o{ HISTORICAL_GRIEVANCE : handled
    GRIEVANCE_CATEGORY ||--o{ HISTORICAL_GRIEVANCE : classifies
    TALUKA ||--o{ HISTORICAL_GRIEVANCE : contains
```

- `Department.categories` ↔ `GrievanceCategory.department`
- `Department.historical_grievances` ↔ `HistoricalGrievance.department`
- `GrievanceCategory.historical_grievances` ↔ `HistoricalGrievance.category_master`
- `Taluka.historical_grievances` ↔ `HistoricalGrievance.taluka`

Relationships use `back_populates`, no delete-orphan behavior, and `lazy="raise"`
to prevent accidental bulk collection loading.

Verification relationship reads use `load_only()` projections for identifiers
and foreign keys. The taluka-to-history collection is checked with a count query
instead of materializing a full collection. SQL instrumentation records statement
text only (never parameters) and verifies sensitive complaint, feedback, and
placeholder contact columns are absent from those relationship reads.

## Safe read-only queries

Use the existing synchronous session factory and explicit read-only
transactions:

```python
from sqlalchemy import text
from sqlalchemy import func, select
from backend.app.database.session import get_session_factory
from backend.app.models import GrievanceCategory

session = get_session_factory()()
try:
    connection = session.connection()
    connection.execute(text("SET TRANSACTION READ ONLY"))
    count = session.scalar(
        select(func.count()).select_from(GrievanceCategory)
    )
finally:
    session.close()
```

For a relationship, request bounded data and an explicit loading strategy:

```python
from sqlalchemy import select
from sqlalchemy.orm import load_only, selectinload
from backend.app.models import Department, GrievanceCategory

category = session.execute(
    select(GrievanceCategory)
    .options(
        load_only(
            GrievanceCategory.category_id,
            GrievanceCategory.responsible_department_id,
        ),
        selectinload(GrievanceCategory.department).load_only(
            Department.department_id
        ),
    )
    .limit(1)
).scalar_one()
```

## Verification

Dependency check:

```powershell
uv pip check
```

Read-only database verification:

```powershell
uv run --no-project python -m scripts.check_database
uv run --no-project python -m scripts.verify_orm
```

Offline tests:

```powershell
uv run --no-project python -m pytest backend/tests -v -m "not integration"
```

Opt-in live tests:

```powershell
$env:RUN_DB_INTEGRATION_TESTS="true"
uv run --no-project python -m pytest backend/tests -v -m "integration"
Remove-Item Env:RUN_DB_INTEGRATION_TESTS
```

The ORM verifier compares required index columns and ordering, uniqueness,
PostgreSQL access method, expressions, and predicates. It compares unique and
check constraints semantically and treats additional valid database indexes as
warnings. PostgreSQL-managed primary-key backing indexes are checked through the
primary-key constraint; unique-constraint backing indexes are matched to the
mapped unique constraint.

## Limitations and security

- The historical dataset is synthetic.
- Contact fields must never be used to contact placeholders.
- RLS is enabled on the existing tables, but ORM mappings do not grant or verify
  role-specific access.
- ORM mappings are database entities, not public API response schemas.
- Policy decisions belong to the policy and service layers, not ORM models.
- Supabase SQL migrations remain authoritative; this phase performs no schema
  mutations.
- Additional application tables are outside this phase.
