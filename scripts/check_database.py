from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError

from backend.app.core.config import Settings, get_settings
from backend.app.core.exceptions import DatabaseConfigurationError
from backend.app.database.connection import dispose_engine, get_engine

TABLES = {
    "app.department_directory": ("department_id", 20),
    "app.grievance_category_master": ("category_id", 30),
    "app.mock_grievance_history": ("grievance_id", 800),
    "app.talukas": ("name", 16),
}


def _status(label: str, passed: bool) -> None:
    print(f"{label:<35} {'PASS' if passed else 'FAIL'}")


def _scalar(connection: Connection, statement: str, **params):
    return connection.execute(text(statement), params).scalar_one()


def _table_exists(connection: Connection, name: str) -> bool:
    return bool(
        _scalar(
            connection,
            "SELECT to_regclass(:table_name) IS NOT NULL",
            table_name=name,
        )
    )


def _read_only_checks(connection: Connection) -> bool:
    results: list[bool] = []
    connection.execute(text("SET TRANSACTION READ ONLY"))

    server_version = _scalar(connection, "SELECT current_setting('server_version')")
    print(f"{'PostgreSQL version':<35} {server_version}")
    _status("Read-only query", True)

    schema_exists = bool(
        _scalar(
            connection,
            "SELECT EXISTS (SELECT 1 FROM information_schema.schemata WHERE schema_name = :schema)",
            schema="app",
        )
    )
    _status("Application schema (app)", schema_exists)
    results.append(schema_exists)
    if not schema_exists:
        return False

    present = {name: _table_exists(connection, name) for name in TABLES}
    tables_exist = all(present.values())
    _status("Four reference tables", tables_exist)
    results.append(tables_exist)
    if not tables_exist:
        for name, exists in present.items():
            if not exists:
                print(f"  Missing {name}")
        return False

    for table, (key, expected_count) in TABLES.items():
        count = int(_scalar(connection, f"SELECT COUNT(*) FROM {table}"))
        print(f"{table:<35} {count}")
        if count != expected_count:
            print(f"  WARNING: expected sample count {expected_count}; dataset-specific only")

    vector_version = connection.execute(
        text("SELECT extversion FROM pg_extension WHERE extname = :extension"),
        {"extension": "vector"},
    ).scalar_one_or_none()
    vector_installed = vector_version is not None
    _status(
        "pgvector extension",
        vector_installed,
    )
    print(f"{'pgvector version':<35} {vector_version or 'not installed'}")
    results.append(vector_installed)

    rls_results: dict[str, bool] = {}
    for table in TABLES:
        rls_enabled = bool(
            _scalar(
                connection,
                """
                SELECT COALESCE(c.relrowsecurity, false)
                FROM pg_class AS c
                JOIN pg_namespace AS n ON n.oid = c.relnamespace
                WHERE n.nspname = :schema AND c.relname = :table
                """,
                schema="app",
                table=table.split(".", 1)[1],
            )
        )
        rls_results[table] = rls_enabled
        _status(f"RLS {table}", rls_enabled)
    rls_ok = all(rls_results.values())
    _status("Row Level Security", rls_ok)
    results.append(rls_ok)

    integrity_queries = {
        "category -> department": """
            SELECT COUNT(*) FROM app.grievance_category_master AS c
            LEFT JOIN app.department_directory AS d
              ON d.department_id = c.responsible_department_id
            WHERE d.department_id IS NULL
        """,
        "history -> category": """
            SELECT COUNT(*) FROM app.mock_grievance_history AS h
            LEFT JOIN app.grievance_category_master AS c ON c.category_id = h.category_id
            WHERE c.category_id IS NULL
        """,
        "history -> department": """
            SELECT COUNT(*) FROM app.mock_grievance_history AS h
            LEFT JOIN app.department_directory AS d ON d.department_id = h.department_id
            WHERE d.department_id IS NULL
        """,
    }
    integrity_ok = True
    for label, query in integrity_queries.items():
        broken = int(_scalar(connection, query))
        passed = broken == 0
        integrity_ok = integrity_ok and passed
        print(f"{label:<35} {'PASS' if passed else f'FAIL ({broken})'}")

    taluka_columns = connection.execute(
        text(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = :schema AND table_name = :table
              AND column_name IN ('taluka_name', 'name', 'taluka', 'taluka_id')
            """
        ),
        {"schema": "app", "table": "talukas"},
    ).scalars().all()
    taluka_column = next(
        (column for column in ("taluka_name", "name", "taluka", "taluka_id")
         if column in taluka_columns),
        None,
    )
    if taluka_column is None:
        broken_talukas = -1
    else:
        broken_talukas = int(
            _scalar(
                connection,
                f"""
                SELECT COUNT(*)
                FROM app.mock_grievance_history AS h
                WHERE h.broad_location_taluka IS NOT NULL
                  AND NOT EXISTS (
                    SELECT 1 FROM app.talukas AS t
                    WHERE lower(btrim(CAST(t.{taluka_column} AS text))) =
                          lower(btrim(h.broad_location_taluka))
                  )
                """,
            )
        )
    talukas_ok = broken_talukas == 0
    integrity_ok = integrity_ok and talukas_ok
    print(
        f"{'history -> talukas':<35} "
        f"{'PASS' if talukas_ok else ('FAIL (no matching taluka column)' if broken_talukas < 0 else f'FAIL ({broken_talukas})')}"
    )
    _status("Referential integrity", integrity_ok)
    results.append(integrity_ok)

    primary_keys_ok = True
    duplicates_ok = True
    for table, (expected_key, _) in TABLES.items():
        schema, table_name = table.split(".", 1)
        primary_key = connection.execute(
            text(
                """
                SELECT kcu.column_name
                FROM information_schema.table_constraints AS tc
                JOIN information_schema.key_column_usage AS kcu
                  ON tc.constraint_catalog = kcu.constraint_catalog
                 AND tc.constraint_schema = kcu.constraint_schema
                 AND tc.constraint_name = kcu.constraint_name
                 AND tc.table_schema = kcu.table_schema
                 AND tc.table_name = kcu.table_name
                WHERE tc.constraint_type = 'PRIMARY KEY'
                  AND tc.table_schema = :schema AND tc.table_name = :table
                ORDER BY kcu.ordinal_position
                """
            ),
            {"schema": schema, "table": table_name},
        ).scalars().all()
        key_ok = list(primary_key) == [expected_key]
        primary_keys_ok = primary_keys_ok and key_ok
        print(f"PK {table:<32} {'PASS' if key_ok else f'FAIL ({list(primary_key)})'}")

        duplicates = int(
            _scalar(
                connection,
                f"SELECT COUNT(*) - COUNT(DISTINCT {expected_key}) FROM {table}",
            )
        )
        duplicate_ok = duplicates == 0
        duplicates_ok = duplicates_ok and duplicate_ok
        print(f"Duplicate IDs {table:<24} {'PASS' if duplicate_ok else f'FAIL ({duplicates})'}")

    _status("Primary key validation", primary_keys_ok)
    _status("Duplicate identifier check", duplicates_ok)
    results.extend((primary_keys_ok, duplicates_ok))

    policy_distribution = connection.execute(
        text(
            """
            SELECT COUNT(*) AS total,
                   COUNT(*) FILTER (WHERE sensitive) AS sensitive,
                   COUNT(*) FILTER (WHERE identity_hiding) AS identity_hiding,
                   COUNT(*) FILTER (WHERE auto_resolution_allowed) AS auto_allowed,
                   COUNT(*) FILTER (WHERE NOT auto_resolution_allowed) AS auto_prohibited
            FROM app.grievance_category_master
            """
        )
    ).mappings().one()
    for label, key in (
        ("Categories", "total"),
        ("Sensitive categories", "sensitive"),
        ("Identity hiding", "identity_hiding"),
        ("Auto-resolution allowed", "auto_allowed"),
        ("Auto-resolution prohibited", "auto_prohibited"),
    ):
        print(f"{label:<35} {policy_distribution[key]}")

    invalid_sla = int(
        _scalar(
            connection,
            """
            SELECT COUNT(*) FROM app.grievance_category_master
            WHERE sla_days IS NULL OR sla_days <= 0
            """,
        )
    )
    sla_ok = invalid_sla == 0
    _status("SLA validation", sla_ok)
    if not sla_ok:
        print(f"Invalid SLA values: {invalid_sla}")
    results.append(sla_ok)
    return all(results)


def verify_database(settings: Settings | None = None) -> int:
    print("=" * 50)
    print("NYAY SAATHI DATABASE VERIFICATION")
    print("=" * 50)
    config = settings or get_settings()
    if config.database_url is None or not config.database_url.get_secret_value().strip():
        _status("Environment configuration", False)
        print("PostgreSQL connection                  SKIP (DATABASE_URL is not configured)")
        print("FINAL RESULT                           FAIL")
        return 2
    _status("Environment configuration", True)

    connected = False
    passed = False
    try:
        engine = get_engine(config)
        with engine.connect() as connection:
            connected = True
            _status("PostgreSQL connection", True)
            with connection.begin():
                passed = _read_only_checks(connection)
    except DatabaseConfigurationError:
        _status("PostgreSQL connection", False)
        print("Verification stopped: review DATABASE_URL format and SSL settings.")
    except SQLAlchemyError:
        _status("PostgreSQL connection / verification", False)
        print("Verification stopped: check network access, database permissions, and schema.")
    finally:
        dispose_engine()
        if connected:
            _status("Connection released", True)

    print("=" * 50)
    print(f"FINAL RESULT                           {'PASS' if passed else 'FAIL'}")
    print("=" * 50)
    return 0 if passed else 1


def main() -> int:
    return verify_database()


if __name__ == "__main__":
    raise SystemExit(main())
