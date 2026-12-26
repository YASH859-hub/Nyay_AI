from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts.verify_identity import (
    MANDATORY_CHECKS,
    VerificationResults,
    _exact_check_constraint,
    _matches_allowed_values,
    aggregate_check_status,
    redact_sensitive_text,
    sanitized_exception_diagnostic,
)

from backend.tests.identity_db_support import (
    verifier_output_failed_check,
    verifier_output_is_healthy,
)


ROLES = ("CITIZEN", "STAFF", "ADMIN")
LANGUAGES = ("mr", "hi", "en")
DEPARTMENT_ROLES = ("OFFICER", "SUPERVISOR")
ALLOWED = {
    "platform_role": ROLES,
    "preferred_language": LANGUAGES,
    "department_role": DEPARTMENT_ROLES,
}


def catalog_expression(column, members):
    literals = ["'" + member.replace("'", "''") + "'::text" for member in members]
    return f"({column} = ANY (ARRAY[{', '.join(literals)}]))"


@pytest.mark.parametrize(("column", "members", "valid"), [
    ("platform_role", ROLES, True),
    ("preferred_language", LANGUAGES, True),
    ("department_role", DEPARTMENT_ROLES, True),
    ("platform_role", ROLES[::-1], True),
    ("platform_role", ROLES + ("admin",), False),
    ("platform_role", ROLES + ("Admin",), False),
    ("platform_role", ROLES + ("",), False),
    ("platform_role", ROLES + ("  ",), False),
    ("platform_role", ROLES + (" ADMIN",), False),
    ("platform_role", ROLES + ("ADMIN ",), False),
    ("platform_role", ROLES + ("STA FF",), False),
    ("platform_role", ("CITIZEN", "STAFF", "admin"), False),
    ("platform_role", ("CITIZEN", "ADMIN"), False),
    ("platform_role", ROLES + ("SUPER_ADMIN",), False),
    ("preferred_language", LANGUAGES + ("EN",), False),
    ("preferred_language", LANGUAGES + ("gu",), False),
    ("department_role", DEPARTMENT_ROLES + ("officer",), False),
    ("department_role", DEPARTMENT_ROLES + ("MANAGER",), False),
    ("platform_role", ROLES + ("AD'MIN",), False),
    ("platform_role", ROLES + ("admin", ""), False),
    ("platform_role", ROLES + ("ADMIN",), False),
])
def test_catalog_allowed_values(column, members, valid):
    expression = catalog_expression(column, members)
    assert _matches_allowed_values(expression, column, set(ALLOWED[column])) is valid


def test_formatting_in_pg_check_expression():
    expression = """ ( ( platform_role = aNy (
        aRRaY [ 'ADMIN' :: TEXT, 'CITIZEN' :: text, 'STAFF' :: text ] )
    ) ) """
    assert _matches_allowed_values(expression, "platform_role", set(ROLES))


def test_literal_delimiters_and_doubled_quotes_are_data():
    literal = "O'Brien, (test)"
    assert _matches_allowed_values(catalog_expression("col", [literal]), "col", {literal})


@pytest.mark.parametrize("expression", [
    catalog_expression("platform_role", ROLES) + " OR TRUE",
    catalog_expression("platform_role", ROLES) + " OR platform_role IS NOT NULL",
    catalog_expression("department_role", ROLES),
    catalog_expression("platform_role", ROLES)[:-1],
    catalog_expression("platform_role", ROLES) + ")",
    catalog_expression("platform_role", ROLES) + "; SELECT 1",
    "platform_role = ANY(ARRAY['CITIZEN','STAFF','ADMIN',NULL::text])",
    "platform_role = ANY(ARRAY['CITIZEN','STAFF','ADMIN])",
    "platform_role = ANY(ARRAY['CITIZEN','STAFF',upper('ADMIN')])",
    "platform_role = ANY(ARRAY['CITIZEN','STAFF','ADMIN'::citext])",
    "platform_role <> ANY(ARRAY['CITIZEN','STAFF','ADMIN'])",
])
def test_unsupported_check_expression(expression):
    assert not _matches_allowed_values(expression, "platform_role", set(ROLES))


