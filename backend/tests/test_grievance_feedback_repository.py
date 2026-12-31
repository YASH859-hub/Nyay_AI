from __future__ import annotations

from datetime import UTC, datetime, timedelta
import uuid

import pytest

from backend.app.models.grievance import Grievance
from backend.app.models.grievance_feedback import (
    GrievanceFeedback,
    GrievanceFeedbackRequest,
    GrievanceReopening,
)
from backend.app.models.grievance_workflow import GrievanceAssignment, GrievanceResolution
from backend.app.repositories.grievance_feedback import GrievanceFeedbackRepository
from backend.app.repositories.pagination import (
    PaginationRequest,
    RepositoryIntegrityError,
    RepositoryValidationError,
)
from scripts.verify_grievance_feedback import _seed_feedback_sqlite


def test_feedback_repository_projections_uniqueness_and_validation():
    engine, SessionLocal, ids, mem_ids, _, _, _ = _seed_feedback_sqlite()
    try:
        gid = uuid.uuid4()
        aid = uuid.uuid4()
        rid = uuid.uuid4()
        now = datetime(2026, 6, 1, 9, 0, 0, tzinfo=UTC)
        with SessionLocal() as db:
            db.add(
                Grievance(
                    id=gid,
                    tracking_number="NYAY-2026-REPO5CTEST01",
                    citizen_id=ids["citizen"],
                    title="Repository test road case",
                    description="Repository layer feedback persistence check.",
                    original_language="en",
                    category_id="C001",
                    department_id="D001",
                    taluka_name="Nanded",
                    status="RESOLVED",
                    priority="HIGH",
                    sla_days=5,
                    sla_due_at=now + timedelta(days=5),
                    is_sensitive=False,
                    identity_hiding=False,
                    auto_resolution_allowed=True,
                    submission_channel="WEB",
                    submitted_at=now,
                    created_at=now,
                    updated_at=now,
                    version=4,
                )
            )
            db.add(
                GrievanceAssignment(
                    id=aid,
                    grievance_id=gid,
                    department_id="D001",
                    officer_membership_id=mem_ids["off_d001_a"],
                    assigned_by_membership_id=mem_ids["sup_d001"],
                    is_active=False,
                    assigned_at=now,
                    ended_at=now + timedelta(hours=1),
                    ended_by_membership_id=mem_ids["off_d001_a"],
                    end_reason="Resolved by assigned officer",
                )
            )
            db.add(
                GrievanceResolution(
                    id=rid,
                    grievance_id=gid,
                    assignment_id=aid,
                    resolved_by_membership_id=mem_ids["off_d001_a"],
                    department_id="D001",
                    resolution_cycle=1,
                    public_resolution_summary="Repaired surface layer and sealed edges cleanly.",
                    resolved_at=now + timedelta(hours=1),
                    created_at=now + timedelta(hours=1),
                )
            )
            db.commit()

            repo = GrievanceFeedbackRepository(db)
            assert repo.feedback_tables_present() is True
            assert repo.has_active_assignment_for_update(gid) is False

            fb = GrievanceFeedback(
                grievance_id=gid,
                resolution_id=rid,
                resolution_cycle=1,
                citizen_id=ids["citizen"],
                decision="CONFIRM",
                confirmation_comment="Looks clean and complete.",
                satisfaction_rating=5,
                previous_status="RESOLVED",
                resulting_status="CLOSED",
                resulting_version=5,
                created_at=now + timedelta(hours=2),
            )
            repo.add_and_flush(fb)
            ro = GrievanceReopening(
                grievance_id=gid,
                resolution_id=rid,
                resolution_cycle=1,
                citizen_id=ids["citizen"],
                related_feedback_id=fb.id,
                reopening_source="CLOSED_GRIEVANCE_REOPEN",
                reopen_reason="Drainage edge crumbled after rainfall.",
                previous_status="CLOSED",
                resulting_status="REOPENED",
                resulting_version=6,
                reopened_at=now + timedelta(hours=3),
            )
            repo.add_and_flush(ro)
            req = GrievanceFeedbackRequest(
                actor_user_id=ids["citizen"],
                grievance_id=gid,
                resolution_id=rid,
                action_type="CONFIRM_RESOLUTION",
                idempotency_key=uuid.uuid4(),
                request_fingerprint="a" * 64,
                previous_status="RESOLVED",
                resulting_status="CLOSED",
                resulting_version=5,
                result_reference=fb.id,
                created_at=now + timedelta(hours=2),
            )
            repo.add_and_flush(req)
            repo.commit()

            assert repo.count_reopenings_for_grievance(gid) == 1
            res_page = repo.list_resolutions_for_grievance(
                gid,
                pagination=PaginationRequest(page=1, page_size=10),
            )
            assert res_page.total == 1
            assert repo.get_feedback_for_resolution(rid) is not None
            assert repo.get_reopening_for_resolution(rid) is not None
            assert "complete" not in repr(repo.get_feedback_by_id(fb.id))
            assert "crumbled" not in repr(repo.get_reopening_by_id(ro.id))

            with pytest.raises(RepositoryValidationError):
                repo.get_feedback_by_id("not-a-uuid")  # type: ignore[arg-type]

            # Duplicate feedback for same resolution raises RepositoryIntegrityError
            with pytest.raises(RepositoryIntegrityError):
                repo.add_and_flush(
                    GrievanceFeedback(
                        grievance_id=gid,
                        resolution_id=rid,
                        resolution_cycle=1,
                        citizen_id=ids["citizen"],
                        decision="DISPUTE",
                        dispute_reason="Duplicate feedback attempt on same resolution.",
                        previous_status="RESOLVED",
                        resulting_status="REOPENED",
                        resulting_version=6,
                        created_at=now + timedelta(hours=4),
                    )
                )
            repo.rollback()
    finally:
        engine.dispose()
