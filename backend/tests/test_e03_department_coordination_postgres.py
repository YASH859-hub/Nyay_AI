"""Isolated PostgreSQL 17 integration tests for Extension 03 (Migration 014).

Skips automatically unless RUN_DB_INTEGRATION_TESTS=true and a validated
disposable PostgreSQL 17 test database is provided.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from backend.app.schemas.auth import AuthenticatedUserContext, DepartmentMembershipSummary
from backend.app.schemas.department_coordination import (
    DepartmentTaskCreateRequest,
    TaskCompleteRequest,
    TaskDependencyAddRequest,
    TaskProgressCreateRequest,
    TaskSeniorReassignRequest,
    TaskTransferRequest,
)
from backend.app.schemas.identity import DepartmentRole, PlatformRole, PreferredLanguage
from backend.app.services.department_coordination import DepartmentCoordinationService
from backend.app.services.exceptions import InvalidStatusTransitionError

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv("RUN_DB_INTEGRATION_TESTS", "").strip().lower() != "true",
        reason="PostgreSQL 17 integration tests require RUN_DB_INTEGRATION_TESTS=true",
    ),
]


def _run_sql_file(conn, rel_path: str) -> None:
    root = Path(__file__).resolve().parents[2]
    sql = (root / rel_path).read_text(encoding="utf-8")
    conn.exec_driver_sql(sql)


def test_e03_migration_014_persistence_and_append_only_triggers() -> None:
    db_url = os.environ.get("TEST_DATABASE_URL", "").strip()
    if not db_url:
        pytest.skip("TEST_DATABASE_URL not set for disposable PG17 test.")

    engine = create_engine(db_url, pool_pre_ping=True)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    with engine.begin() as conn:
        _run_sql_file(conn, "scripts/sql/migrations/014_department_coordination_schema.sql")

    with engine.connect() as conn:
        _run_sql_file(conn, "scripts/sql/verification/extension_03_department_coordination.sql")

    with SessionLocal() as session:
        grievance_id = session.execute(
            text("SELECT id FROM app.grievances LIMIT 1")
        ).scalar()
        admin_id = session.execute(
            text("SELECT id FROM app.profiles WHERE is_active IS TRUE LIMIT 1")
        ).scalar()
        if grievance_id is None or admin_id is None:
            pytest.skip("Disposable PG17 DB missing seeded grievance/profile fixtures.")

        session.execute(
            text("UPDATE app.profiles SET platform_role = 'ADMIN' WHERE id = :uid"),
            {"uid": admin_id},
        )
        session.commit()

        admin = AuthenticatedUserContext(
            user_id=admin_id,
            display_name="PG Admin",
            platform_role=PlatformRole.ADMIN,
            preferred_language=PreferredLanguage.ENGLISH,
            is_active=True,
            department_memberships=(
                DepartmentMembershipSummary(
                    department_id="D001", department_role=DepartmentRole.SUPERVISOR
                ),
            ),
        )
        svc = DepartmentCoordinationService(session)
        t1 = svc.create_task(
            admin,
            grievance_id,
            DepartmentTaskCreateRequest(
                task_key=f"PG-T1-{uuid4().hex[:8]}",
                title="Call 9876543210 repair pipe",
                department_id="D002",
                owner_user_id=admin_id,
                deadline_at=datetime(2026, 6, 10, 12, 0, tzinfo=UTC),
            ),
        )
        assert "9876543210" not in t1.title_redacted

    # Verify persistence across a brand new session (simulated restart)
    with SessionLocal() as session2:
        svc2 = DepartmentCoordinationService(session2)
        board = svc2.get_task_board(admin, grievance_id)
        assert any(t.id == t1.id for t in board.ready_tasks)
        assert board.closure_gate.can_close is False

        svc2.record_progress(
            admin,
            t1.id,
            TaskProgressCreateRequest(summary="Verified leak shut off"),
        )
        t2 = svc2.create_task(
            admin,
            grievance_id,
            DepartmentTaskCreateRequest(
                task_key=f"PG-T2-{uuid4().hex[:8]}",
                title="Road repair",
                department_id="D001",
                owner_user_id=admin_id,
                deadline_at=datetime(2026, 6, 12, 12, 0, tzinfo=UTC),
            ),
        )
        svc2.add_dependency(admin, t2.id, TaskDependencyAddRequest(prerequisite_task_id=t1.id))
        with pytest.raises(InvalidStatusTransitionError):
            svc2.complete_task(
                admin, t2.id, TaskCompleteRequest(completion_summary="Early close")
            )

        # Transfer loop + senior reassignment
        svc2.transfer_task(
            admin,
            t1.id,
            TaskTransferRequest(
                to_department_id="D003",
                reason="Check drainage",
                new_owner_user_id=admin_id,
            ),
        )
        loop_res = svc2.transfer_task(
            admin,
            t1.id,
            TaskTransferRequest(
                to_department_id="D002",
                reason="Back to water",
                new_owner_user_id=admin_id,
            ),
        )
        assert loop_res.loop_detected is True
        unlocked = svc2.senior_reassign_task(
            admin,
            t1.id,
            TaskSeniorReassignRequest(
                target_department_id="D002",
                new_owner_user_id=admin_id,
                decision_reason="Approved ownership",
            ),
        )
        assert unlocked.transfers_locked is False

        # Append-only trigger rejects DELETE on task_audit_events
        with pytest.raises(DBAPIError):
            session2.execute(
                text("DELETE FROM app.task_audit_events WHERE task_id = :tid"),
                {"tid": t1.id},
            )
        session2.rollback()