@pytest.mark.parametrize(("columns", "validated", "count"), [
    (["platform_role"], True, 0),
    (["platform_role"], True, 2),
    (["platform_role"], False, 1),
    (["preferred_language"], True, 1),
    (["platform_role", "preferred_language"], True, 1),
])
def test_constraint_requires_one_validated_single_column_check(columns, validated, count):
    row = SimpleNamespace(
        constrained_columns=columns,
        convalidated=validated,
        expression=catalog_expression("platform_role", ROLES),
    )
    session = Mock()
    session.execute.return_value.fetchall.return_value = [row] * count
    assert not _exact_check_constraint(
        session, table="profiles", column="platform_role", allowed=set(ROLES),
    )


@pytest.mark.parametrize("check", [
    "platform_role_constraint", "language_constraint", "department_role_constraint",
])
def test_absent_or_skipped_constraint_prevents_pass(check):
    results = VerificationResults()
    for name in MANDATORY_CHECKS - {check}:
        results.record(name, True)
    assert not results.complete()
    results.record(check, None)
    assert not results.complete()


def test_missing_mandatory_checks_cannot_pass():
    results = VerificationResults()
    for name in MANDATORY_CHECKS:
        results.record(name, True)
    assert results.complete()
    results.record("profiles_table", None)
    assert not results.complete()


def test_failed_mandatory_checks_cannot_pass():
    results = VerificationResults()
    for name in MANDATORY_CHECKS:
        results.record(name, True)
    results.record("profiles_rls", False)
    assert not results.complete()


def test_identity_verifier_exports_central_registry():
    assert "profiles_table" in MANDATORY_CHECKS
    assert "memberships_table" in MANDATORY_CHECKS
    assert "profile_provisioning_trigger" in MANDATORY_CHECKS
    assert "restricted_client_privileges" in MANDATORY_CHECKS


def test_grouped_check_aggregation_distinguishes_skip_from_fail():
    assert aggregate_check_status([True, True]) is True
    assert aggregate_check_status([True, None]) is None
    assert aggregate_check_status([True, False]) is False


def test_sanitized_diagnostics_include_stage_and_sqlstate():
    class Orig:
        pgcode = "42703"

    class ProgrammingError(Exception):
        orig = Orig()

    diagnostic = sanitized_exception_diagnostic(
        "server_default_inspection",
        ProgrammingError(),
    )
    assert "server_default_inspection" in diagnostic
    assert "ProgrammingError" in diagnostic
    assert "42703" in diagnostic
    assert "postgresql://" not in diagnostic


def test_connection_success_survives_later_catalog_failure():
    results = VerificationResults()
    results.record("database_connection", True)
    results.record("database_read_only", True)
    results.record("profiles_table", False)
    assert results.checks["database_connection"] is True
    assert results.checks["database_read_only"] is True
    assert not results.complete()


def test_credentials_and_identity_canaries_are_redacted():
    assert redact_sensitive_text("postgresql://user:password@example") == "[REDACTED]"
    assert redact_sensitive_text("aadhaar=1234") == "[REDACTED]"
    assert redact_sensitive_text("display_name=Citizen") == "display_name=Citizen"


def test_negative_output_parser_requires_exact_failed_label():
    output = """
Profile timestamp trigger           PASS
FINAL RESULT                        FAIL
"""
    assert not verifier_output_failed_check(
        output,
        "Profile timestamp trigger",
    )


def test_healthy_output_parser_requires_all_pass():
    output = """
Profile timestamp trigger           PASS
FINAL RESULT                        PASS
"""
    assert verifier_output_is_healthy(output)
    assert not verifier_output_is_healthy(output.replace(
        "Profile timestamp trigger           PASS",
        "Profile timestamp trigger           SKIPPED",
    ))
