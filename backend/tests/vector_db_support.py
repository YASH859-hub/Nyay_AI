from __future__ import annotations

import ipaddress
import os
import re
from dataclasses import dataclass

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, URL, make_url

EXPECTED_VECTOR_DATABASE = "nyay_vector_test"
EXPECTED_VECTOR_MARKER = "nyay_vector_test_v1"
EXPECTED_VECTOR_ROLE = "nyay_vector_test"
EXPECTED_VECTOR_PORT = 54330


def vector_verifier_output_is_healthy(output: str) -> bool:
    if not re.search(r"(?m)^FINAL RESULT\s+PASS\s*$", output):
        return False
    if not re.search(r"(?m)^Infrastructure readiness\s+PASS\s*$", output):
        return False
    return not re.search(r"(?m)^.+\s+(?:FAIL|SKIPPED)(?:\s+\(.*\))?\s*$", output)


def vector_verifier_output_failed_check(output: str, label: str) -> bool:
    line = re.compile(
        r"(?m)^" + re.escape(label) + r"\s+FAIL(?:\s+\(.*\))?\s*$"
    )
    final_failed = re.search(r"(?m)^FINAL RESULT\s+FAIL\s*$", output)
    return bool(line.search(output) and final_failed)


@dataclass(frozen=True)
class DisposableVectorDatabaseTarget:
    url: URL
    engine: Engine

    @property
    def verifier_database_url(self) -> str:
        return self.url.render_as_string(hide_password=False)


def require_disposable_vector_database(*, allow_skip: bool = True) -> URL:
    raw = os.getenv("TEST_VECTOR_DATABASE_URL")
    if not raw:
        if allow_skip:
            pytest.skip("TEST_VECTOR_DATABASE_URL is not configured.")
        raise RuntimeError("TEST_VECTOR_DATABASE_URL is required.")

    url = make_url(raw)
    if url.drivername != "postgresql+psycopg":
        raise RuntimeError("TEST_VECTOR_DATABASE_URL must use PostgreSQL Psycopg 3.")
    if url.query:
        raise RuntimeError(
            "TEST_VECTOR_DATABASE_URL must not use query or service overrides."
        )
    if url.host in {"localhost", "::1"}:
        raise RuntimeError("TEST_VECTOR_DATABASE_URL must use 127.0.0.1.")
    if url.host != "127.0.0.1":
        raise RuntimeError("TEST_VECTOR_DATABASE_URL must use explicit loopback 127.0.0.1.")
    try:
        if not ipaddress.ip_address(url.host).is_loopback:
            raise RuntimeError("TEST_VECTOR_DATABASE_URL must use a loopback host.")
    except ValueError as exc:
        raise RuntimeError("TEST_VECTOR_DATABASE_URL must use a loopback host.") from exc

    if url.port != EXPECTED_VECTOR_PORT:
        raise RuntimeError("TEST_VECTOR_DATABASE_URL must use the disposable vector port 54330.")
    if url.database != EXPECTED_VECTOR_DATABASE:
        raise RuntimeError("TEST_VECTOR_DATABASE_URL uses an unexpected test database name.")
    if url.username != EXPECTED_VECTOR_ROLE:
        raise RuntimeError("TEST_VECTOR_DATABASE_URL uses an unexpected test user.")
    if os.getenv("TEST_VECTOR_DISPOSABLE_MUTATION", "").lower() != "true":
        raise RuntimeError("TEST_VECTOR_DISPOSABLE_MUTATION=true is required.")
    if os.getenv("TEST_VECTOR_DATABASE_MARKER") != EXPECTED_VECTOR_MARKER:
        raise RuntimeError(
            "TEST_VECTOR_DATABASE_MARKER=nyay_vector_test_v1 is required."
        )
    return url


def open_validated_disposable_vector_database() -> DisposableVectorDatabaseTarget:
    url = require_disposable_vector_database(allow_skip=False)
    engine = create_engine(url)
    try:
        with engine.connect() as guard:
            marker_rows = guard.execute(
                text("SELECT marker FROM app.test_environment_marker")
            ).scalars().all()
            current_database = guard.execute(
                text("SELECT current_database()")
            ).scalar_one()
            current_role = guard.execute(
                text("SELECT current_user")
            ).scalar_one()
        if marker_rows != [EXPECTED_VECTOR_MARKER]:
            raise RuntimeError(
                "Server-side disposable vector marker is missing or mismatched."
            )
        if current_database != EXPECTED_VECTOR_DATABASE:
            raise RuntimeError(
                "Connected database does not match the disposable vector target."
            )
        if current_role != EXPECTED_VECTOR_ROLE:
            raise RuntimeError("Unexpected disposable vector database role.")
        return DisposableVectorDatabaseTarget(url=url, engine=engine)
    except BaseException:
        engine.dispose()
        raise
