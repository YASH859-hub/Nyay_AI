from __future__ import annotations

import io
import re
import sys
from collections.abc import Callable, Iterable, Mapping
from typing import TextIO

from sqlalchemy import Boolean, Date, Integer, SmallInteger, Text, event, func, inspect, select, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, configure_mappers, load_only, selectinload
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql.elements import ColumnClause

from backend.app.core.exceptions import (
    DatabaseConfigurationError,
    DatabaseNotConfiguredError,
)
from backend.app.database.connection import dispose_engine
from backend.app.database.session import get_session_factory
from backend.app.models import (
    Department,
    GrievanceCategory,
    HistoricalGrievance,
    Taluka,
)

MODELS = {
    "department_directory": Department,
    "grievance_category_master": GrievanceCategory,
    "mock_grievance_history": HistoricalGrievance,
    "talukas": Taluka,
}

MANDATORY_CHECKS = frozenset({
    "table_mappings",
    "column_mappings",
    "type_compatibility",
    "primary_keys",
    "foreign_keys",
    "nullability",
    "server_defaults",
    "unique_constraints",
    "check_constraints",
    "required_indexes",
    "relationship_configuration",
    "relationship_loading",
    "read_only_transaction",
    "rls_enabled",
    "category_invalid_sla",
    "history_invalid_sla",
    "invalid_date_ordering",
    "foreign_key_integrity",
    "credential_redaction",
    "sensitive_projection",
})

SENSITIVE_COLUMNS = frozenset({
    "complaint_text",
    "resolution_text",
    "citizen_feedback",
    "contact_email_demo",
    "contact_channel",
    "mock_webhook_id",
    "notes",
})


def _status(label: str, passed: bool | None, output: TextIO) -> None:
    state = "SKIPPED" if passed is None else "PASS" if passed else "FAIL"
    print(f"{label:<35} {state}", file=output)


def _normalize_expression(expression: str | None) -> str:
    if not expression:
        return ""
    value = expression.lower().replace('"', "")
    value = re.sub(
        r"::\s*(text|boolean|integer|character varying|varchar)\b",
        "",
        value,
    )
    value = value.replace("trim(both from ", "trim(")
    value = re.sub(r"\s+", " ", value).strip()
    while value.startswith("(") and value.endswith(")"):
        depth = 0
        wraps_all = True
        for index, character in enumerate(value):
            if character == "(":
                depth += 1
            elif character == ")":
                depth -= 1
                if depth == 0 and index != len(value) - 1:
                    wraps_all = False
                    break
        if not wraps_all:
            break
        value = value[1:-1].strip()
    return value


def _types_compatible(mapped: object, live: object) -> bool:
    if isinstance(mapped, Text):
        return isinstance(live, Text) and str(mapped).upper() == str(live).upper()
    if isinstance(mapped, Integer):
        return (
            isinstance(live, Integer)
            and not isinstance(live, SmallInteger)
            and str(mapped).upper() == str(live).upper()
        )
    if isinstance(mapped, Boolean):
        return isinstance(live, Boolean) and str(mapped).upper() == str(live).upper()
    if isinstance(mapped, Date):
        return isinstance(live, Date) and str(mapped).upper() == str(live).upper()
    return type(mapped) is type(live)


def _foreign_key_signature(
    source_columns: Iterable[str],
    target_schema: str | None,
    target_table: str,
    target_columns: Iterable[str],
    ondelete: str | None = None,
    onupdate: str | None = None,
) -> tuple[tuple[str, ...], str, str, tuple[str, ...], str, str]:
    return (
        tuple(source_columns),
        target_schema or "app",
        target_table,
        tuple(target_columns),
        (ondelete or "NO ACTION").upper(),
        (onupdate or "NO ACTION").upper(),
    )


def _compare_foreign_keys(model: type, live_keys: list[dict]) -> bool:
    expected = set()
    for constraint in model.__table__.foreign_key_constraints:
        elements = list(constraint.elements)
        if not elements:
            continue
        expected.add(_foreign_key_signature(
            (element.parent.name for element in elements),
            elements[0].column.table.schema,
            elements[0].column.table.name,
            (element.column.name for element in elements),
            elements[0].ondelete,
            elements[0].onupdate,
        ))

    actual = {
        _foreign_key_signature(
            key["constrained_columns"],
            key.get("referred_schema"),
            key["referred_table"],
            key["referred_columns"],
            key.get("options", {}).get("ondelete"),
            key.get("options", {}).get("onupdate"),
        )
        for key in live_keys
    }
    return expected == actual


