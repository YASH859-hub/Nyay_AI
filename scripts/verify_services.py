from __future__ import annotations

import io
import re
from typing import TextIO

from sqlalchemy import event, func, select, text
from sqlalchemy.exc import SQLAlchemyError

from backend.app.core.exceptions import DatabaseConfigurationError
from backend.app.database.connection import dispose_engine, get_engine
from backend.app.database.session import get_session_factory
from backend.app.models import Department, GrievanceCategory, HistoricalGrievance, Taluka
from backend.app.repositories import (
    CategoryRepository,
    DepartmentRepository,
    HistoricalGrievanceRepository,
    TalukaRepository,
)
from backend.app.schemas import PaginationParams
from backend.app.services import (
    CategoryService,
    DepartmentService,
    HistoricalGrievanceService,
    TalukaService,
)
from backend.app.services.exceptions import ServiceError


MANDATORY_CHECKS = frozenset({
    "pydantic_imports",
    "service_imports",
    "database_connection",
    "read_only",
    "category_count",
    "category_policy",
    "category_routing",
    "department_count",
    "department_projection",
    "taluka_count",
    "canonical_taluka",
    "history_count",
    "resolution_statistics",
    "sla_statistics",
    "evidence_metadata",
    "pagination_metadata",
    "identity_map",
    "credential_redaction",
    "database_read_only",
    "session_cleanup",
})


class VerificationResults:
    def __init__(self) -> None:
        self.checks: dict[str, bool | None] = {}

    def record(self, name: str, result: bool | None) -> None:
        self.checks[name] = result

    def complete(self) -> bool:
        return all(self.checks.get(name) is True for name in MANDATORY_CHECKS)


def _status(output: TextIO, label: str, result: bool | None) -> None:
    state = "SKIPPED" if result is None else "PASS" if result else "FAIL"
    print(f"{label:<35} {state}", file=output)


def _read_only_statements(statements: list[str]) -> bool:
    write_keyword = re.compile(
        r"\b(INSERT|UPDATE|DELETE|MERGE|CREATE|ALTER|DROP|TRUNCATE|"
        r"GRANT|REVOKE|COMMENT|COPY|CALL|DO|REFRESH|VACUUM|REINDEX)\b",
        re.IGNORECASE,
    )
    for statement in statements:
        normalized = statement.strip()
        if not normalized:
            continue
        verb = normalized.split(None, 1)[0].upper()
        if verb in {"SELECT", "SHOW"} and not write_keyword.search(normalized):
            continue
        if normalized.upper() == "SET TRANSACTION READ ONLY":
            continue
        return False
    return True


def _safe_report(report: str, forbidden: tuple[str | None, ...]) -> str:
    for value in sorted((item for item in forbidden if item), key=len, reverse=True):
        report = report.replace(value, "[REDACTED]")
    return report


def _report_excludes(report: str, forbidden: tuple[str | None, ...]) -> bool:
    return all(not value or value not in report for value in forbidden)


def _capture_statement(statements: list[str]):
    def capture(connection, cursor, statement, parameters, context, executemany):
        del connection, cursor, parameters, context, executemany
        statements.append(statement)
    return capture


