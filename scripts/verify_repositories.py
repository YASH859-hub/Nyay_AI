from __future__ import annotations

import io
import re
from typing import TextIO
from uuid import uuid4

from sqlalchemy import event, func, select, text
from sqlalchemy.exc import SQLAlchemyError

from backend.app.core.exceptions import DatabaseConfigurationError
from backend.app.database.connection import dispose_engine, get_engine
from backend.app.database.session import get_session_factory
from backend.app.models import Department, GrievanceCategory, HistoricalGrievance, Taluka
from backend.app.repositories import (
    CategoryFilters,
    CategoryRepository,
    DepartmentRepository,
    HistoricalGrievanceFilters,
    HistoricalGrievanceRepository,
    PaginationRequest,
    RepositoryDatabaseError,
    TalukaRepository,
)

MANDATORY_CHECKS = frozenset({
    "repository_imports",
    "repository_initialization",
    "connection",
    "read_only",
    "department_count",
    "category_count",
    "history_count",
    "taluka_count",
    "department_access",
    "jurisdiction",
    "category_access",
    "boolean_filters",
    "combined_filters",
    "pagination",
    "resolution_statistics",
    "sla_statistics",
    "evidence_restrictions",
    "database_read_only",
    "credential_redaction",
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


def _safe_report(report: str, forbidden: tuple[str | None, ...]) -> str:
    for value in sorted((item for item in forbidden if item), key=len, reverse=True):
        report = report.replace(value, "[REDACTED]")
    return report


def _report_excludes(report: str, forbidden: tuple[str | None, ...]) -> bool:
    return all(not value or value not in report for value in forbidden)


def _capture_statement(
    statements: list[str],
):
    def capture(
        connection,
        cursor,
        statement,
        parameters,
        context,
        executemany,
    ):
        del connection, cursor, parameters, context, executemany
        statements.append(statement)

    return capture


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


def _run(output: TextIO) -> int:
    results = VerificationResults()
    session = get_session_factory()()
    engine = get_engine()
    statements: list[str] = []
    listener = _capture_statement(statements)
    event.listen(engine, "before_cursor_execute", listener)
    forbidden = (
        engine.url.render_as_string(hide_password=False),
        engine.url.username,
        engine.url.password,
    )
    pool = engine.pool
    try:
        connection = session.connection()
        connection.execute(text("SET TRANSACTION READ ONLY"))
        read_only = connection.execute(
            text("SHOW transaction_read_only")
        ).scalar_one() == "on"
        _status(output, "Connection", True)
        _status(output, "Read-only transaction", read_only)
        results.record("connection", True)
        results.record("read_only", read_only)

        departments = DepartmentRepository(session)
        categories = CategoryRepository(session)
        history = HistoricalGrievanceRepository(session)
        talukas = TalukaRepository(session)
        results.record(
            "repository_initialization",
            all(repository is not None for repository in (
                departments,
                categories,
                history,
                talukas,
            )),
        )
        results.record("repository_imports", True)

        print("\nDEPARTMENT REPOSITORY", file=output)
        department_count = departments.count()
        department_count_direct = session.scalar(
            select(func.count()).select_from(Department)
        )
        print(f"{'Department count':<35} {department_count}", file=output)
        results.record("department_count", department_count == department_count_direct)
        department_id = session.scalar(select(Department.department_id).limit(1))
        department = departments.get_by_id(department_id) if department_id else None
        name_match = (
            departments.get_by_name(department.department_name)
            if department is not None
            else None
        )
        missing_department = departments.get_by_id(f"__missing_{uuid4().hex}__")
        department_exists = (
            departments.exists(department_id) if department_id else False
        )
        print(f"{'Lookup':<35} {'PASS' if department is not None and name_match is not None else 'FAIL'}", file=output)
        print(f"{'Missing record handling':<35} {'PASS' if missing_department is None else 'FAIL'}", file=output)
        results.record(
            "department_access",
            department is not None and name_match is not None
            and missing_department is None and department_exists,
        )

        print("\nCATEGORY REPOSITORY", file=output)
        category_count = categories.count()
        category_count_direct = session.scalar(
            select(func.count()).select_from(GrievanceCategory)
        )
        print(f"{'Category count':<35} {category_count}", file=output)
        results.record("category_count", category_count == category_count_direct)
        category_id = session.scalar(select(GrievanceCategory.category_id).limit(1))
        category = categories.get_with_department(category_id) if category_id else None
        sensitive_count = categories.get_sensitive_categories().total
        identity_hidden_count = categories.get_identity_hidden_categories().total
        candidates = categories.get_auto_resolution_candidates()
        expected_sensitive = session.scalar(
            select(func.count()).select_from(GrievanceCategory).where(
                GrievanceCategory.sensitive.is_(True)
            )
        )
        expected_identity_hidden = session.scalar(
            select(func.count()).select_from(GrievanceCategory).where(
                GrievanceCategory.identity_hiding.is_(True)
            )
        )
        expected_candidates = session.scalar(
            select(func.count()).select_from(GrievanceCategory).where(
                GrievanceCategory.auto_resolution_allowed.is_(True),
                GrievanceCategory.sensitive.is_(False),
                GrievanceCategory.identity_hiding.is_(False),
            )
        )
        for label, value in (
            ("Sensitive categories", sensitive_count),
            ("Identity hiding", identity_hidden_count),
            ("Preliminary auto-resolution flags", candidates.total),
        ):
            print(f"{label:<35} {value}", file=output)
        print(
            f"{'Department relationship':<35} "
            f"{'PASS' if category is not None and category.department is not None else 'FAIL'}",
            file=output,
        )
        results.record(
            "category_access",
            category is not None and category.department is not None
            and categories.get_by_id(f"__missing_{uuid4().hex}__") is None,
        )
        candidate_flags_ok = all(
            item.auto_resolution_allowed is True
            and item.sensitive is False
            and item.identity_hiding is False
            for item in candidates.items
        )
        results.record(
            "boolean_filters",
            sensitive_count == expected_sensitive
            and identity_hidden_count == expected_identity_hidden
            and candidates.total == expected_candidates
            and candidate_flags_ok,
        )

        print("\nHISTORICAL REPOSITORY", file=output)
        history_count = history.count()
        history_count_direct = session.scalar(
            select(func.count()).select_from(HistoricalGrievance)
        )
        resolution = history.get_resolution_statistics()
        sla = history.get_sla_statistics()
        independent = session.execute(
            text(
                """
                SELECT COUNT(*) AS total,
                       COUNT(*) FILTER (WHERE resolution_date IS NOT NULL) AS completed,
                       COUNT(*) FILTER (WHERE resolution_date IS NULL) AS incomplete,
                       CAST(AVG(resolution_date - submission_date) FILTER (
                           WHERE resolution_date IS NOT NULL
                       ) AS NUMERIC(12, 2)) AS average_days,
                       CAST(PERCENTILE_CONT(0.5) WITHIN GROUP (
                           ORDER BY resolution_date - submission_date
                       ) FILTER (WHERE resolution_date IS NOT NULL) AS NUMERIC(12, 2))
                           AS median_days,
                       COUNT(*) FILTER (
                           WHERE resolution_date IS NOT NULL
                             AND resolution_date - submission_date > sla_days
                       ) AS late,
                       COUNT(*) FILTER (
                           WHERE resolution_date IS NOT NULL
                             AND resolution_date - submission_date <= sla_days
                       ) AS within_sla,
                       CAST(
                           COUNT(*) FILTER (
                               WHERE resolution_date IS NOT NULL
                                 AND resolution_date - submission_date > sla_days
                           ) * 100.00
                           / NULLIF(COUNT(*) FILTER (
                               WHERE resolution_date IS NOT NULL
                           ), 0) AS NUMERIC(5, 2)
                       ) AS breach_percentage,
                       CAST(AVG(
                           resolution_date - submission_date - sla_days
                       ) FILTER (
                           WHERE resolution_date IS NOT NULL
                             AND resolution_date - submission_date > sla_days
                       ) AS NUMERIC(12, 2)) AS average_delay
                FROM app.mock_grievance_history
                """
            )
        ).mappings().one()
        print(f"{'Total grievances':<35} {history_count}", file=output)
        print(f"{'Completed':<35} {resolution.completed_cases}", file=output)
        print(f"{'Incomplete':<35} {resolution.incomplete_cases}", file=output)
        print(f"{'Late':<35} {sla.late_cases}", file=output)
        print(f"{'Within SLA':<35} {sla.within_sla_cases}", file=output)
        breach = sla.historical_breach_percentage
        print(
            f"{'Breach percentage':<35} "
            f"{f'{breach:.2f}%' if breach is not None else 'N/A'}",
            file=output,
        )
        results.record("history_count", history_count == history_count_direct)
        results.record(
            "resolution_statistics",
            resolution.total_cases == independent["total"]
            and resolution.completed_cases == independent["completed"]
            and resolution.incomplete_cases == independent["incomplete"]
            and resolution.average_resolution_days == independent["average_days"]
            and resolution.median_resolution_days == independent["median_days"],
        )
        results.record(
            "sla_statistics",
            sla.completed_cases == independent["completed"]
            and sla.late_cases == independent["late"]
            and sla.within_sla_cases == independent["within_sla"]
            and sla.historical_breach_percentage
            == independent["breach_percentage"]
            and sla.average_delay_days_for_late_cases
            == independent["average_delay"],
        )

        dynamic_history = session.execute(
            select(
                HistoricalGrievance.category_id,
                HistoricalGrievance.department_id,
                HistoricalGrievance.broad_location_taluka,
            ).limit(1)
        ).one_or_none()
        if dynamic_history is not None:
            filters = HistoricalGrievanceFilters(
                category_id=dynamic_history.category_id,
                department_id=dynamic_history.department_id,
                taluka=dynamic_history.broad_location_taluka,
            )
            filtered_page = history.list_paginated(
                filters,
                PaginationRequest(page=1, page_size=5),
            )
            combined_ok = (
                filtered_page.total == history.count(filters)
                and all(
                    item.category_id == dynamic_history.category_id
                    and item.department_id == dynamic_history.department_id
                    and item.broad_location_taluka
                    == dynamic_history.broad_location_taluka
                    for item in filtered_page.items
                )
            )
            next_page = history.list_paginated(
                filters,
                PaginationRequest(page=2, page_size=5),
            )
            paginates_without_overlap = not {
                item.grievance_id for item in filtered_page.items
            }.intersection(item.grievance_id for item in next_page.items)
        else:
            combined_ok = False
            paginates_without_overlap = False
        results.record("combined_filters", combined_ok)
        results.record("pagination", combined_ok and paginates_without_overlap)

        print("\nTALUKA REPOSITORY", file=output)
        taluka_count = talukas.count()
        taluka_count_direct = session.scalar(select(func.count()).select_from(Taluka))
        print(f"{'Taluka count':<35} {taluka_count}", file=output)
        taluka_name = session.scalar(select(Taluka.name).order_by(Taluka.name).limit(1))
        taluka_valid = (
            taluka_name is not None
            and talukas.get_by_name(taluka_name) is not None
            and talukas.exists(taluka_name)
        )
        if taluka_valid:
            covered = departments.get_by_taluka(
                taluka_name,
                PaginationRequest(page_size=5),
            )
            jurisdiction_valid = (
                len(covered.items) == min(covered.total, covered.page_size)
                and len({item.department_id for item in covered.items})
                == len(covered.items)
            )
        else:
            jurisdiction_valid = False
        print(f"{'Location validation':<35} {'PASS' if taluka_valid else 'FAIL'}", file=output)
        print(f"{'Department jurisdiction':<35} {'PASS' if jurisdiction_valid else 'FAIL'}", file=output)
        results.record("taluka_count", taluka_count == taluka_count_direct)
        results.record("jurisdiction", taluka_valid and jurisdiction_valid)

        print("\nSECURITY", file=output)
        evidence = history.list_evidence_candidates(limit=5)
        evidence_ids = [item.grievance_id for item in evidence]
        expected_evidence = session.scalar(
            select(func.count())
            .select_from(HistoricalGrievance)
            .join(
                GrievanceCategory,
                GrievanceCategory.category_id == HistoricalGrievance.category_id,
            )
            .where(
                HistoricalGrievance.resolution_date.is_not(None),
                HistoricalGrievance.resolution_text.is_not(None),
                func.length(func.btrim(HistoricalGrievance.resolution_text)) > 0,
                HistoricalGrievance.sensitive.is_(False),
                HistoricalGrievance.identity_hiding.is_(False),
                GrievanceCategory.sensitive.is_(False),
                GrievanceCategory.identity_hiding.is_(False),
            )
        )
        if evidence_ids:
            evidence_flags = session.execute(
                select(
                    HistoricalGrievance.sensitive,
                    HistoricalGrievance.identity_hiding,
                    GrievanceCategory.sensitive,
                    GrievanceCategory.identity_hiding,
                )
                .join(
                    GrievanceCategory,
                    GrievanceCategory.category_id
                    == HistoricalGrievance.category_id,
                )
                .where(HistoricalGrievance.grievance_id.in_(evidence_ids))
            ).all()
            evidence_ok = (
                len(evidence) == min(expected_evidence or 0, 5)
                and len(evidence_flags) == len(evidence)
                and all(not any(flags) for flags in evidence_flags)
            )
        else:
            evidence_ok = (expected_evidence or 0) == 0
        results.record("evidence_restrictions", evidence_ok)
        _status(output, "Evidence restrictions", evidence_ok)

        readonly_queries = _read_only_statements(statements)
        results.record("database_read_only", readonly_queries)
        _status(output, "Read-only execution", readonly_queries)

        current_report = output.getvalue()
        safe_report = _safe_report(current_report, forbidden)
        credential_redaction = _report_excludes(safe_report, forbidden)
        output.seek(0)
        output.truncate(0)
        output.write(safe_report)
        results.record("credential_redaction", credential_redaction)
        _status(output, "Credentials and URL redacted", credential_redaction)

    finally:
        event.remove(engine, "before_cursor_execute", listener)
        session.close()
        cleanup_ok = pool.checkedout() == 0
        results.record("session_cleanup", cleanup_ok)
        dispose_engine()
        _status(output, "Session cleanup", cleanup_ok)

    # Session cleanup is mandatory and is evaluated after the session is closed.
    passed = results.complete()
    print("\nMANDATORY CHECKS", file=output)
    for name in sorted(MANDATORY_CHECKS):
        _status(output, name.replace("_", " ").title(), results.checks.get(name))
    print(
        "\nFINAL RESULT                       "
        + ("PASS" if passed else "FAIL"),
        file=output,
    )
    final_report = output.getvalue()
    final_report = _safe_report(final_report, forbidden)
    print(final_report, end="")
    return 0 if passed else 1


def verify_repositories() -> int:
    output = io.StringIO()
    print("=" * 50, file=output)
    print("NYAY SAATHI - REPOSITORY VERIFICATION", file=output)
    print("=" * 50, file=output)
    print("\nREPOSITORIES", file=output)
    _status(output, "Repository imports", True)
    try:
        result = _run(output)
    except DatabaseConfigurationError:
        print("\nDATABASE                          SKIPPED (configuration unavailable)", file=output)
        print("\nFINAL RESULT                       SKIPPED", file=output)
        print(output.getvalue(), end="")
        return 2
    except (SQLAlchemyError, RepositoryDatabaseError):
        print("\nRepository verification failed safely", file=output)
        print("FINAL RESULT                       FAIL", file=output)
        print(output.getvalue(), end="")
        return 1
    return result


def main() -> int:
    return verify_repositories()


if __name__ == "__main__":
    raise SystemExit(main())