def _compare_unique_constraints(model: type, live_constraints: list[dict]) -> bool:
    expected = {
        tuple(sorted(column.name for column in constraint.columns))
        for constraint in model.__table__.constraints
        if constraint.__class__.__name__ == "UniqueConstraint"
    }
    expected.update(
        (column.name,)
        for column in model.__table__.columns
        if column.unique
    )
    actual = {
        tuple(sorted(constraint["column_names"]))
        for constraint in live_constraints
    }
    return expected == actual


def _compare_check_constraints(model: type, live_constraints: list[dict]) -> bool:
    expected = {
        _normalize_expression(str(constraint.sqltext))
        for constraint in model.__table__.constraints
        if hasattr(constraint, "sqltext")
    }
    actual = {
        _normalize_expression(constraint.get("sqltext"))
        for constraint in live_constraints
    }
    return expected == actual


def _index_signature(
    elements: Iterable[str],
    *,
    unique: bool,
    method: str | None,
    predicate: str | None = None,
) -> tuple[tuple[str, ...], bool, str, str]:
    return (
        tuple(elements),
        unique,
        (method or "btree").lower(),
        _normalize_expression(predicate),
    )


def _expected_index_signatures(model: type) -> dict[str, tuple]:
    signatures = {}
    for index in model.__table__.indexes:
        elements = []
        for expression in index.expressions:
            if isinstance(expression, ColumnClause):
                elements.append(f"column:{expression.name}")
            else:
                compiled = expression.compile(
                    dialect=postgresql.dialect(),
                    compile_kwargs={"literal_binds": True},
                )
                elements.append(
                    f"expression:{_normalize_expression(str(compiled))}"
                )
        predicate = index.dialect_options["postgresql"].get("where")
        compiled_predicate = (
            predicate.compile(
                dialect=postgresql.dialect(),
                compile_kwargs={"literal_binds": True},
            )
            if predicate is not None
            else None
        )
        signatures[index.name or ""] = _index_signature(
            elements,
            unique=index.unique,
            method=index.dialect_options["postgresql"].get("using") or "btree",
            predicate=str(compiled_predicate) if compiled_predicate is not None else None,
        )
    for constraint in model.__table__.constraints:
        if constraint.__class__.__name__ == "UniqueConstraint":
            signatures[constraint.name or ""] = _index_signature(
                (f"column:{column.name}" for column in constraint.columns),
                unique=True,
                method="btree",
            )
    return signatures


def _actual_index_signature(index: Mapping) -> tuple:
    options = index.get("dialect_options") or {}
    expressions = index.get("expressions") or ()
    expression_iterator = iter(expressions)
    elements = []
    for column in index.get("column_names") or ():
        if column is None:
            expression = next(expression_iterator, "")
            elements.append(f"expression:{_normalize_expression(expression)}")
        else:
            elements.append(f"column:{column}")
    elements.extend(
        f"expression:{_normalize_expression(expression)}"
        for expression in expression_iterator
    )
    return _index_signature(
        elements,
        unique=bool(index.get("unique")),
        method=options.get("postgresql_using") or options.get("using") or "btree",
        predicate=options.get("postgresql_where") or options.get("where"),
    )


def _compare_indexes(model: type, live_indexes: list[dict]) -> tuple[bool, tuple[str, ...]]:
    expected = _expected_index_signatures(model)
    actual_by_name = {
        index["name"]: _actual_index_signature(index)
        for index in live_indexes
    }
    actual_signatures = set(actual_by_name.values())
    required = set(expected.values())
    missing = required - actual_signatures
    wrong_named = {
        name
        for name, signature in expected.items()
        if name in actual_by_name and actual_by_name[name] != signature
    }
    missing_names = tuple(sorted(
        [name for name, signature in expected.items() if signature in missing]
        + list(wrong_named)
    ))
    return not missing and not wrong_named, missing_names


