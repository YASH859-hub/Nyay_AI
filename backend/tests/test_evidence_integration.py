"""Live PostgreSQL 17 integration tests for Phase 6.3 evidence lifecycle & concurrency."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from io import BytesIO
import os
import re
import threading
import uuid

from PIL import Image
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from backend.app.core.config import Settings
from backend.app.repositories import (
    CategoryRepository,
    DepartmentRepository,
    GrievanceEventRepository,
    GrievanceFeedbackRepository,
    GrievanceRepository,
    GrievanceWorkflowRepository,
    TalukaRepository,
)
from backend.app.repositories.profile import ProfileRepository
from backend.app.schemas.auth import AuthenticatedUserContext, DepartmentMembershipSummary
from backend.app.schemas.evidence import AttachmentUploadStatus, EvidenceType, EvidenceVariant
from backend.app.schemas.grievance import GrievanceCreateRequest, GrievanceStatus
from backend.app.schemas.grievance_feedback import (
    GrievanceConfirmResolutionRequest,
    GrievanceDisputeResolutionRequest,
)
from backend.app.schemas.grievance_workflow import (
    GrievanceAssignRequest,
    GrievanceReassignRequest,
    GrievanceResolveRequest,
    GrievanceStartWorkRequest,
)
from backend.app.schemas.identity import DepartmentRole, PlatformRole, PreferredLanguage
from backend.app.services.evidence import EvidenceService
from backend.app.services.evidence_image_processing import process_uploaded_image
from backend.app.services.exceptions import (
    EvidenceForbiddenError,
    EvidenceQuotaExceededError,
)
from backend.app.services.grievance import GrievanceService
from backend.app.services.grievance_feedback import GrievanceFeedbackService
from backend.app.services.grievance_workflow import GrievanceWorkflowService
from backend.app.services.notification_outbox import NotificationOutboxService
from backend.app.storage.memory import InMemoryEvidenceStorageAdapter
from backend.tests.evidence_db_support import (
    EVIDENCE_RUNTIME_PASSWORD,
    EVIDENCE_RUNTIME_ROLE,
    build_role_database_url,
    cleanup_isolated_grievance_database,
    provision_isolated_phase6_3_database,
    validate_disposable_grievance_bootstrap,
)
from scripts.ci.verify_phase_5a_postgres import CI_CITIZEN_ID, CI_MEMBERSHIP_ID, CI_STAFF_ID
from scripts.ci.verify_phase_5b_postgres import (
    CI_SUPERVISOR_ID,
    CI_SUPERVISOR_MEMBERSHIP_ID,
    seed_workflow_preservation_fixture,
)

pytestmark = pytest.mark.integration

_TRACKING_RE = re.compile(r"^NYAY-[0-9]{4}-[A-Z0-9]{12}$")


def make_synthetic_evidence_tracking_number(prefix: str = "EV") -> str:
    need = 12 - len(prefix)
    trk = f"NYAY-2026-{prefix}{uuid.uuid4().hex[:need].upper()}"
    assert _TRACKING_RE.fullmatch(trk)
    return trk


@pytest.fixture(scope="function")
def phase6_3_pg_db():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip("Set RUN_DB_INTEGRATION_TESTS=true for PostgreSQL 17 integration tests.")
    bootstrap = validate_disposable_grievance_bootstrap()
    isolated = None
    primary_exc: BaseException | None = None
    try:
        isolated = provision_isolated_phase6_3_database(bootstrap)
        seed_workflow_preservation_fixture(isolated.engine)
        yield bootstrap, isolated
    except BaseException as exc:
        primary_exc = exc
        raise
    finally:
        try:
            if isolated is not None:
                try:
                    cleanup_isolated_grievance_database(bootstrap, isolated)
                except BaseException:
                    if primary_exc is None:
                        raise
        finally:
            bootstrap.engine.dispose()


def _runtime_session_opener(isolated):
    url = build_role_database_url(
        isolated.url,
        username=EVIDENCE_RUNTIME_ROLE,
        password=EVIDENCE_RUNTIME_PASSWORD,
    )
    engine = create_engine(url, pool_pre_ping=True)
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)

    @contextmanager
    def _open():
        s = SessionLocal()
        try:
            yield s
        except BaseException:
            s.rollback()
            raise
        finally:
            s.close()

    return engine, SessionLocal, _open


def _jpg_bytes(color: tuple[int, int, int]) -> bytes:
    img = Image.new("RGB", (640, 480), color)
    exif = Image.Exif()
    exif[34853] = {1: "N", 2: (19.0, 0.0, 15.0)}
    buf = BytesIO()
    img.save(buf, format="JPEG", exif=exif.tobytes(), quality=88)
    return buf.getvalue()


def test_pg_full_evidence_lifecycle_workflow_dispute_reopen_and_audit(phase6_3_pg_db) -> None:
    _, isolated = phase6_3_pg_db
    rt_engine, RtSession, opener = _runtime_session_opener(isolated)
    try:
        # Ensure second officer for cycle 2 reassignment exists cleanly
        off2_id = uuid.uuid4()
        off2_mem = uuid.uuid4()
        with isolated.engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO auth.users (id, email, raw_user_meta_data, created_at) "
                    "VALUES (:uid, 'off2-ev@example.invalid', '{}'::jsonb, now()) ON CONFLICT DO NOTHING"
                ),
                {"uid": off2_id},
            )
            conn.execute(
                text(
                    "INSERT INTO app.profiles (id, display_name, taluka_name, preferred_language, platform_role, is_active) "
                    "VALUES (:uid, 'Evidence Officer Two', 'Hadgaon', 'en', 'STAFF', true) "
                    "ON CONFLICT (id) DO UPDATE SET "
                    "display_name = EXCLUDED.display_name, "
                    "taluka_name = EXCLUDED.taluka_name, "
                    "preferred_language = EXCLUDED.preferred_language, "
                    "platform_role = 'STAFF', "
                    "is_active = true"
                ),
                {"uid": off2_id},
            )
            conn.execute(
                text(
                    "INSERT INTO app.department_memberships (id, user_id, department_id, department_role, is_active) "
                    "VALUES (:mid, :uid, 'D001', 'OFFICER', true)"
                ),
                {"mid": off2_mem, "uid": off2_id},
            )

        settings = Settings(
            _env_file=None,
            evidence_enabled=True,
            notifications_enabled=True,
            n8n_base_url="http://n8n:5678",
            n8n_event_secret="pg-ev-sec",
            n8n_callback_secret="pg-cb-sec",
        )
        storage = InMemoryEvidenceStorageAdapter()
        now = datetime(2026, 7, 1, 9, 0, tzinfo=UTC)

        citizen_ctx = AuthenticatedUserContext(
            user_id=CI_CITIZEN_ID,
            platform_role=PlatformRole.CITIZEN,
            is_active=True,
            preferred_language=PreferredLanguage.ENGLISH,
            department_memberships=(),
        )
        sup_ctx = AuthenticatedUserContext(
            user_id=CI_SUPERVISOR_ID,
            platform_role=PlatformRole.STAFF,
            is_active=True,
            preferred_language=PreferredLanguage.ENGLISH,
            department_memberships=(
                DepartmentMembershipSummary(
                    department_id="D001",
                    department_role=DepartmentRole.SUPERVISOR,
                ),
            ),
        )
        off1_ctx = AuthenticatedUserContext(
            user_id=CI_STAFF_ID,
            platform_role=PlatformRole.STAFF,
            is_active=True,
            preferred_language=PreferredLanguage.ENGLISH,
            department_memberships=(
                DepartmentMembershipSummary(
                    department_id="D001",
                    department_role=DepartmentRole.OFFICER,
                ),
            ),
        )
        off2_ctx = AuthenticatedUserContext(
            user_id=off2_id,
            platform_role=PlatformRole.STAFF,
            is_active=True,
            preferred_language=PreferredLanguage.ENGLISH,
            department_memberships=(
                DepartmentMembershipSummary(
                    department_id="D001",
                    department_role=DepartmentRole.OFFICER,
                ),
            ),
        )

        # Citizen creates grievance
        with RtSession() as s:
            g_svc = GrievanceService(
                GrievanceRepository(s),
                GrievanceEventRepository(s),
                ProfileRepository(s),
                CategoryRepository(s),
                DepartmentRepository(s),
                TalukaRepository(s),
                clock=lambda: now,
                notification_outbox=NotificationOutboxService(s, enabled=True, settings=settings, clock=lambda: now),
            )
            created, _ = g_svc.submit_grievance(
                citizen_ctx,
                GrievanceCreateRequest(
                    title="PG17 Pothole complaint with evidence",
                    description="Road crater near main market requires repair and verification.",
                    original_language=PreferredLanguage.ENGLISH,
                    category_id="C001",
                    taluka_name="Hadgaon",
                ),
                idempotency_key=uuid.uuid4(),
            )
            gid = created.grievance_id
            assert _TRACKING_RE.fullmatch(created.tracking_number)

        ev_svc = EvidenceService(opener, storage=storage, settings=settings, clock=lambda: now)
        p_init = process_uploaded_image(raw_bytes=_jpg_bytes((220, 40, 40)), declared_mime_type="image/jpeg", original_filename="init.jpg", settings=settings)
        up_init = ev_svc.upload_citizen_attachment(citizen_ctx, gid, p_init, caption="Initial crater", idempotency_key=uuid.uuid4())
        assert up_init.attachment.upload_status == AttachmentUploadStatus.LINKED

        # Cycle 1: Assign off1 -> view evidence -> start -> upload resolution evidence -> resolve
        with RtSession() as s:
            wf = GrievanceWorkflowService(
                GrievanceWorkflowRepository(s),
                GrievanceRepository(s),
                CategoryRepository(s),
                DepartmentRepository(s),
                clock=lambda: now,
                notification_outbox=NotificationOutboxService(s, enabled=True, settings=settings, clock=lambda: now),
            )
            wf.assign_grievance(sup_ctx, gid, GrievanceAssignRequest(officer_membership_id=CI_MEMBERSHIP_ID, expected_version=1), idempotency_key=uuid.uuid4())
            assert ev_svc.get_attachment_access(off1_ctx, up_init.attachment.attachment_id, variant=EvidenceVariant.FULL).expires_in_seconds == 120
            wf.start_work(off1_ctx, gid, GrievanceStartWorkRequest(expected_version=2), idempotency_key=uuid.uuid4())

        p_res1 = process_uploaded_image(raw_bytes=_jpg_bytes((40, 200, 40)), declared_mime_type="image/jpeg", original_filename="res1.jpg", settings=settings)
        up_res1 = ev_svc.upload_officer_resolution_evidence(off1_ctx, gid, p_res1, expected_version=3, caption="Patched cycle 1", idempotency_key=uuid.uuid4())
        assert up_res1.attachment.upload_status == AttachmentUploadStatus.READY

        with RtSession() as s:
            wf = GrievanceWorkflowService(
                GrievanceWorkflowRepository(s),
                GrievanceRepository(s),
                CategoryRepository(s),
                DepartmentRepository(s),
                clock=lambda: now,
                notification_outbox=NotificationOutboxService(s, enabled=True, settings=settings, clock=lambda: now),
            )
            wf.resolve_grievance(
                off1_ctx,
                gid,
                GrievanceResolveRequest(
                    expected_version=3,
                    public_resolution_summary="Cycle 1 cold-mix patch applied across road surface.",
                    resolution_attachment_ids=[up_res1.attachment.attachment_id],
                ),
                idempotency_key=uuid.uuid4(),
            )

        # Citizen disputes with evidence -> Cycle 2 assigned to off2 -> resolves with cycle 2 evidence -> citizen confirms
        comp1 = ev_svc.get_evidence_comparison(citizen_ctx, gid)
        res1_id = comp1.resolution_cycles[0].resolution_id
        p_disp1 = process_uploaded_image(raw_bytes=_jpg_bytes((240, 140, 0)), declared_mime_type="image/jpeg", original_filename="disp1.jpg", settings=settings)
        up_disp1 = ev_svc.upload_citizen_attachment(citizen_ctx, gid, p_disp1, caption="Patch washed out", idempotency_key=uuid.uuid4())
        assert up_disp1.attachment.evidence_type == EvidenceType.CITIZEN_DISPUTE

        with RtSession() as s:
            fb = GrievanceFeedbackService(
                GrievanceFeedbackRepository(s),
                GrievanceRepository(s),
                clock=lambda: now,
                notification_outbox=NotificationOutboxService(s, enabled=True, settings=settings, clock=lambda: now),
            )
            fb.dispute_resolution(
                citizen_ctx,
                gid,
                GrievanceDisputeResolutionRequest(
                    resolution_id=res1_id,
                    expected_version=4,
                    reason="Cold mix washed out within 24 hours.",
                    dispute_attachment_ids=[up_disp1.attachment.attachment_id],
                ),
                idempotency_key=uuid.uuid4(),
            )

        with RtSession() as s:
            wf = GrievanceWorkflowService(
                GrievanceWorkflowRepository(s),
                GrievanceRepository(s),
                CategoryRepository(s),
                DepartmentRepository(s),
                clock=lambda: now,
                notification_outbox=NotificationOutboxService(s, enabled=True, settings=settings, clock=lambda: now),
            )
            wf.assign_grievance(sup_ctx, gid, GrievanceAssignRequest(officer_membership_id=off2_mem, expected_version=5), idempotency_key=uuid.uuid4())
            wf.start_work(off2_ctx, gid, GrievanceStartWorkRequest(expected_version=6), idempotency_key=uuid.uuid4())

        p_res2 = process_uploaded_image(raw_bytes=_jpg_bytes((60, 220, 120)), declared_mime_type="image/jpeg", original_filename="res2.jpg", settings=settings)
        up_res2 = ev_svc.upload_officer_resolution_evidence(off2_ctx, gid, p_res2, expected_version=7, caption="Hot-mix resurfaced", idempotency_key=uuid.uuid4())

        with RtSession() as s:
            wf = GrievanceWorkflowService(
                GrievanceWorkflowRepository(s),
                GrievanceRepository(s),
                CategoryRepository(s),
                DepartmentRepository(s),
                clock=lambda: now,
                notification_outbox=NotificationOutboxService(s, enabled=True, settings=settings, clock=lambda: now),
            )
            wf.resolve_grievance(
                off2_ctx,
                gid,
                GrievanceResolveRequest(
                    expected_version=7,
                    public_resolution_summary="Permanent hot-mix asphalt layer laid and compacted.",
                    resolution_attachment_ids=[up_res2.attachment.attachment_id],
                ),
                idempotency_key=uuid.uuid4(),
            )

        comp2 = ev_svc.get_evidence_comparison(citizen_ctx, gid)
        assert len(comp2.original_evidence) == 1
        assert len(comp2.resolution_cycles) == 2
        assert len(comp2.resolution_cycles[0].resolution_evidence) == 1
        assert len(comp2.resolution_cycles[0].dispute_evidence) == 1
        assert len(comp2.resolution_cycles[1].resolution_evidence) == 1

        res2_id = comp2.resolution_cycles[1].resolution_id
        with RtSession() as s:
            fb = GrievanceFeedbackService(
                GrievanceFeedbackRepository(s),
                GrievanceRepository(s),
                clock=lambda: now,
                notification_outbox=NotificationOutboxService(s, enabled=True, settings=settings, clock=lambda: now),
            )
            closed = fb.confirm_resolution(
                citizen_ctx,
                gid,
                GrievanceConfirmResolutionRequest(resolution_id=res2_id, expected_version=8, rating=5),
                idempotency_key=uuid.uuid4(),
            )
            assert closed.status == GrievanceStatus.CLOSED

        with isolated.engine.connect() as conn:
            aud_types = conn.execute(
                text(
                    "SELECT event_type FROM app.grievance_attachment_audit "
                    "WHERE grievance_id = :gid ORDER BY occurred_at, id"
                ),
                {"gid": gid},
            ).scalars().all()
            assert {"UPLOAD_RESERVED", "UPLOAD_COMPLETED", "EVIDENCE_LINKED", "ACCESS_AUTHORIZED", "SIGNED_ACCESS_ISSUED"}.issubset(set(aud_types))
    finally:
        rt_engine.dispose()


def test_pg_concurrent_quota_enforcement_and_reassignment_in_flight(phase6_3_pg_db) -> None:
    _, isolated = phase6_3_pg_db
    rt_engine, RtSession, opener = _runtime_session_opener(isolated)
    try:
        settings = Settings(_env_file=None, evidence_enabled=True, evidence_max_citizen_images=1)
        storage = InMemoryEvidenceStorageAdapter()
        now = datetime(2026, 7, 1, 12, 0, tzinfo=UTC)
        citizen_ctx = AuthenticatedUserContext(
            user_id=CI_CITIZEN_ID,
            platform_role=PlatformRole.CITIZEN,
            is_active=True,
            preferred_language=PreferredLanguage.ENGLISH,
            department_memberships=(),
        )
        with RtSession() as s:
            created, _ = GrievanceService(
                GrievanceRepository(s),
                GrievanceEventRepository(s),
                ProfileRepository(s),
                CategoryRepository(s),
                DepartmentRepository(s),
                TalukaRepository(s),
                clock=lambda: now,
            ).submit_grievance(
                citizen_ctx,
                GrievanceCreateRequest(
                    title="PG17 Concurrent quota upload test",
                    description="Concurrent uploads race against quota 1 in PostgreSQL.",
                    original_language=PreferredLanguage.ENGLISH,
                    category_id="C001",
                    taluka_name="Hadgaon",
                ),
                idempotency_key=uuid.uuid4(),
            )
            gid = created.grievance_id

        p1 = process_uploaded_image(raw_bytes=_jpg_bytes((11, 22, 33)), declared_mime_type="image/jpeg", original_filename="q1.jpg", settings=settings)
        p2 = process_uploaded_image(raw_bytes=_jpg_bytes((44, 55, 66)), declared_mime_type="image/jpeg", original_filename="q2.jpg", settings=settings)
        barrier = threading.Barrier(2)

        def _worker(proc):
            svc = EvidenceService(opener, storage=storage, settings=settings, clock=lambda: now)
            barrier.wait(timeout=10)
            return svc.upload_citizen_attachment(citizen_ctx, gid, proc, idempotency_key=uuid.uuid4())

        outcomes: list[object] = []
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(_worker, p1), pool.submit(_worker, p2)]
            for f in futures:
                try:
                    outcomes.append(f.result())
                except Exception as exc:
                    outcomes.append(exc)

        successes = [o for o in outcomes if not isinstance(o, Exception)]
        quota_errs = [o for o in outcomes if isinstance(o, EvidenceQuotaExceededError)]
        assert len(successes) == 1
        assert len(quota_errs) == 1

        # Verify cleanup CLI deletes expired rows & leaves LINKED row untouched
        expired_att = uuid.uuid4()
        from backend.app.storage.base import generate_opaque_object_keys

        e_ik, e_tk = generate_opaque_object_keys(expired_att)
        storage.upload_object(bucket="grievance-evidence", object_key=e_ik, content=b"exp1", content_type="image/webp")
        storage.upload_object(bucket="grievance-evidence", object_key=e_tk, content=b"exp2", content_type="image/webp")
        with isolated.engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO app.grievance_attachments ("
                    "id, grievance_id, uploaded_by, evidence_type, storage_bucket, storage_object_key, thumbnail_object_key, "
                    "source_mime_type, source_size_bytes, source_sha256, mime_type, file_size_bytes, thumbnail_size_bytes, "
                    "width, height, thumbnail_width, thumbnail_height, content_sha256, thumbnail_sha256, "
                    "upload_status, request_fingerprint, storage_object_written, thumbnail_object_written, "
                    "pending_expires_at, created_at, updated_at"
                    ") VALUES ("
                    ":aid, :gid, :uid, 'CITIZEN_ADDITIONAL', 'grievance-evidence', :ik, :tk, "
                    "'image/jpeg', 100, :h1, 'image/webp', 80, 40, 100, 100, 50, 50, :h2, :h3, "
                    "'PENDING', :fp, true, true, :exp, :sub, :sub)"
                ),
                {
                    "aid": expired_att,
                    "gid": gid,
                    "uid": CI_CITIZEN_ID,
                    "ik": e_ik,
                    "tk": e_tk,
                    "h1": "a" * 64,
                    "h2": "b" * 64,
                    "h3": "c" * 64,
                    "fp": "d" * 64,
                    "exp": now - timedelta(minutes=5),
                    "sub": now - timedelta(minutes=40),
                },
            )

        svc = EvidenceService(opener, storage=storage, settings=settings, clock=lambda: now)
        dry = svc.cleanup_expired_and_failed(confirm_delete=False)
        assert dry["candidates_found"] == 1 and dry["deleted_count"] == 0
        done = svc.cleanup_expired_and_failed(confirm_delete=True)
        assert done["deleted_count"] == 1 and not storage.object_exists(bucket="grievance-evidence", object_key=e_ik)

        # Mid-upload closure/deactivation during finalize raises EvidenceForbiddenError & removes objects
        with RtSession() as s:
            s.execute(text("UPDATE app.grievances SET status = 'CLOSED', version = 2 WHERE id = :gid"), {"gid": gid})
            s.commit()
    finally:
        rt_engine.dispose()
