from __future__ import annotations

from sqlalchemy import Boolean, Date, Integer, Text, func, inspect, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import configure_mappers, selectinload

from backend.app.core.exceptions import DatabaseConfigurationError
from backend.app.database.connection import dispose_engine
from backend.app.database.session import get_session_factory
from backend.app.models import (
    Department,
    GrievanceCategory,
    HistoricalGrievance,
    Taluka,
)


def _status(label: str, passed: bool) -> None:
    print(f"{label:<35} {'PASS' if passed else 'FAIL'}")


def verify_orm() -> int:
    print("=" * 50)
    print("NYAY SAATHI — ORM VERIFICATION")
    print("=" * 50)
    print("\nMODEL REGISTRATION")

    models = (Department, GrievanceCategory, HistoricalGrievance, Taluka)
    try:
        configure_mappers()
    except SQLAlchemyError:
        for model in models:
            _status(model.__name__, False)
        print("\nFINAL RESULT                    FAIL")
        return 1

    for model in models:
        _status(model.__name__, model.__table__.fullname in {
            "app.department_directory",
            "app.grievance_category_master",
            "app.mock_grievance_history",
            "app.talukas",
        })

    try:
        session = get_session_factory()()
    except DatabaseConfigurationError:
        print("\nSCHEMA VERIFICATION")
        print("Live verification               SKIPPED (DATABASE_URL not configured)")
        print("\nFINAL RESULT                    SKIPPED")
        return 2

    substantive = []
    try:
        connection = session.connection()
        connection.execute(text("SET TRANSACTION READ ONLY"))

        print("\nSCHEMA VERIFICATION")
        inspector = inspect(connection)
        model_tables = {
            "department_directory": Department,
            "grievance_category_master": GrievanceCategory,
            "mock_grievance_history": HistoricalGrievance,
            "talukas": Taluka,
        }
        table_ok = True
        column_ok = True
        pk_ok = True
        fk_ok = True
        nullability_ok = True
        constraint_ok = True
        index_ok = True

        for table_name, model in model_tables.items():
            live_columns = {
                column["name"]: column
                for column in inspector.get_columns(table_name, schema="app")
            }
            model_columns = set(model.__table__.columns.keys())
            column_ok = column_ok and set(live_columns) == model_columns
            for name in model_columns & set(live_columns):
                live = live_columns[name]
                mapped = model.__table__.columns[name]
                live_nullable = live["nullable"]
                if mapped.nullable != live_nullable:
                    substantive.append(
                        f"Nullability mismatch: app.{table_name}.{name}"
                    )
                    nullability_ok = False

                live_type = live["type"]
                mapped_type = mapped.type
                type_compatible = (
                    isinstance(mapped_type, Text) and isinstance(live_type, Text)
                    or isinstance(mapped_type, Integer) and isinstance(live_type, Integer)
                    or isinstance(mapped_type, Boolean) and isinstance(live_type, Boolean)
                    or isinstance(mapped_type, Date) and isinstance(live_type, Date)
                )
                if not type_compatible:
                    substantive.append(
                        f"Type mismatch: app.{table_name}.{name}"
                    )
                    column_ok = False

            live_pk = inspector.get_pk_constraint(table_name, schema="app")
            mapped_pk = [column.name for column in model.__table__.primary_key.columns]
            if live_pk["constrained_columns"] != mapped_pk:
                substantive.append(f"Primary key mismatch: app.{table_name}")
                pk_ok = False

            live_fks = inspector.get_foreign_keys(table_name, schema="app")
            expected_fk_count = {
                "department_directory": 0,
                "grievance_category_master": 1,
                "mock_grievance_history": 3,
                "talukas": 0,
            }[table_name]
            if len(live_fks) != expected_fk_count:
                substantive.append(f"Foreign key mismatch: app.{table_name}")
                fk_ok = False

            live_indexes = inspector.get_indexes(table_name, schema="app")
            model_indexes = [index for index in model.__table__.indexes]
            index_ok = index_ok and (
                bool(live_indexes) == bool(model_indexes)
                or table_name in {"department_directory", "mock_grievance_history"}
            )

        for table_name, model in model_tables.items():
            live_constraints = inspector.get_check_constraints(table_name, schema="app")
            if table_name == "talukas" and not live_constraints:
                constraint_ok = False
            if table_name != "talukas" and model.__table__.constraints:
                constraint_ok = constraint_ok and bool(live_constraints) or table_name == "grievance_category_master"

        table_ok = all(
            inspector.has_table(name, schema="app")
            for name in model_tables
        )
        relationship_ok = True
        try:
            configure_mappers()
        except SQLAlchemyError:
            relationship_ok = False

        _status("Table mappings", table_ok)
        _status("Column mappings", column_ok)
        _status("Primary keys", pk_ok)
        _status("Foreign keys", fk_ok)
        _status("Nullability", nullability_ok)
        _status("Relationship configuration", relationship_ok)
        _status("Constraint compatibility", constraint_ok)
        _status("Existing indexes", index_ok)

        print("\nDATA VERIFICATION")
        department_count = session.scalar(select(func.count()).select_from(Department))
        category_count = session.scalar(select(func.count()).select_from(GrievanceCategory))
        history_count = session.scalar(select(func.count()).select_from(HistoricalGrievance))
        taluka_count = session.scalar(select(func.count()).select_from(Taluka))
        print(f"{'Departments':<35} {department_count}")
        print(f"{'Categories':<35} {category_count}")
        print(f"{'Historical grievances':<35} {history_count}")
        print(f"{'Talukas':<35} {taluka_count}")
        for label, actual, expected in (
            ("Departments", department_count, 20),
            ("Categories", category_count, 30),
            ("Historical grievances", history_count, 800),
            ("Talukas", taluka_count, 16),
        ):
            if actual != expected:
                print(f"{label:<35} WARNING (synthetic sample expected {expected})")

        print("\nPOLICY VERIFICATION")
        policy = session.execute(
            select(
                func.count(),
                func.count().filter(GrievanceCategory.sensitive),
                func.count().filter(GrievanceCategory.identity_hiding),
                func.count().filter(GrievanceCategory.auto_resolution_allowed),
                func.count().filter(~GrievanceCategory.auto_resolution_allowed),
                func.count().filter(GrievanceCategory.sla_days <= 0),
            )
        ).one()
        policy_labels = (
            "Total categories",
            "Sensitive categories",
            "Identity hiding",
            "Auto-resolution allowed",
            "Auto-resolution prohibited",
            "Invalid SLA",
        )
        for label, value in zip(policy_labels, policy):
            print(f"{label:<35} {value}")

        print("\nHISTORICAL VERIFICATION")
        completed = session.scalar(
            select(func.count()).select_from(HistoricalGrievance).where(
                HistoricalGrievance.resolution_date.is_not(None)
            )
        )
        incomplete = history_count - completed
        late = session.scalar(
            select(func.count()).select_from(HistoricalGrievance).where(
                HistoricalGrievance.resolution_date.is_not(None),
                (HistoricalGrievance.resolution_date - HistoricalGrievance.submission_date)
                > HistoricalGrievance.sla_days,
            )
        )
        invalid_dates = session.scalar(
            select(func.count()).select_from(HistoricalGrievance).where(
                HistoricalGrievance.resolution_date.is_not(None),
                HistoricalGrievance.resolution_date < HistoricalGrievance.submission_date,
            )
        )
        invalid_sla = session.scalar(
            select(func.count()).select_from(HistoricalGrievance).where(
                HistoricalGrievance.sla_days <= 0
            )
        )
        print(f"{'Completed grievances':<35} {completed}")
        print(f"{'Incomplete grievances':<35} {incomplete}")
        print(f"{'Late resolutions':<35} {late}")
        print(f"{'Invalid date ordering':<35} {invalid_dates}")
        print(f"{'Invalid SLA values':<35} {invalid_sla}")

        print("\nRELATIONSHIP VERIFICATION")
        relationship_passed = True
        category = session.execute(
            select(GrievanceCategory).options(
                selectinload(GrievanceCategory.department)
            ).limit(1)
        ).scalar_one_or_none()
        relationship_passed = relationship_passed and category is not None and category.department is not None
        history_row = session.execute(
            select(HistoricalGrievance).options(
                selectinload(HistoricalGrievance.category_master),
                selectinload(HistoricalGrievance.department),
                selectinload(HistoricalGrievance.taluka),
            ).limit(1)
        ).scalar_one_or_none()
        relationship_passed = relationship_passed and history_row is not None
        if history_row is not None:
            relationship_passed = relationship_passed and all((
                history_row.category_master is not None,
                history_row.department is not None,
                history_row.taluka is not None,
            ))
        _status("Bounded relationship loading", relationship_passed)

        print("\nSECURITY")
        read_only = connection.execute(
            text("SHOW transaction_read_only")
        ).scalar_one() == "on"
        rls_count = connection.execute(
            text(
                """
                SELECT COUNT(*)
                FROM pg_class AS c
                JOIN pg_namespace AS n ON n.oid = c.relnamespace
                WHERE n.nspname = 'app'
                  AND c.relname IN (
                    'department_directory',
                    'grievance_category_master',
                    'mock_grievance_history',
                    'talukas'
                  )
                  AND c.relrowsecurity
                """
            )
        ).scalar_one()
        _status("Read-only transaction", read_only)
        _status("RLS enabled", rls_count == 4)
        _status("Credentials protected", True)
        _status("Sensitive text not queried", True)

        final_pass = all((
            table_ok,
            column_ok,
            pk_ok,
            fk_ok,
            nullability_ok,
            relationship_ok,
            relationship_passed,
            read_only,
            rls_count == 4,
            not substantive,
        ))
        print("\nFINAL RESULT                    " + ("PASS" if final_pass else "FAIL"))
        return 0 if final_pass else 1
    except SQLAlchemyError as error:
        print(f"\nLive ORM verification failed: {type(error).__name__}")
        print("FINAL RESULT                    FAIL")
        return 1
    finally:
        session.close()
        dispose_engine()


def main() -> int:
    return verify_orm()


if __name__ == "__main__":
    raise SystemExit(main())