def _all_mandatory_passed(results: Mapping[str, bool | None]) -> bool:
    return all(results.get(name) is True for name in MANDATORY_CHECKS)


def _zero_count_check(value: int | None) -> bool:
    return value == 0


def _rls_check(table_flags: Mapping[str, bool]) -> bool:
    expected_tables = set(MODELS)
    return set(table_flags) == expected_tables and all(table_flags.values())


def _report_is_redacted(report: str, forbidden_values: Iterable[str | None]) -> bool:
    return all(not value or value not in report for value in forbidden_values)


def _redact_report(report: str, forbidden_values: Iterable[str | None]) -> str:
    for value in sorted(
        (value for value in forbidden_values if value),
        key=len,
        reverse=True,
    ):
        report = report.replace(value, "[REDACTED]")
    return report


def _relationship_sql_is_minimized(statements: Iterable[str]) -> bool:
    return all(
        not any(column in statement.lower() for column in SENSITIVE_COLUMNS)
        for statement in statements
    )


def _verify_relationship_loading(
    session: Session,
    engine: Engine,
    statements: list[str],
) -> bool:
    def capture_sql(
        connection: Connection,
        cursor: object,
        statement: str,
        parameters: object,
        context: object,
        executemany: bool,
    ) -> None:
        del connection, cursor, parameters, context, executemany
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", capture_sql)
    try:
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
        ).scalar_one_or_none()

        department = session.execute(
            select(Department)
            .options(
                load_only(Department.department_id),
                selectinload(Department.categories).load_only(
                    GrievanceCategory.category_id
                ),
            )
            .limit(1)
        ).scalar_one_or_none()

        historical = session.execute(
            select(HistoricalGrievance)
            .options(
                load_only(
                    HistoricalGrievance.grievance_id,
                    HistoricalGrievance.category_id,
                    HistoricalGrievance.department_id,
                    HistoricalGrievance.broad_location_taluka,
                ),
                selectinload(HistoricalGrievance.category_master).load_only(
                    GrievanceCategory.category_id
                ),
                selectinload(HistoricalGrievance.department).load_only(
                    Department.department_id
                ),
                selectinload(HistoricalGrievance.taluka).load_only(Taluka.name),
            )
            .limit(1)
        ).scalar_one_or_none()

        taluka_name = session.scalar(select(Taluka.name).limit(1))
        taluka_history_count = 0
        if taluka_name is not None:
            taluka_history_count = session.scalar(
                select(func.count())
                .select_from(HistoricalGrievance)
                .join(HistoricalGrievance.taluka)
                .where(Taluka.name == taluka_name)
            )

        return (
            category is not None
            and category.department is not None
            and department is not None
            and historical is not None
            and historical.category_master is not None
            and historical.department is not None
            and historical.taluka is not None
            and taluka_name is not None
            and taluka_history_count is not None
            and _relationship_sql_is_minimized(statements)
        )
    finally:
        event.remove(engine, "before_cursor_execute", capture_sql)


def _foreign_key_integrity(session: Session) -> bool:
    missing_category_department = session.scalar(
        select(func.count())
        .select_from(GrievanceCategory)
        .outerjoin(Department, GrievanceCategory.responsible_department_id == Department.department_id)
        .where(Department.department_id.is_(None))
    )
    missing_history_category = session.scalar(
        select(func.count())
        .select_from(HistoricalGrievance)
        .outerjoin(GrievanceCategory, HistoricalGrievance.category_id == GrievanceCategory.category_id)
        .where(GrievanceCategory.category_id.is_(None))
    )
    missing_history_department = session.scalar(
        select(func.count())
        .select_from(HistoricalGrievance)
        .outerjoin(Department, HistoricalGrievance.department_id == Department.department_id)
        .where(Department.department_id.is_(None))
    )
    missing_history_taluka = session.scalar(
        select(func.count())
        .select_from(HistoricalGrievance)
        .outerjoin(Taluka, HistoricalGrievance.broad_location_taluka == Taluka.name)
        .where(Taluka.name.is_(None))
    )
    return all(_zero_count_check(value) for value in (
        missing_category_department,
        missing_history_category,
        missing_history_department,
        missing_history_taluka,
    ))


