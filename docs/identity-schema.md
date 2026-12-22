# Identity Schema

## Tables

### app.profiles

| Column | PostgreSQL type | Constraint |
|---|---|---|
| `id` | `uuid` | Primary key; references `auth.users(id)` with `ON DELETE RESTRICT` |
| `display_name` | `varchar(120)` | Nullable; trimmed nonblank and maximum 120 characters |
| `platform_role` | `text` | Not null; default `CITIZEN`; `CITIZEN`, `STAFF`, `ADMIN` |
| `preferred_language` | `text` | Not null; default `mr`; `mr`, `hi`, `en` |
| `taluka_name` | `text` | Nullable; references `app.talukas(name)` with `ON DELETE RESTRICT` |
| `is_active` | `boolean` | Not null; default `true` |
| `created_at` | `timestamptz` | Not null; default `now()` |
| `updated_at` | `timestamptz` | Not null; default `now()` |

Each profile UUID is exactly the Supabase Auth identity UUID. No Aadhaar, password,
password hash, raw document, refresh token, email, or phone is stored.

### app.department_memberships

| Column | PostgreSQL type | Constraint |
|---|---|---|
| `id` | `uuid` | Primary key; default `gen_random_uuid()` |
| `user_id` | `uuid` | Not null; references `app.profiles(id)` with `ON DELETE RESTRICT` |
| `department_id` | `text` | Not null; references `app.department_directory(department_id)` with `ON DELETE RESTRICT` |
| `department_role` | `text` | Not null; `OFFICER` or `SUPERVISOR` |
| `is_active` | `boolean` | Not null; default `true` |
| `created_at` | `timestamptz` | Not null; default `now()` |
| `updated_at` | `timestamptz` | Not null; default `now()` |

The unique constraint `(user_id, department_id)` permits multiple departments while
preventing duplicate membership in one department.

## Relationships

```mermaid
erDiagram
    AUTH_USERS ||--|| PROFILES : "id"
    PROFILES ||--o{ DEPARTMENT_MEMBERSHIP : "user_id"
    DEPARTMENT_DIRECTORY ||--o{ DEPARTMENT_MEMBERSHIP : "department_id"
    TALUKAS o|--o{ PROFILES : "taluka_name"

    AUTH_USERS {
        uuid id PK
    }
    PROFILES {
        uuid id PK,FK
        varchar display_name
        text platform_role
        text preferred_language
        text taluka_name FK
        boolean is_active
    }
    DEPARTMENT_MEMBERSHIP {
        uuid id PK
        uuid user_id FK
        text department_id FK
        text department_role
        boolean is_active
    }
```

## Eligibility invariant

Database triggers reject `CITIZEN` and inactive profiles from holding memberships.
An active or inactive membership update may only proceed for an active
non-citizen profile. Changing a profile to `CITIZEN` or inactive is rejected if
active memberships remain. This prevents a citizen membership escalation path and
requires deactivation or membership removal first.

Concurrent profile-role and membership changes are serialized by the profile row
or profile `FOR SHARE` lock used by the membership trigger. The invariant is
database-level and should be covered by disposable PostgreSQL integration tests.

## Provisioning

An `AFTER INSERT` trigger on `auth.users` inserts only `NEW.id` into `app.profiles`.
It uses `ON CONFLICT DO NOTHING`, and database defaults set role, language,
activation, and timestamps. User metadata is ignored.

A trigger failure can block Supabase registration. Existing triggers must be reviewed
before migration. The migration does not replace unrelated auth triggers.

## Indexes

- `profiles_platform_role_active_idx`: active users by platform role.
- `profiles_taluka_name_idx`: optional location filtering for profiles.
- `department_memberships_active_department_role_idx`: active officer/supervisor lookup
  by department and role.
- `department_memberships_active_user_idx`: active membership lookup for a user.

## RLS and privileges

RLS is enabled on both identity tables with no broad policies. Public, `anon`, and
`authenticated` receive no table privileges. Backend-managed access is required.
The migration does not expose `app` through Supabase Data API.

## Lifecycle and retention

Profiles are not independently UUID-generated. Account deactivation is represented
by `is_active=false`; this flag must be enforced by future application authorization.
Restrictive foreign keys protect existing identity and membership records until a
reviewed retention process resolves dependencies. Raw identity fields must not be
added without a concrete requirement and privacy review.