def verify_services() -> int:
    output = io.StringIO()
    results = VerificationResults()
    results.record("pydantic_imports", PaginationParams().page == 1)
    print("NYAY SAATHI - PHASE 2C SERVICE VERIFICATION", file=output)
    print("\nCONFIGURATION", file=output)

    session = None
    engine = None
    listener = None
    statements: list[str] = []
    forbidden: tuple[str | None, ...] = ()
    pool = None
    try:
        session = get_session_factory()()
        engine = get_engine()
        pool = engine.pool
        forbidden = (
            engine.url.render_as_string(hide_password=False),
            engine.url.username,
            engine.url.password,
        )
        listener = _capture_statement(statements)
        event.listen(engine, "before_cursor_execute", listener)
        connection = session.connection()
        connection.execute(text("SET TRANSACTION READ ONLY"))
        read_only = connection.execute(
            text("SHOW transaction_read_only")
        ).scalar_one() == "on"
        results.record("database_connection", True)
        results.record("read_only", read_only)

        categories = CategoryRepository(session)
        departments = DepartmentRepository(session)
        talukas = TalukaRepository(session)
        history = HistoricalGrievanceRepository(session)
        category_service = CategoryService(categories, departments)
        department_service = DepartmentService(departments)
        taluka_service = TalukaService(talukas)
        history_service = HistoricalGrievanceService(history)
        results.record("service_imports", all(
            service is not None
            for service in (
                category_service,
                department_service,
                taluka_service,
                history_service,
            )
        ))

        category_count = category_service.list_categories()
        direct_category_count = session.scalar(
            select(func.count()).select_from(GrievanceCategory)
        )
        results.record("category_count", category_count.total_items == direct_category_count)

        department_count = department_service.list_departments()
        direct_department_count = session.scalar(
            select(func.count()).select_from(Department)
        )
        results.record(
            "department_count",
            department_count.total_items == direct_department_count,
        )

        taluka_count = taluka_service.count_talukas()
        direct_taluka_count = session.scalar(select(func.count()).select_from(Taluka))
        results.record("taluka_count", taluka_count == direct_taluka_count)

        category_id = session.scalar(select(GrievanceCategory.category_id).limit(1))
        if category_id:
            policy = category_service.get_policy_context(category_id)
            routing = category_service.get_routing_context(category_id)
            results.record(
                "category_policy",
                policy.category_id == category_id
                and policy.is_auto_resolution_candidate == (
                    policy.auto_resolution_allowed
                    and not policy.sensitive
                    and not policy.identity_hiding
                ),
            )
            results.record(
                "category_routing",
                routing.responsible_department_id
                == routing.department.department_id,
            )
        else:
            results.record("category_policy", None)
            results.record("category_routing", None)

        department_id = session.scalar(select(Department.department_id).limit(1))
        if department_id:
            department = department_service.get_department(department_id)
            dumped = department.model_dump()
            results.record(
                "department_projection",
                not any(
                    name in dumped
                    for name in (
                        "contact_email_demo",
                        "contact_channel",
                        "mock_webhook_id",
                        "notes",
                    )
                ),
            )
        else:
            results.record("department_projection", None)

        taluka_name = session.scalar(select(Taluka.name).order_by(Taluka.name).limit(1))
        if taluka_name:
            canonical = taluka_service.normalize_taluka(taluka_name)
            results.record("canonical_taluka", canonical.name == taluka_name)
        else:
            results.record("canonical_taluka", None)

        direct_history_count = session.scalar(
            select(func.count()).select_from(HistoricalGrievance)
        )
        history_page = history_service.list_history_summaries()
        results.record("history_count", history_page.total_items == direct_history_count)

        resolution = history_service.get_resolution_statistics()
        sla = history_service.get_sla_statistics()
        results.record(
            "resolution_statistics",
            resolution.completed_cases + resolution.incomplete_cases
            == resolution.total_cases,
        )
        results.record(
            "sla_statistics",
            sla.late_cases + sla.within_sla_cases == sla.completed_cases,
        )

        evidence = history_service.get_evidence_metadata(limit=5)
        evidence_dump = [item.model_dump_json() for item in evidence]
        results.record(
            "evidence_metadata",
            all(
                "complaint_text" not in text
                and "resolution_text" not in text
                for text in evidence_dump
            ),
        )

        summary = history_service.list_history_summaries()
        results.record(
            "pagination_metadata",
            summary.total_items >= len(summary.items)
            and summary.page == 1,
        )

        first_summary = history_service.list_history_summaries()
        if first_summary.items:
            identity_id = first_summary.items[0].grievance_id
            full = history.get_by_id(identity_id)
            repeated = history_service.list_history_summaries()
            if full is None:
                matches = False
            else:
                matches = any(
                    item.grievance_id == identity_id
                    for item in repeated.items
                )
            results.record(
                "identity_map",
                full is not None and matches and all(
                    "complaint_text" not in item.model_dump_json()
                    and "resolution_text" not in item.model_dump_json()
                    and "citizen_feedback" not in item.model_dump_json()
                    for item in repeated.items
                ),
            )
        else:
            results.record("identity_map", None)

        readonly = _read_only_statements(statements)
        results.record("database_read_only", readonly)

        redacted = _safe_report(output.getvalue(), forbidden)
        results.record(
            "credential_redaction",
            _report_excludes(redacted, forbidden),
        )
    except DatabaseConfigurationError:
        print("\nDATABASE                          SKIPPED (configuration unavailable)", file=output)
        print("\nFINAL RESULT                       SKIPPED", file=output)
        print(output.getvalue(), end="")
        return 2
    except (SQLAlchemyError, ServiceError, RuntimeError) as exc:
        del exc
        print("\nService verification failed safely", file=output)
        print("FINAL RESULT                       FAIL", file=output)
        print(output.getvalue(), end="")
        return 1
    finally:
        if engine is not None and listener is not None:
            event.remove(engine, "before_cursor_execute", listener)
        if session is not None:
            session.close()
            if pool is not None:
                results.record("session_cleanup", pool.checkedout() == 0)
        dispose_engine()

    passed = results.complete()
    print("\nMANDATORY CHECKS", file=output)
    for name in sorted(MANDATORY_CHECKS):
        _status(output, name.replace("_", " ").title(), results.checks.get(name))
    print(
        "\nFINAL RESULT                       "
        + ("PASS" if passed else "FAIL"),
        file=output,
    )
    final_report = _safe_report(output.getvalue(), forbidden)
    print(final_report, end="")
    return 0 if passed else 1


def main() -> int:
    return verify_services()


if __name__ == "__main__":
    raise SystemExit(main())