def _record(results: dict[str, bool | None], name: str, result: bool | None) -> None:
    results[name] = result


def _verify_live_database(
    session_factory: Callable[[], Session],
    output: TextIO,
) -> tuple[int, str]:
    results: dict[str, bool | None] = {}
    session = session_factory()
    forbidden_values: list[str | None] = []
    try:
        engine = session.get_bind()
        url = engine.url
        forbidden_values.extend((
            url.render_as_string(hide_password=False),
            url.username,
            url.password,
        ))

        connection = session.connection()
        connection.execute(text("SET TRANSACTION READ ONLY"))
        read_only = connection.execute(
            text("SHOW transaction_read_only")
        ).scalar_one() == "on"

        print("\nSCHEMA VERIFICATION", file=output)
        inspector = inspect(connection)
        table_ok = all(inspector.has_table(name, schema="app") for name in MODELS)
        _record(results, "table_mappings", table_ok)
        _status("Table mappings", table_ok, output)

        columns_ok = True
        types_ok = True
        nullability_ok = True
        defaults_ok = True
        primary_keys_ok = True
        foreign_keys_ok = True
        unique_ok = True
        checks_ok = True
        indexes_ok = True
        for table_name, model in MODELS.items():
            live_columns = inspector.get_columns(table_name, schema="app")
            model_columns = list(model.__table__.columns)
            live_by_name = {column["name"]: column for column in live_columns}
            mapped_names = [column.name for column in model_columns]
            live_names = [column["name"] for column in live_columns]
            columns_ok = columns_ok and live_names == mapped_names
            for mapped in model_columns:
                live = live_by_name.get(mapped.name)
                if live is None:
                    columns_ok = False
                    types_ok = False
                    nullability_ok = False
                    defaults_ok = False
                    continue
                types_ok = types_ok and _types_compatible(mapped.type, live["type"])
                nullability_ok = nullability_ok and mapped.nullable == live["nullable"]
                mapped_default = (
                    _normalize_expression(str(mapped.server_default.arg))
                    if mapped.server_default is not None
                    else ""
                )
                live_default = _normalize_expression(live.get("default"))
                defaults_ok = defaults_ok and mapped_default == live_default

            live_pk = inspector.get_pk_constraint(table_name, schema="app")
            mapped_pk = [column.name for column in model.__table__.primary_key.columns]
            primary_keys_ok = primary_keys_ok and live_pk.get("constrained_columns") == mapped_pk

            live_fks = inspector.get_foreign_keys(table_name, schema="app")
            foreign_keys_ok = foreign_keys_ok and _compare_foreign_keys(model, live_fks)

            unique_constraints = inspector.get_unique_constraints(table_name, schema="app")
            unique_ok = unique_ok and _compare_unique_constraints(model, unique_constraints)

            live_checks = inspector.get_check_constraints(table_name, schema="app")
            checks_ok = checks_ok and _compare_check_constraints(model, live_checks)

            live_indexes = inspector.get_indexes(table_name, schema="app")
            table_indexes_ok, missing_indexes = _compare_indexes(model, live_indexes)
            indexes_ok = indexes_ok and table_indexes_ok
            if missing_indexes:
                print(f"  Missing/incorrect required indexes app.{table_name}: {', '.join(missing_indexes)}", file=output)
            required_signatures = set(_expected_index_signatures(model).values())
            extras = sum(
                _actual_index_signature(index) not in required_signatures
                for index in live_indexes
            )
            if extras > 0:
                print(f"  WARNING: {extras} additional database-managed/valid index(es) on app.{table_name}", file=output)

        for key, label, passed in (
            ("column_mappings", "Column mappings", columns_ok),
            ("type_compatibility", "Type compatibility", types_ok),
            ("primary_keys", "Primary keys", primary_keys_ok),
            ("foreign_keys", "Foreign keys", foreign_keys_ok),
            ("nullability", "Nullability", nullability_ok),
            ("server_defaults", "Server defaults", defaults_ok),
            ("unique_constraints", "Unique constraints", unique_ok),
            ("check_constraints", "Check constraints", checks_ok),
            ("required_indexes", "Required indexes", indexes_ok),
        ):
            _record(results, key, passed)
            _status(label, passed, output)

        configure_mappers()
        relationship_config_ok = all(
            relationship.mapper is not None
            for model in MODELS.values()
            for relationship in model.__mapper__.relationships
        )
        _record(results, "relationship_configuration", relationship_config_ok)
        _status("Relationship configuration", relationship_config_ok, output)

        print("\nDATA VERIFICATION", file=output)
        counts = {
            "Departments": session.scalar(select(func.count()).select_from(Department)),
            "Categories": session.scalar(select(func.count()).select_from(GrievanceCategory)),
            "Historical grievances": session.scalar(select(func.count()).select_from(HistoricalGrievance)),
            "Talukas": session.scalar(select(func.count()).select_from(Taluka)),
        }
        expected_counts = {
            "Departments": 20,
            "Categories": 30,
            "Historical grievances": 800,
            "Talukas": 16,
        }
        for label, count in counts.items():
            print(f"{label:<35} {count}", file=output)
            if count != expected_counts[label]:
                print(
                    f"{label:<35} WARNING (synthetic sample expected {expected_counts[label]})",
                    file=output,
                )

        print("\nPOLICY VERIFICATION", file=output)
        policy = session.execute(
            select(
                func.count(GrievanceCategory.category_id),
                func.count(GrievanceCategory.category_id).filter(GrievanceCategory.sensitive),
                func.count(GrievanceCategory.category_id).filter(GrievanceCategory.identity_hiding),
                func.count(GrievanceCategory.category_id).filter(GrievanceCategory.auto_resolution_allowed),
                func.count(GrievanceCategory.category_id).filter(~GrievanceCategory.auto_resolution_allowed),
                func.count(GrievanceCategory.category_id).filter(GrievanceCategory.sla_days <= 0),
            )
        ).one()
        for label, value in zip(
            (
                "Total categories",
                "Sensitive categories",
                "Identity hiding",
                "Auto-resolution allowed",
                "Auto-resolution prohibited",
                "Invalid category SLA",
            ),
            policy,
        ):
            print(f"{label:<35} {value}", file=output)
        category_sla_ok = _zero_count_check(policy[5])
        _record(results, "category_invalid_sla", category_sla_ok)
        _status("Category SLA integrity", category_sla_ok, output)

        print("\nHISTORICAL VERIFICATION", file=output)
        completed = session.scalar(
            select(func.count(HistoricalGrievance.grievance_id)).where(
                HistoricalGrievance.resolution_date.is_not(None)
            )
        )
        total_history = counts["Historical grievances"] or 0
        incomplete = total_history - (completed or 0)
        late = session.scalar(
            select(func.count(HistoricalGrievance.grievance_id)).where(
                HistoricalGrievance.resolution_date.is_not(None),
                (HistoricalGrievance.resolution_date - HistoricalGrievance.submission_date)
                > HistoricalGrievance.sla_days,
            )
        )
        invalid_dates = session.scalar(
            select(func.count(HistoricalGrievance.grievance_id)).where(
                HistoricalGrievance.resolution_date.is_not(None),
                HistoricalGrievance.resolution_date < HistoricalGrievance.submission_date,
            )
        )
        invalid_history_sla = session.scalar(
            select(func.count(HistoricalGrievance.grievance_id)).where(
                HistoricalGrievance.sla_days <= 0
            )
        )
        for label, value in (
            ("Completed grievances", completed),
            ("Incomplete grievances", incomplete),
            ("Late resolutions", late),
            ("Invalid date ordering", invalid_dates),
            ("Invalid SLA values", invalid_history_sla),
        ):
            print(f"{label:<35} {value}", file=output)
        invalid_dates_ok = _zero_count_check(invalid_dates)
        invalid_history_sla_ok = _zero_count_check(invalid_history_sla)
        _record(results, "invalid_date_ordering", invalid_dates_ok)
        _record(results, "history_invalid_sla", invalid_history_sla_ok)
        _status("Date ordering integrity", invalid_dates_ok, output)
        _status("Historical SLA integrity", invalid_history_sla_ok, output)

        print("\nRELATIONSHIP VERIFICATION", file=output)
        relationship_statements: list[str] = []
        relationship_loading_ok = _verify_relationship_loading(
            session,
            engine,
            relationship_statements,
        )
        _record(results, "relationship_loading", relationship_loading_ok)
        _status("Bounded relationship loading", relationship_loading_ok, output)

        integrity_ok = _foreign_key_integrity(session)
        _record(results, "foreign_key_integrity", integrity_ok)
        _status("Foreign-key integrity", integrity_ok, output)

        print("\nSECURITY", file=output)
        rls_rows = connection.execute(
            text(
                """
                SELECT c.relname, c.relrowsecurity
                FROM pg_class AS c
                JOIN pg_namespace AS n ON n.oid = c.relnamespace
                WHERE n.nspname = :schema
                  AND c.relname = ANY(:table_names)
                """
            ),
            {
                "schema": "app",
                "table_names": list(MODELS),
            },
        ).all()
        rls_flags = {name: enabled for name, enabled in rls_rows}
        rls_enabled = _rls_check(rls_flags)
        _record(results, "rls_enabled", rls_enabled)
        _record(results, "read_only_transaction", read_only)
        _status("Read-only transaction", read_only, output)
        _status("RLS enabled on all reference tables", rls_enabled, output)

        sensitive_projection_ok = _relationship_sql_is_minimized(relationship_statements)
        _record(results, "sensitive_projection", sensitive_projection_ok)
        _status("Sensitive fields excluded from relationship queries", sensitive_projection_ok, output)

        report_before_redaction = output.getvalue()
        safe_report = _redact_report(report_before_redaction, forbidden_values)
        output.seek(0)
        output.truncate(0)
        output.write(safe_report)
        credentials_redacted = _report_is_redacted(output.getvalue(), forbidden_values)
        _record(results, "credential_redaction", credentials_redacted)
        _status("Credentials and URL redacted", credentials_redacted, output)

        passed = _all_mandatory_passed(results)
        print("\nFINAL RESULT                    " + ("PASS" if passed else "FAIL"), file=output)
        return (0 if passed else 1), output.getvalue()
    finally:
        session.close()


