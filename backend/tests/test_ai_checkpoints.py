"""Offline contract tests for Migration 009 and PostgresSaver configuration."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.app.core.config import Settings
from backend.app.core.exceptions import DatabaseNotConfiguredError
from backend.app.intelligence.orchestration.checkpointer import (
    close_postgres_checkpointer,
    get_postgres_checkpointer,
    verify_checkpoint_schema,
)
from backend.app.services.exceptions import ServiceUnavailableError

_REPO_ROOT = Path(__file__).resolve().parents[2]
_MIGRATION_009 = _REPO_ROOT / "scripts" / "sql" / "migrations" / "009_ai_checkpoints.sql"
_ROLLBACK_009 = _REPO_ROOT / "scripts" / "sql" / "rollback" / "009_ai_checkpoints.sql"
_VERIFY_009 = _REPO_ROOT / "scripts" / "sql" / "verification" / "phase_6_ai_checkpoints.sql"


def test_migration_009_schema_rollback_and_verification_sql_contracts():
    mig_sql = _MIGRATION_009.read_text(encoding="utf-8")
    rb_sql = _ROLLBACK_009.read_text(encoding="utf-8")
    ver_sql = _VERIFY_009.read_text(encoding="utf-8")

    for table in (
        "app.checkpoint_migrations",
        "app.checkpoints",
        "app.checkpoint_blobs",
        "app.checkpoint_writes",
    ):
        assert table in mig_sql
        assert f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY" in mig_sql
        assert f"REVOKE ALL ON TABLE {table} FROM PUBLIC" in mig_sql
        assert f"REVOKE ALL ON TABLE {table} FROM anon" in mig_sql
        assert f"REVOKE ALL ON TABLE {table} FROM authenticated" in mig_sql
        assert table.split(".", 1)[1] in ver_sql

    assert "CONCURRENTLY" not in mig_sql.upper()
    assert "VALUES (0), (1), (2), (3), (4), (5), (6), (7), (8), (9)" in mig_sql
    assert "app.allow_ai_checkpoint_rollback" in rb_sql
    assert "BEGIN TRANSACTION READ ONLY;" in ver_sql


def test_postgres_checkpointer_fails_closed_when_unconfigured_or_unmigrated():
    close_postgres_checkpointer()
    try:
        with pytest.raises(DatabaseNotConfiguredError):
            get_postgres_checkpointer(Settings(_env_file=None, database_url=None))

        class _UnmigratedCursor:
            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

            def execute(self, _sql):
                return None

            def fetchone(self):
                return {"ready": False, "ver": -1}

        fake_saver = SimpleNamespace(_cursor=lambda: _UnmigratedCursor())
        with pytest.raises(ServiceUnavailableError):
            verify_checkpoint_schema(fake_saver)  # type: ignore[arg-type]
    finally:
        close_postgres_checkpointer()
