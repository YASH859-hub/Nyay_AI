from __future__ import annotations

import ipaddress
import os
import re
from dataclasses import dataclass

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, URL, make_url


def verifier_output_is_healthy(output: str) -> bool:
    if not re.search(r"(?m)^FINAL RESULT\s+PASS\s*$", output):
        return False
    return not re.search(r"(?m)^.+\s+(FAIL|SKIPPED)\s*$", output)


def verifier_output_failed_check(output: str, label: str) -> bool:
    line = re.compile(r"(?m)^" + re.escape(label) + r"\s+FAIL\s*$")
    final_failed = re.search(r"(?m)^FINAL RESULT\s+FAIL\s*$", output)
    return bool(line.search(output) and final_failed)


EXPECTED_DATABASE = "nyay_identity_test"
EXPECTED_MARKER = "nyay_identity_test_v1"
EXPECTED_ROLE = "nyay_test"
EXPECTED_PORT = 54329


@dataclass(frozen=True)
class DisposableDatabaseTarget:
    url: URL
    engine: Engine

    @property
    def verifier_database_url(self) -> str:
        return self.url.render_as_string(hide_password=False)


def require_disposable_database(*, allow_skip: bool = True) -> URL:
    raw = os.getenv("TEST_DATABASE_URL")
    if not raw:
        if allow_skip:
            pytest.skip("TEST_DATABASE_URL is not configured.")
        raise RuntimeError("TEST_DATABASE_URL is required.")

    url = make_url(raw)
    if url.drivername not in {"postgresql", "postgresql+psycopg"}:
        raise RuntimeError("TEST_DATABASE_URL must use PostgreSQL Psycopg.")
    if url.query:
        raise RuntimeError("TEST_DATABASE_URL must not use query or service overrides.")
    if url.host not in {"127.0.0.1", "localhost", "::1"}:
        raise RuntimeError("TEST_DATABASE_URL must use an explicit loopback host.")
    if url.host in {"localhost", "::1"}:
        raise RuntimeError("TEST_DATABASE_URL must use 127.0.0.1.")
    try:
        if not ipaddress.ip_address(url.host).is_loopback:
            raise RuntimeError("TEST_DATABASE_URL must use a loopback host.")
    except ValueError as exc:
        raise RuntimeError("TEST_DATABASE_URL must use a loopback host.") from exc

    if url.port != EXPECTED_PORT:
        raise RuntimeError("TEST_DATABASE_URL must use the disposable test port.")
    if url.database != EXPECTED_DATABASE:
        raise RuntimeError("TEST_DATABASE_URL uses an unexpected test database name.")
    if os.getenv("TEST_DISPOSABLE_MUTATION", "").lower() != "true":
        raise RuntimeError("TEST_DISPOSABLE_MUTATION=true is required.")
    marker = os.getenv("TEST_DATABASE_MARKER")
    if marker != EXPECTED_MARKER:
        raise RuntimeError("TEST_DATABASE_MARKER=nyay_identity_test_v1 is required.")
    return url


def open_validated_disposable_database() -> DisposableDatabaseTarget:
    url = require_disposable_database(allow_skip=False)
    engine = create_engine(url)
    try:
        with engine.connect() as guard:
            marker_rows = guard.execute(text("""
                SELECT marker
                FROM app.test_environment_marker
            """)).scalars().all()
            current_database = guard.execute(text(
                "SELECT current_database()"
            )).scalar_one()
            current_role = guard.execute(text(
                "SELECT current_user"
            )).scalar_one()
        if marker_rows != [EXPECTED_MARKER]:
            raise RuntimeError("Server-side disposable marker is missing or mismatched.")
        if current_database != EXPECTED_DATABASE:
            raise RuntimeError("Connected database does not match the disposable target.")
        if current_role != EXPECTED_ROLE:
            raise RuntimeError("Unexpected disposable database role.")
        return DisposableDatabaseTarget(url=url, engine=engine)
    except BaseException:
        engine.dispose()
        raise