def verify_orm() -> int:
    output = io.StringIO()
    print("=" * 50, file=output)
    print("NYAY SAATHI - ORM VERIFICATION", file=output)
    print("=" * 50, file=output)
    print("\nMODEL REGISTRATION", file=output)
    model_registration_ok = True
    try:
        configure_mappers()
    except SQLAlchemyError as error:
        model_registration_ok = False
        print(f"Mapper configuration failed: {type(error).__name__}", file=output)

    expected_tables = {f"app.{name}" for name in MODELS}
    for model in MODELS.values():
        registered = model.__table__.fullname in expected_tables
        model_registration_ok = model_registration_ok and registered
        _status(model.__name__, registered, output)

    if not model_registration_ok:
        print("\nFINAL RESULT                    FAIL", file=output)
        print(output.getvalue(), end="")
        return 1

    try:
        result, live_report = _verify_live_database(
            lambda: get_session_factory()(),
            output,
        )
    except DatabaseConfigurationError as error:
        if isinstance(error, DatabaseNotConfiguredError):
            print("\nLIVE VERIFICATION               SKIPPED (DATABASE_URL not configured)", file=output)
            print("\nFINAL RESULT                    SKIPPED", file=output)
            result = 2
        else:
            print("\nDatabase configuration verification failed", file=output)
            print("FINAL RESULT                    FAIL", file=output)
            result = 1
        print(output.getvalue(), end="")
        return result
    except SQLAlchemyError as error:
        print(f"\nLive ORM verification failed: {type(error).__name__}", file=output)
        print("FINAL RESULT                    FAIL", file=output)
        print(output.getvalue(), end="")
        return 1
    finally:
        dispose_engine()

    if not live_report:
        print("\nFINAL RESULT                    FAIL", file=output)
        result = 1
    print(output.getvalue(), end="")
    return result


def main() -> int:
    return verify_orm()


if __name__ == "__main__":
    raise SystemExit(main())
