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
    GrievanceReopenRequest,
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
    DuplicateEvidenceError,
    EvidenceForbiddenError,
    EvidenceNotFoundError,
    EvidenceQuotaExceededError,
    EvidenceStorageUnavailableError,
    GrievanceNotFoundError,
    IdempotencyConflictError,
    SensitiveEvidenceRestrictedError,
    SensitiveWorkflowRestrictedError,
)
from backend.app.services.grievance import GrievanceService
from backend.app.services.grievance_feedback import GrievanceFeedbackService
from backend.app.services.grievance_workflow import GrievanceWorkflowService
from backend.app.services.notification_outbox import NotificationOutboxService
from backend.app.storage.base import generate_opaque_object_keys
from backend.app.storage.exceptions import StorageUnavailableError
from backend.app.storage.memory import InMemoryEvidenceStorageAdapter
from backend.tests.evidence_db_support import (
    EVIDENCE_RUNTIME_PASSWORD,
    EVIDENCE_RUNTIME_ROLE,
    NOTIFY_RUNTIME_ROLE,
    build_role_database_url,
    cleanup_isolated_grievance_database,
    ensure_evidence_runtime_role,
    provision_isolated_phase6_3_database,
    validate_disposable_grievance_bootstrap,
    verify_evidence_runtime_preflight,
)
from backend.tests.notification_db_support import NOTIFY_RUNTIME_PASSWORD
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


def _make_ctxs(
    *,
    off2_id: uuid.UUID | None = None,
):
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
    off2_ctx = (
        AuthenticatedUserContext(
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
        if off2_id is not None
        else None
    )
    return citizen_ctx, sup_ctx, off1_ctx, off2_ctx


def _seed_user_membership(
    isolated,
    *,
    user_id: uuid.UUID,
    email: str,
    display_name: str,
    platform_role: str = "STAFF",
    department_id: str | None = "D001",
    department_role: str | None = "OFFICER",
    membership_id: uuid.UUID | None = None,
    is_active: bool = True,
) -> uuid.UUID | None:
    mid = membership_id or uuid.uuid4()
    with isolated.engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO auth.users (id, email, raw_user_meta_data, created_at) "
                "VALUES (:uid, :email, '{}'::jsonb, now()) ON CONFLICT DO NOTHING"
            ),
            {"uid": user_id, "email": email},
        )
        conn.execute(
            text(
                "INSERT INTO app.profiles (id, display_name, taluka_name, preferred_language, platform_role, is_active) "
                "VALUES (:uid, :dname, 'Hadgaon', 'en', :role, :active) "
                "ON CONFLICT (id) DO UPDATE SET "
                "display_name = EXCLUDED.display_name, "
                "taluka_name = EXCLUDED.taluka_name, "
                "preferred_language = EXCLUDED.preferred_language, "
                "platform_role = EXCLUDED.platform_role, "
                "is_active = EXCLUDED.is_active"
            ),
            {"uid": user_id, "dname": display_name, "role": platform_role, "active": is_active},
        )
        if department_id is not None and department_role is not None:
            conn.execute(
                text(
                    "INSERT INTO app.department_memberships (id, user_id, department_id, department_role, is_active) "
                    "VALUES (:mid, :uid, :did, :drole, :active)"
                ),
                {"mid": mid, "uid": user_id, "did": department_id, "drole": department_role, "active": is_active},
            )
            return mid
    return None


class _PauseOnUploadStorage(InMemoryEvidenceStorageAdapter):
    """Test double that pauses inside upload_object using threading Events (no fragile sleeps)."""

    def __init__(self, *, entered: threading.Event, release: threading.Event) -> None:
        super().__init__()
        self._entered = entered
        self._release = release
        self._paused_once = False
        self._gate = threading.Lock()

    def upload_object(self, *, bucket, object_key, content, content_type, upsert=False):
        should_pause = False
        with self._gate:
            if not self._paused_once:
                self._paused_once = True
                should_pause = True
        if should_pause:
            self._entered.set()
            if not self._release.wait(timeout=15):
                raise RuntimeError("Paused upload event timed out")
        return super().upload_object(
            bucket=bucket,
            object_key=object_key,
            content=content,
            content_type=content_type,
            upsert=upsert,
        )


def test_pg_runtime_role_isolation_and_preflight(phase6_3_pg_db) -> None:
    _, isolated = phase6_3_pg_db
    # Repeated provisioning must remain strictly idempotent without policy drift
    ensure_evidence_runtime_role(isolated.engine)
    ensure_evidence_runtime_role(isolated.engine)

    preflight = verify_evidence_runtime_preflight(
        isolated,
        citizen_id=CI_CITIZEN_ID,
        officer_user_id=CI_STAFF_ID,
        supervisor_user_id=CI_SUPERVISOR_ID,
    )
    assert preflight["runtime_user"] == EVIDENCE_RUNTIME_ROLE
    assert preflight["citizen_visible"] is True
    assert preflight["memberships_visible"] is True
    assert preflight["taluka_count"] > 0
    assert preflight["category_count"] > 0
    assert preflight["department_count"] > 0

    # Verify nyay_notify_runtime retains its own distinct RLS policies & visibility
    notify_url = build_role_database_url(
        isolated.url,
        username=NOTIFY_RUNTIME_ROLE,
        password=NOTIFY_RUNTIME_PASSWORD,
    )
    notify_engine = create_engine(notify_url, pool_pre_ping=True)
    rt_engine, RtSession, _ = _runtime_session_opener(isolated)
    try:
        with notify_engine.connect() as conn:
            cnt = int(
                conn.execute(
                    text("SELECT COUNT(*) FROM app.profiles WHERE id = :uid"),
                    {"uid": CI_CITIZEN_ID},
                ).scalar_one()
            )
            assert cnt == 1
            outbox_cnt = int(conn.execute(text("SELECT COUNT(*) FROM app.notification_outbox")).scalar_one())
            assert outbox_cnt >= 0

        citizen_ctx, _, _, _ = _make_ctxs()
        settings = Settings(
            _env_file=None,
            notifications_enabled=True,
            n8n_base_url="http://n8n:5678",
            n8n_event_secret="pg-ev-sec",
            n8n_callback_secret="pg-cb-sec",
        )
        now = datetime(2026, 7, 1, 8, 30, tzinfo=UTC)
        with RtSession() as s:
            created, _ = GrievanceService(
                GrievanceRepository(s),
                GrievanceEventRepository(s),
                ProfileRepository(s),
                CategoryRepository(s),
                DepartmentRepository(s),
                TalukaRepository(s),
                clock=lambda: now,
                notification_outbox=NotificationOutboxService(s, enabled=True, settings=settings, clock=lambda: now),
            ).submit_grievance(
                citizen_ctx,
                GrievanceCreateRequest(
                    title="Runtime preflight outbox submission",
                    description="Verifies both evidence runtime and notification outbox RLS policies coexist cleanly.",
                    original_language=PreferredLanguage.ENGLISH,
                    category_id="C001",
                    taluka_name="Hadgaon",
                ),
                idempotency_key=uuid.uuid4(),
            )
            assert _TRACKING_RE.fullmatch(created.tracking_number)
            outbox_rows = s.execute(
                text("SELECT COUNT(*) FROM app.notification_outbox WHERE grievance_id = :gid"),
                {"gid": created.grievance_id},
            ).scalar_one()
            assert int(outbox_rows) >= 1
    finally:
        notify_engine.dispose()
        rt_engine.dispose()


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

        # Citizen uploads reopening evidence against confirmed closed cycle 2 -> reopens grievance
        p_reop = process_uploaded_image(raw_bytes=_jpg_bytes((190, 90, 220)), declared_mime_type="image/jpeg", original_filename="reop.jpg", settings=settings)
        up_reop = ev_svc.upload_citizen_attachment(citizen_ctx, gid, p_reop, caption="Surface cracked again", idempotency_key=uuid.uuid4())
        assert up_reop.attachment.evidence_type == EvidenceType.CITIZEN_REOPEN
        assert up_reop.attachment.upload_status == AttachmentUploadStatus.READY

        with RtSession() as s:
            fb = GrievanceFeedbackService(
                GrievanceFeedbackRepository(s),
                GrievanceRepository(s),
                clock=lambda: now,
                notification_outbox=NotificationOutboxService(s, enabled=True, settings=settings, clock=lambda: now),
            )
            reopened = fb.reopen_closed_grievance(
                citizen_ctx,
                gid,
                GrievanceReopenRequest(
                    resolution_id=res2_id,
                    expected_version=9,
                    reason="Asphalt cracked again after heavy rainfall.",
                    reopen_attachment_ids=[up_reop.attachment.attachment_id],
                ),
                idempotency_key=uuid.uuid4(),
            )
            assert reopened.status == GrievanceStatus.REOPENED

        comp3 = ev_svc.get_evidence_comparison(citizen_ctx, gid)
        assert len(comp3.resolution_cycles[1].reopening_evidence) == 1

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


def test_pg_retry_quotas_duplicates_and_replay_all_types(phase6_3_pg_db) -> None:
    _, isolated = phase6_3_pg_db
    rt_engine, RtSession, opener = _runtime_session_opener(isolated)
    try:
        settings = Settings(
            _env_file=None,
            evidence_enabled=True,
            evidence_max_citizen_images=1,
            evidence_max_resolution_images=1,
        )
        storage = InMemoryEvidenceStorageAdapter()
        now = datetime(2026, 7, 1, 10, 0, tzinfo=UTC)
        citizen_ctx, sup_ctx, off1_ctx, _ = _make_ctxs()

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
                    title="PG17 Retry quota and dedup test",
                    description="Verifies failed upload retries revalidate duplicates and quota=1 cleanly.",
                    original_language=PreferredLanguage.ENGLISH,
                    category_id="C001",
                    taluka_name="Hadgaon",
                ),
                idempotency_key=uuid.uuid4(),
            )
            gid = created.grievance_id

        svc = EvidenceService(opener, storage=storage, settings=settings, clock=lambda: now)
        p_a = process_uploaded_image(raw_bytes=_jpg_bytes((10, 20, 30)), declared_mime_type="image/jpeg", original_filename="a.jpg", settings=settings)
        p_b = process_uploaded_image(raw_bytes=_jpg_bytes((70, 80, 90)), declared_mime_type="image/jpeg", original_filename="b.jpg", settings=settings)

        # Case A: Fail A -> upload B (fills quota=1) -> retry A must fail with quota exceeded
        key_a = uuid.uuid4()
        storage.inject_failure("upload_object", StorageUnavailableError("transient outage"))
        with pytest.raises(EvidenceStorageUnavailableError):
            svc.upload_citizen_attachment(citizen_ctx, gid, p_a, idempotency_key=key_a)

        up_b = svc.upload_citizen_attachment(citizen_ctx, gid, p_b, idempotency_key=uuid.uuid4())
        assert up_b.attachment.upload_status == AttachmentUploadStatus.LINKED

        with pytest.raises(EvidenceQuotaExceededError):
            svc.upload_citizen_attachment(citizen_ctx, gid, p_a, idempotency_key=key_a)

        # Case B: Delete B -> retry A with same key succeeds (no self-quota or self-dup!)
        svc.delete_attachment(citizen_ctx, up_b.attachment.attachment_id)
        retried_a = svc.upload_citizen_attachment(citizen_ctx, gid, p_a, idempotency_key=key_a)
        assert retried_a.attachment.upload_status == AttachmentUploadStatus.LINKED
        assert retried_a.idempotent_replay is False

        # Case C: Completed replay returns idempotent_replay=True
        replay_a = svc.upload_citizen_attachment(citizen_ctx, gid, p_a, idempotency_key=key_a)
        assert replay_a.idempotent_replay is True
        assert replay_a.attachment.attachment_id == retried_a.attachment.attachment_id

        # Case D: Officer retry after duplicate exists fails with DuplicateEvidenceError
        with RtSession() as s:
            wf = GrievanceWorkflowService(
                GrievanceWorkflowRepository(s),
                GrievanceRepository(s),
                CategoryRepository(s),
                DepartmentRepository(s),
                clock=lambda: now,
            )
            wf.assign_grievance(sup_ctx, gid, GrievanceAssignRequest(officer_membership_id=CI_MEMBERSHIP_ID, expected_version=1), idempotency_key=uuid.uuid4())
            wf.start_work(off1_ctx, gid, GrievanceStartWorkRequest(expected_version=2), idempotency_key=uuid.uuid4())

        p_res = process_uploaded_image(raw_bytes=_jpg_bytes((15, 200, 15)), declared_mime_type="image/jpeg", original_filename="r.jpg", settings=settings)
        key_r1 = uuid.uuid4()
        storage.inject_failure("upload_object", StorageUnavailableError("transient officer outage"))
        with pytest.raises(EvidenceStorageUnavailableError):
            svc.upload_officer_resolution_evidence(off1_ctx, gid, p_res, expected_version=3, idempotency_key=key_r1)
        svc.upload_officer_resolution_evidence(off1_ctx, gid, p_res, expected_version=3, idempotency_key=uuid.uuid4())
        with pytest.raises(DuplicateEvidenceError):
            svc.upload_officer_resolution_evidence(off1_ctx, gid, p_res, expected_version=3, idempotency_key=key_r1)
    finally:
        rt_engine.dispose()


def test_pg_concurrent_same_key_conflicting_key_dedup_and_quota(phase6_3_pg_db) -> None:
    _, isolated = phase6_3_pg_db
    rt_engine, RtSession, opener = _runtime_session_opener(isolated)
    try:
        settings = Settings(_env_file=None, evidence_enabled=True, evidence_max_citizen_images=1)
        storage = InMemoryEvidenceStorageAdapter()
        now = datetime(2026, 7, 1, 11, 0, tzinfo=UTC)
        citizen_ctx, _, _, _ = _make_ctxs()

        def _new_grv(title: str) -> uuid.UUID:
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
                        title=title,
                        description="Concurrent PG17 evidence isolation test case.",
                        original_language=PreferredLanguage.ENGLISH,
                        category_id="C001",
                        taluka_name="Hadgaon",
                    ),
                    idempotency_key=uuid.uuid4(),
                )
                return created.grievance_id

        p1 = process_uploaded_image(raw_bytes=_jpg_bytes((11, 22, 33)), declared_mime_type="image/jpeg", original_filename="c1.jpg", settings=settings)
        p2 = process_uploaded_image(raw_bytes=_jpg_bytes((44, 55, 66)), declared_mime_type="image/jpeg", original_filename="c2.jpg", settings=settings)

        # 1. Concurrent quota=1 race
        gid_q = _new_grv("Concurrent quota race case")
        b1 = threading.Barrier(2)

        def _q_worker(proc):
            svc = EvidenceService(opener, storage=storage, settings=settings, clock=lambda: now)
            b1.wait(timeout=10)
            return svc.upload_citizen_attachment(citizen_ctx, gid_q, proc, idempotency_key=uuid.uuid4())

        with ThreadPoolExecutor(max_workers=2) as pool:
            futs = [pool.submit(_q_worker, p1), pool.submit(_q_worker, p2)]
            outs = []
            for f in futs:
                try:
                    outs.append(f.result())
                except Exception as exc:
                    outs.append(exc)
        assert sum(1 for o in outs if not isinstance(o, Exception)) == 1
        assert sum(1 for o in outs if isinstance(o, EvidenceQuotaExceededError)) == 1

        # 2. Concurrent same Idempotency-Key + same image: 1 wins active lease, 1 gets IdempotencyConflictError
        gid_s = _new_grv("Concurrent same key lease case")
        entered = threading.Event()
        release = threading.Event()
        paused_storage = _PauseOnUploadStorage(entered=entered, release=release)
        shared_key = uuid.uuid4()

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(
                lambda: EvidenceService(opener, storage=paused_storage, settings=settings, clock=lambda: now).upload_citizen_attachment(
                    citizen_ctx, gid_s, p1, idempotency_key=shared_key
                )
            )
            assert entered.wait(timeout=10)
            with pytest.raises(IdempotencyConflictError):
                EvidenceService(opener, storage=paused_storage, settings=settings, clock=lambda: now).upload_citizen_attachment(
                    citizen_ctx, gid_s, p1, idempotency_key=shared_key
                )
            release.set()
            res1 = f1.result()
            assert res1.attachment.upload_status == AttachmentUploadStatus.LINKED

        # 3. Concurrent same Idempotency-Key + different image -> conflict
        with pytest.raises(IdempotencyConflictError):
            EvidenceService(opener, storage=paused_storage, settings=settings, clock=lambda: now).upload_citizen_attachment(
                citizen_ctx, gid_s, p2, idempotency_key=shared_key
            )

        # 4. Concurrent duplicate image with different keys (quota=3)
        s_dup = Settings(_env_file=None, evidence_enabled=True, evidence_max_citizen_images=3)
        gid_d = _new_grv("Concurrent dedup race case")
        b2 = threading.Barrier(2)

        def _d_worker():
            svc = EvidenceService(opener, storage=storage, settings=s_dup, clock=lambda: now)
            b2.wait(timeout=10)
            return svc.upload_citizen_attachment(citizen_ctx, gid_d, p1, idempotency_key=uuid.uuid4())

        with ThreadPoolExecutor(max_workers=2) as pool:
            futs = [pool.submit(_d_worker), pool.submit(_d_worker)]
            outs = []
            for f in futs:
                try:
                    outs.append(f.result())
                except Exception as exc:
                    outs.append(exc)
        assert sum(1 for o in outs if not isinstance(o, Exception)) == 1
        assert sum(1 for o in outs if isinstance(o, DuplicateEvidenceError)) == 1
    finally:
        rt_engine.dispose()


def test_pg_concurrent_stale_worker_cleanup_and_delete_races(phase6_3_pg_db) -> None:
    _, isolated = phase6_3_pg_db
    rt_engine, RtSession, opener = _runtime_session_opener(isolated)
    try:
        settings = Settings(
            _env_file=None,
            evidence_enabled=True,
            evidence_processing_lease_seconds=120,
            evidence_pending_ttl_seconds=60,
        )
        now = datetime(2026, 7, 1, 12, 0, tzinfo=UTC)
        citizen_ctx, _, _, _ = _make_ctxs()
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
                    title="Stale lease and delete race test",
                    description="Verifies active leases block cleanup/delete and expired leases allow takeover.",
                    original_language=PreferredLanguage.ENGLISH,
                    category_id="C001",
                    taluka_name="Hadgaon",
                ),
                idempotency_key=uuid.uuid4(),
            )
            gid = created.grievance_id

        entered = threading.Event()
        release = threading.Event()
        paused_storage = _PauseOnUploadStorage(entered=entered, release=release)
        p1 = process_uploaded_image(raw_bytes=_jpg_bytes((50, 60, 70)), declared_mime_type="image/jpeg", original_filename="lease.jpg", settings=settings)
        key = uuid.uuid4()

        with ThreadPoolExecutor(max_workers=1) as pool:
            fut = pool.submit(
                lambda: EvidenceService(opener, storage=paused_storage, settings=settings, clock=lambda: now).upload_citizen_attachment(
                    citizen_ctx, gid, p1, idempotency_key=key
                )
            )
            try:
                assert entered.wait(timeout=10)

                with isolated.engine.connect() as conn:
                    att_id = conn.execute(
                        text("SELECT id FROM app.grievance_attachments WHERE grievance_id = :gid"),
                        {"gid": gid},
                    ).scalar_one()

                # At now + 90s: pending_expires_at (60s) has genuinely elapsed, while lease (120s) is STILL ACTIVE
                mid_time = now + timedelta(seconds=90)
                mid_svc = EvidenceService(opener, storage=paused_storage, settings=settings, clock=lambda: mid_time)
                dry = mid_svc.cleanup_expired_and_failed(confirm_delete=False)
                assert dry["candidates_found"] == 0
                assert dry["skipped_active"] >= 1
                with pytest.raises(IdempotencyConflictError):
                    mid_svc.delete_attachment(citizen_ctx, att_id)
                with pytest.raises(IdempotencyConflictError):
                    mid_svc.upload_citizen_attachment(citizen_ctx, gid, p1, idempotency_key=key)

                # Advance deterministic clock beyond processing lease (no illegal DB timestamp mutation!)
                takeover_time = now + timedelta(seconds=settings.evidence_processing_lease_seconds + 1)
                takeover = EvidenceService(opener, storage=paused_storage, settings=settings, clock=lambda: takeover_time).upload_citizen_attachment(
                    citizen_ctx, gid, p1, idempotency_key=key
                )
                assert takeover.attachment.upload_status == AttachmentUploadStatus.LINKED
            finally:
                release.set()

            w1_out = fut.result(timeout=10)
            assert w1_out.idempotent_replay is True

            # Verify storage objects, SHA-256 digests, and exactly-once completion/linkage audits
            with isolated.engine.connect() as conn:
                row = conn.execute(
                    text("SELECT storage_object_key, thumbnail_object_key, upload_status, content_sha256, thumbnail_sha256 FROM app.grievance_attachments WHERE id = :aid"),
                    {"aid": att_id},
                ).first()
                assert row is not None and row[2] == "LINKED"
                img_bytes = paused_storage.download_object(bucket="grievance-evidence", object_key=row[0])
                thm_bytes = paused_storage.download_object(bucket="grievance-evidence", object_key=row[1])
                import hashlib

                assert hashlib.sha256(img_bytes).hexdigest() == row[3]
                assert hashlib.sha256(thm_bytes).hexdigest() == row[4]

                completed_cnt = int(
                    conn.execute(
                        text("SELECT COUNT(*) FROM app.grievance_attachment_audit WHERE attachment_id = :aid AND event_type = 'UPLOAD_COMPLETED'"),
                        {"aid": att_id},
                    ).scalar_one()
                )
                linked_cnt = int(
                    conn.execute(
                        text("SELECT COUNT(*) FROM app.grievance_attachment_audit WHERE attachment_id = :aid AND event_type = 'EVIDENCE_LINKED'"),
                        {"aid": att_id},
                    ).scalar_one()
                )
                assert completed_cnt == 1
                assert linked_cnt == 1
    finally:
        rt_engine.dispose()


def test_pg_inflight_reassignment_deactivation_and_workflow_advancement(phase6_3_pg_db) -> None:
    _, isolated = phase6_3_pg_db
    rt_engine, RtSession, opener = _runtime_session_opener(isolated)
    try:
        off2_id = uuid.uuid4()
        off2_mem = _seed_user_membership(
            isolated,
            user_id=off2_id,
            email="off2-inflight@example.invalid",
            display_name="Officer Two Inflight",
        )
        assert off2_mem is not None
        settings = Settings(_env_file=None, evidence_enabled=True)
        now = datetime(2026, 7, 1, 13, 0, tzinfo=UTC)
        citizen_ctx, sup_ctx, off1_ctx, _ = _make_ctxs(off2_id=off2_id)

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
                    title="Inflight reassignment test case",
                    description="Verifies reassignment during paused officer upload blocks finalization and cleans objects.",
                    original_language=PreferredLanguage.ENGLISH,
                    category_id="C001",
                    taluka_name="Hadgaon",
                ),
                idempotency_key=uuid.uuid4(),
            )
            gid = created.grievance_id

            wf = GrievanceWorkflowService(
                GrievanceWorkflowRepository(s),
                GrievanceRepository(s),
                CategoryRepository(s),
                DepartmentRepository(s),
                clock=lambda: now,
            )
            wf.assign_grievance(sup_ctx, gid, GrievanceAssignRequest(officer_membership_id=CI_MEMBERSHIP_ID, expected_version=1), idempotency_key=uuid.uuid4())
            wf.start_work(off1_ctx, gid, GrievanceStartWorkRequest(expected_version=2), idempotency_key=uuid.uuid4())

        entered = threading.Event()
        release = threading.Event()
        paused_storage = _PauseOnUploadStorage(entered=entered, release=release)
        p_res = process_uploaded_image(raw_bytes=_jpg_bytes((20, 180, 90)), declared_mime_type="image/jpeg", original_filename="inflight.jpg", settings=settings)

        with ThreadPoolExecutor(max_workers=1) as pool:
            fut = pool.submit(
                lambda: EvidenceService(opener, storage=paused_storage, settings=settings, clock=lambda: now).upload_officer_resolution_evidence(
                    off1_ctx, gid, p_res, expected_version=3, idempotency_key=uuid.uuid4()
                )
            )
            assert entered.wait(timeout=10)

            # Reassign case to officer 2 while officer 1 upload is paused outside DB locks
            with RtSession() as s:
                wf = GrievanceWorkflowService(
                    GrievanceWorkflowRepository(s),
                    GrievanceRepository(s),
                    CategoryRepository(s),
                    DepartmentRepository(s),
                    clock=lambda: now,
                )
                wf.reassign_grievance(
                    sup_ctx,
                    gid,
                    GrievanceReassignRequest(
                        officer_membership_id=off2_mem,
                        expected_version=3,
                        reason="Reassigned while evidence upload in flight.",
                    ),
                    idempotency_key=uuid.uuid4(),
                )

            release.set()
            with pytest.raises(EvidenceForbiddenError):
                fut.result()

        with isolated.engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT upload_status, storage_object_key, thumbnail_object_key, processing_lease_expires_at "
                    "FROM app.grievance_attachments WHERE grievance_id = :gid"
                ),
                {"gid": gid},
            ).first()
            assert row is not None and row[0] == "DELETED" and row[3] is None
            assert not paused_storage.object_exists(bucket="grievance-evidence", object_key=row[1])
            assert not paused_storage.object_exists(bucket="grievance-evidence", object_key=row[2])
    finally:
        rt_engine.dispose()


def test_pg_inflight_citizen_deactivation(phase6_3_pg_db) -> None:
    _, isolated = phase6_3_pg_db
    rt_engine, RtSession, opener = _runtime_session_opener(isolated)
    try:
        cit_id = uuid.uuid4()
        _seed_user_membership(
            isolated,
            user_id=cit_id,
            email="cit-deact@example.invalid",
            display_name="Citizen Deactivate Inflight",
            platform_role="CITIZEN",
            department_id=None,
            department_role=None,
        )

        # FIX-01 pre-submission assertions verifying complete trigger-provisioned citizen fixture
        with isolated.engine.connect() as conn:
            prof = conn.execute(
                text(
                    "SELECT p.platform_role, p.is_active, p.display_name, p.preferred_language, p.taluka_name, "
                    "       EXISTS (SELECT 1 FROM app.talukas t WHERE t.name = p.taluka_name) AS taluka_valid, "
                    "       (SELECT COUNT(*) FROM app.department_memberships m WHERE m.user_id = p.id) AS mem_cnt "
                    "FROM app.profiles p WHERE p.id = :uid"
                ),
                {"uid": cit_id},
            ).first()
            assert prof is not None
            assert prof[0] == "CITIZEN"
            assert prof[1] is True
            assert isinstance(prof[2], str) and len(prof[2].strip()) > 0
            assert prof[3] == "en"
            assert prof[4] == "Hadgaon"
            assert prof[5] is True
            assert int(prof[6]) == 0

        cit_ctx = AuthenticatedUserContext(
            user_id=cit_id,
            platform_role=PlatformRole.CITIZEN,
            is_active=True,
            preferred_language=PreferredLanguage.ENGLISH,
            department_memberships=(),
        )
        settings = Settings(_env_file=None, evidence_enabled=True)
        now = datetime(2026, 7, 1, 13, 15, tzinfo=UTC)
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
                cit_ctx,
                GrievanceCreateRequest(
                    title="Citizen deactivation inflight test",
                    description="Verifies deactivating citizen mid-upload blocks finalization and cleans objects.",
                    original_language=PreferredLanguage.ENGLISH,
                    category_id="C001",
                    taluka_name="Hadgaon",
                ),
                idempotency_key=uuid.uuid4(),
            )
            gid = created.grievance_id

        entered = threading.Event()
        release = threading.Event()
        paused_storage = _PauseOnUploadStorage(entered=entered, release=release)
        p_img = process_uploaded_image(raw_bytes=_jpg_bytes((150, 40, 90)), declared_mime_type="image/jpeg", original_filename="citdeact.jpg", settings=settings)

        with ThreadPoolExecutor(max_workers=1) as pool:
            fut = pool.submit(
                lambda: EvidenceService(opener, storage=paused_storage, settings=settings, clock=lambda: now).upload_citizen_attachment(
                    cit_ctx, gid, p_img, idempotency_key=uuid.uuid4()
                )
            )
            try:
                assert entered.wait(timeout=10)
                with isolated.engine.begin() as conn:
                    conn.execute(text("UPDATE app.profiles SET is_active = false WHERE id = :uid"), {"uid": cit_id})
            finally:
                release.set()

            with pytest.raises(EvidenceForbiddenError):
                fut.result(timeout=10)

        with isolated.engine.connect() as conn:
            row = conn.execute(
                text("SELECT upload_status, storage_object_key, thumbnail_object_key, processing_lease_expires_at FROM app.grievance_attachments WHERE grievance_id = :gid"),
                {"gid": gid},
            ).first()
            assert row is not None and row[0] == "DELETED" and row[3] is None
            assert not paused_storage.object_exists(bucket="grievance-evidence", object_key=row[1])
            assert not paused_storage.object_exists(bucket="grievance-evidence", object_key=row[2])
            aud_cnt = int(
                conn.execute(
                    text("SELECT COUNT(*) FROM app.grievance_attachment_audit WHERE grievance_id = :gid AND event_type = 'UPLOAD_FAILED'"),
                    {"gid": gid},
                ).scalar_one()
            )
            assert aud_cnt == 1
    finally:
        rt_engine.dispose()


def test_pg_inflight_officer_deactivation(phase6_3_pg_db) -> None:
    _, isolated = phase6_3_pg_db
    rt_engine, RtSession, opener = _runtime_session_opener(isolated)
    try:
        off_id = uuid.uuid4()
        off_mem = _seed_user_membership(
            isolated,
            user_id=off_id,
            email="off-deact@example.invalid",
            display_name="Officer Deactivate Inflight",
        )
        assert off_mem is not None
        citizen_ctx, sup_ctx, _, off_ctx = _make_ctxs(off2_id=off_id)
        assert off_ctx is not None
        settings = Settings(_env_file=None, evidence_enabled=True)
        now = datetime(2026, 7, 1, 13, 25, tzinfo=UTC)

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
                    title="Officer deactivation inflight test",
                    description="Verifies deactivating officer membership then profile mid-upload blocks finalization.",
                    original_language=PreferredLanguage.ENGLISH,
                    category_id="C001",
                    taluka_name="Hadgaon",
                ),
                idempotency_key=uuid.uuid4(),
            )
            gid = created.grievance_id
            wf = GrievanceWorkflowService(
                GrievanceWorkflowRepository(s),
                GrievanceRepository(s),
                CategoryRepository(s),
                DepartmentRepository(s),
                clock=lambda: now,
            )
            wf.assign_grievance(sup_ctx, gid, GrievanceAssignRequest(officer_membership_id=off_mem, expected_version=1), idempotency_key=uuid.uuid4())
            wf.start_work(off_ctx, gid, GrievanceStartWorkRequest(expected_version=2), idempotency_key=uuid.uuid4())

        entered = threading.Event()
        release = threading.Event()
        paused_storage = _PauseOnUploadStorage(entered=entered, release=release)
        p_res = process_uploaded_image(raw_bytes=_jpg_bytes((80, 140, 210)), declared_mime_type="image/jpeg", original_filename="offdeact.jpg", settings=settings)

        with ThreadPoolExecutor(max_workers=1) as pool:
            fut = pool.submit(
                lambda: EvidenceService(opener, storage=paused_storage, settings=settings, clock=lambda: now).upload_officer_resolution_evidence(
                    off_ctx, gid, p_res, expected_version=3, idempotency_key=uuid.uuid4()
                )
            )
            try:
                assert entered.wait(timeout=10)
                # Respect identity migration protections: deactivate membership first, then profile
                with isolated.engine.begin() as conn:
                    conn.execute(text("UPDATE app.department_memberships SET is_active = false WHERE id = :mid"), {"mid": off_mem})
                    conn.execute(text("UPDATE app.profiles SET is_active = false WHERE id = :uid"), {"uid": off_id})
            finally:
                release.set()

            with pytest.raises(EvidenceForbiddenError):
                fut.result(timeout=10)

        with isolated.engine.connect() as conn:
            row = conn.execute(
                text("SELECT upload_status, storage_object_key, thumbnail_object_key, processing_lease_expires_at FROM app.grievance_attachments WHERE grievance_id = :gid"),
                {"gid": gid},
            ).first()
            assert row is not None and row[0] == "DELETED" and row[3] is None
            assert not paused_storage.object_exists(bucket="grievance-evidence", object_key=row[1])
            assert not paused_storage.object_exists(bucket="grievance-evidence", object_key=row[2])
    finally:
        rt_engine.dispose()


def test_pg_inflight_workflow_advancement(phase6_3_pg_db) -> None:
    _, isolated = phase6_3_pg_db
    rt_engine, RtSession, opener = _runtime_session_opener(isolated)
    try:
        citizen_ctx, sup_ctx, off1_ctx, _ = _make_ctxs()
        settings = Settings(_env_file=None, evidence_enabled=True)
        now = datetime(2026, 7, 1, 13, 35, tzinfo=UTC)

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
                    title="Workflow advancement inflight test",
                    description="Verifies resolving a grievance mid-upload blocks CITIZEN_ADDITIONAL finalization.",
                    original_language=PreferredLanguage.ENGLISH,
                    category_id="C001",
                    taluka_name="Hadgaon",
                ),
                idempotency_key=uuid.uuid4(),
            )
            gid = created.grievance_id
            wf = GrievanceWorkflowService(
                GrievanceWorkflowRepository(s),
                GrievanceRepository(s),
                CategoryRepository(s),
                DepartmentRepository(s),
                clock=lambda: now,
            )
            wf.assign_grievance(sup_ctx, gid, GrievanceAssignRequest(officer_membership_id=CI_MEMBERSHIP_ID, expected_version=1), idempotency_key=uuid.uuid4())
            wf.start_work(off1_ctx, gid, GrievanceStartWorkRequest(expected_version=2), idempotency_key=uuid.uuid4())

        entered = threading.Event()
        release = threading.Event()
        paused_storage = _PauseOnUploadStorage(entered=entered, release=release)
        p_add = process_uploaded_image(raw_bytes=_jpg_bytes((190, 120, 40)), declared_mime_type="image/jpeg", original_filename="adv.jpg", settings=settings)

        with ThreadPoolExecutor(max_workers=1) as pool:
            fut = pool.submit(
                lambda: EvidenceService(opener, storage=paused_storage, settings=settings, clock=lambda: now).upload_citizen_attachment(
                    citizen_ctx, gid, p_add, idempotency_key=uuid.uuid4()
                )
            )
            try:
                assert entered.wait(timeout=10)
                with RtSession() as s:
                    wf = GrievanceWorkflowService(
                        GrievanceWorkflowRepository(s),
                        GrievanceRepository(s),
                        CategoryRepository(s),
                        DepartmentRepository(s),
                        clock=lambda: now,
                    )
                    wf.resolve_grievance(
                        off1_ctx,
                        gid,
                        GrievanceResolveRequest(
                            expected_version=3,
                            public_resolution_summary="Resolved while additional citizen photo was uploading.",
                        ),
                        idempotency_key=uuid.uuid4(),
                    )
            finally:
                release.set()

            with pytest.raises(EvidenceForbiddenError):
                fut.result(timeout=10)

        with isolated.engine.connect() as conn:
            row = conn.execute(
                text("SELECT upload_status, storage_object_key, thumbnail_object_key, processing_lease_expires_at FROM app.grievance_attachments WHERE grievance_id = :gid"),
                {"gid": gid},
            ).first()
            assert row is not None and row[0] == "DELETED" and row[3] is None
            assert not paused_storage.object_exists(bucket="grievance-evidence", object_key=row[1])
            assert not paused_storage.object_exists(bucket="grievance-evidence", object_key=row[2])
    finally:
        rt_engine.dispose()


def test_pg_stale_worker_failure_after_successful_takeover(phase6_3_pg_db) -> None:
    _, isolated = phase6_3_pg_db
    rt_engine, RtSession, opener = _runtime_session_opener(isolated)
    try:
        citizen_ctx, _, _, _ = _make_ctxs()
        settings = Settings(_env_file=None, evidence_enabled=True, evidence_processing_lease_seconds=120)
        now = datetime(2026, 7, 1, 13, 45, tzinfo=UTC)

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
                    title="Stale worker failure after takeover test",
                    description="Worker A writes full image then fails thumbnail after Worker B takes over and finalizes.",
                    original_language=PreferredLanguage.ENGLISH,
                    category_id="C001",
                    taluka_name="Hadgaon",
                ),
                idempotency_key=uuid.uuid4(),
            )
            gid = created.grievance_id

        entered_thumb = threading.Event()
        release_thumb = threading.Event()

        class _PauseAndFailFirstThumbStorage(InMemoryEvidenceStorageAdapter):
            def __init__(self) -> None:
                super().__init__()
                self._paused = False
                self._g = threading.Lock()
                self.delete_calls: list[str] = []

            def upload_object(self, *, bucket, object_key, content, content_type, upsert=False):
                if object_key.endswith("thumbnail.webp"):
                    do_pause = False
                    with self._g:
                        if not self._paused:
                            self._paused = True
                            do_pause = True
                    if do_pause:
                        entered_thumb.set()
                        if not release_thumb.wait(timeout=15):
                            raise RuntimeError("Paused thumbnail event timed out")
                        raise StorageUnavailableError("stale worker A thumbnail upload failed")
                return super().upload_object(bucket=bucket, object_key=object_key, content=content, content_type=content_type, upsert=upsert)

            def delete_object(self, *, bucket, object_key):
                self.delete_calls.append(object_key)
                return super().delete_object(bucket=bucket, object_key=object_key)

        storage = _PauseAndFailFirstThumbStorage()
        p1 = process_uploaded_image(raw_bytes=_jpg_bytes((22, 111, 222)), declared_mime_type="image/jpeg", original_filename="stale.jpg", settings=settings)
        key = uuid.uuid4()

        with ThreadPoolExecutor(max_workers=1) as pool:
            fut_a = pool.submit(
                lambda: EvidenceService(opener, storage=storage, settings=settings, clock=lambda: now).upload_citizen_attachment(
                    citizen_ctx, gid, p1, idempotency_key=key
                )
            )
            try:
                assert entered_thumb.wait(timeout=10)
                # Lease expires -> Worker B takes over, reuses matching full image via SHA-256, uploads thumb, finalizes LINKED
                t_b = now + timedelta(seconds=settings.evidence_processing_lease_seconds + 1)
                res_b = EvidenceService(opener, storage=storage, settings=settings, clock=lambda: t_b).upload_citizen_attachment(
                    citizen_ctx, gid, p1, idempotency_key=key
                )
                assert res_b.attachment.upload_status == AttachmentUploadStatus.LINKED
            finally:
                release_thumb.set()

            with pytest.raises(EvidenceStorageUnavailableError):
                fut_a.result(timeout=10)

        assert storage.delete_calls == []
        with isolated.engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT id, upload_status, storage_object_written, thumbnail_object_written, "
                    "storage_object_key, thumbnail_object_key, content_sha256, thumbnail_sha256 "
                    "FROM app.grievance_attachments WHERE grievance_id = :gid"
                ),
                {"gid": gid},
            ).first()
            assert row is not None
            assert row[1] == "LINKED" and row[2] is True and row[3] is True
            import hashlib

            assert hashlib.sha256(storage.download_object(bucket="grievance-evidence", object_key=row[4])).hexdigest() == row[6]
            assert hashlib.sha256(storage.download_object(bucket="grievance-evidence", object_key=row[5])).hexdigest() == row[7]
            comp_cnt = int(conn.execute(text("SELECT COUNT(*) FROM app.grievance_attachment_audit WHERE attachment_id = :aid AND event_type = 'UPLOAD_COMPLETED'"), {"aid": row[0]}).scalar_one())
            link_cnt = int(conn.execute(text("SELECT COUNT(*) FROM app.grievance_attachment_audit WHERE attachment_id = :aid AND event_type = 'EVIDENCE_LINKED'"), {"aid": row[0]}).scalar_one())
            fail_cnt = int(conn.execute(text("SELECT COUNT(*) FROM app.grievance_attachment_audit WHERE attachment_id = :aid AND event_type = 'UPLOAD_FAILED'"), {"aid": row[0]}).scalar_one())
            assert comp_cnt == 1 and link_cnt == 1 and fail_cnt == 0
    finally:
        rt_engine.dispose()


def test_pg_cleanup_preserves_quarantined_evidence(phase6_3_pg_db) -> None:
    _, isolated = phase6_3_pg_db
    rt_engine, RtSession, opener = _runtime_session_opener(isolated)
    try:
        citizen_ctx, _, _, _ = _make_ctxs()
        settings = Settings(_env_file=None, evidence_enabled=True, evidence_pending_ttl_seconds=60)
        now = datetime(2026, 7, 1, 13, 50, tzinfo=UTC)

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
                    title="Quarantined integrity mismatch cleanup test",
                    description="Verifies automatic cleanup preserves quarantined mismatched evidence objects.",
                    original_language=PreferredLanguage.ENGLISH,
                    category_id="C001",
                    taluka_name="Hadgaon",
                ),
                idempotency_key=uuid.uuid4(),
            )
            gid = created.grievance_id

        from backend.app.storage.exceptions import StorageConflictError

        class _CorruptConflictStorage(InMemoryEvidenceStorageAdapter):
            def upload_object(self, *, bucket, object_key, content, content_type, upsert=False):
                self._objects[(bucket, object_key)] = (b"C" * len(content), content_type, "etag")
                raise StorageConflictError("conflict corrupt")

        storage = _CorruptConflictStorage()
        p1 = process_uploaded_image(raw_bytes=_jpg_bytes((12, 34, 56)), declared_mime_type="image/jpeg", original_filename="q.jpg", settings=settings)
        key = uuid.uuid4()
        svc = EvidenceService(opener, storage=storage, settings=settings, clock=lambda: now)
        with pytest.raises(EvidenceStorageUnavailableError):
            svc.upload_citizen_attachment(citizen_ctx, gid, p1, idempotency_key=key)

        with isolated.engine.connect() as conn:
            row = conn.execute(
                text("SELECT id, upload_status, failure_code, storage_object_key FROM app.grievance_attachments WHERE grievance_id = :gid"),
                {"gid": gid},
            ).first()
            assert row is not None and row[1] == "FAILED" and row[2] == "STORAGE_OBJECT_INTEGRITY_MISMATCH"
            att_id, img_key = row[0], row[3]

        later = EvidenceService(opener, storage=storage, settings=settings, clock=lambda: now + timedelta(seconds=600))
        dry = later.cleanup_expired_and_failed(confirm_delete=False)
        assert dry["candidates_found"] == 0 and dry["quarantined_skipped"] >= 1
        run = later.cleanup_expired_and_failed(confirm_delete=True)
        assert run["candidates_found"] == 0 and run["deleted_count"] == 0 and run["quarantined_skipped"] >= 1
        assert storage.object_exists(bucket="grievance-evidence", object_key=img_key)

        # Retry and delete cannot clear quarantine
        with pytest.raises(EvidenceStorageUnavailableError):
            later.upload_citizen_attachment(citizen_ctx, gid, p1, idempotency_key=key)
        with pytest.raises(EvidenceForbiddenError):
            later.delete_attachment(citizen_ctx, att_id)
    finally:
        rt_engine.dispose()


def test_pg_ambiguous_storage_timeout_reconciliation(phase6_3_pg_db) -> None:
    _, isolated = phase6_3_pg_db
    rt_engine, RtSession, opener = _runtime_session_opener(isolated)
    try:
        citizen_ctx, _, _, _ = _make_ctxs()
        settings = Settings(_env_file=None, evidence_enabled=True, evidence_pending_ttl_seconds=60)
        now = datetime(2026, 7, 1, 13, 55, tzinfo=UTC)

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
                    title="Ambiguous storage timeout reconciliation test",
                    description="Storage accepts image then client times out leaving written=false.",
                    original_language=PreferredLanguage.ENGLISH,
                    category_id="C001",
                    taluka_name="Hadgaon",
                ),
                idempotency_key=uuid.uuid4(),
            )
            gid = created.grievance_id

        class _WriteThenTimeoutStorage(InMemoryEvidenceStorageAdapter):
            def __init__(self) -> None:
                super().__init__()
                self.timeout_on_img = False
                self.timeout_count = 0

            def upload_object(self, *, bucket, object_key, content, content_type, upsert=False):
                result = super().upload_object(
                    bucket=bucket,
                    object_key=object_key,
                    content=content,
                    content_type=content_type,
                    upsert=upsert,
                )
                if self.timeout_on_img and object_key.endswith("image.webp"):
                    self.timeout_on_img = False
                    self.timeout_count += 1
                    raise StorageUnavailableError("Client timeout after storage accepted upload")
                return result

        storage = _WriteThenTimeoutStorage()
        svc = EvidenceService(opener, storage=storage, settings=settings, clock=lambda: now)
        p_timeout = process_uploaded_image(raw_bytes=_jpg_bytes((77, 88, 99)), declared_mime_type="image/jpeg", original_filename="to.jpg", settings=settings)
        p_ok = process_uploaded_image(raw_bytes=_jpg_bytes((11, 200, 33)), declared_mime_type="image/jpeg", original_filename="ok.jpg", settings=settings)

        # 1. Baseline upload succeeds with timeout injection disabled
        linked_res = svc.upload_citizen_attachment(citizen_ctx, gid, p_ok, idempotency_key=uuid.uuid4())
        assert linked_res.attachment.upload_status == AttachmentUploadStatus.LINKED
        assert storage.timeout_count == 0

        with isolated.engine.connect() as conn:
            base_row = conn.execute(
                text(
                    "SELECT storage_object_key, thumbnail_object_key, content_sha256, thumbnail_sha256 "
                    "FROM app.grievance_attachments WHERE id = :aid"
                ),
                {"aid": linked_res.attachment.attachment_id},
            ).first()
            assert base_row is not None
            linked_img_key, linked_thm_key, linked_img_sha, linked_thm_sha = base_row

        # 2. Enable one-shot timeout injection for the second image
        storage.timeout_on_img = True
        with pytest.raises(EvidenceStorageUnavailableError):
            svc.upload_citizen_attachment(citizen_ctx, gid, p_timeout, idempotency_key=uuid.uuid4())
        assert storage.timeout_count == 1

        with isolated.engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT id, upload_status, storage_object_written, storage_object_key "
                    "FROM app.grievance_attachments WHERE grievance_id = :gid AND upload_status = 'FAILED'"
                ),
                {"gid": gid},
            ).first()
            assert row is not None and row[2] is False
            failed_id, failed_key = row[0], row[3]
            assert storage.object_exists(bucket="grievance-evidence", object_key=failed_key)

        later = EvidenceService(opener, storage=storage, settings=settings, clock=lambda: now + timedelta(seconds=300))
        cleaned = later.cleanup_expired_and_failed(confirm_delete=True)
        assert cleaned["deleted_count"] == 1 and cleaned["storage_errors"] == 0
        assert not storage.object_exists(bucket="grievance-evidence", object_key=failed_key)

        import hashlib

        assert hashlib.sha256(storage.download_object(bucket="grievance-evidence", object_key=linked_img_key)).hexdigest() == linked_img_sha
        assert hashlib.sha256(storage.download_object(bucket="grievance-evidence", object_key=linked_thm_key)).hexdigest() == linked_thm_sha

        with isolated.engine.connect() as conn:
            st_failed = conn.execute(text("SELECT upload_status FROM app.grievance_attachments WHERE id = :aid"), {"aid": failed_id}).scalar_one()
            st_linked = conn.execute(text("SELECT upload_status FROM app.grievance_attachments WHERE id = :aid"), {"aid": linked_res.attachment.attachment_id}).scalar_one()
            aud_clean = int(conn.execute(text("SELECT COUNT(*) FROM app.grievance_attachment_audit WHERE attachment_id = :aid AND event_type = 'CLEANUP_COMPLETED'"), {"aid": failed_id}).scalar_one())
            assert st_failed == "DELETED"
            assert st_linked == "LINKED"
            assert aud_clean == 1
    finally:
        rt_engine.dispose()


def test_pg_delayed_stale_cleanup_cannot_destroy_replacement_evidence(phase6_3_pg_db) -> None:
    """FIX-04: Delayed HTTP DELETE initiated before lease expiry completing afterward cannot delete replacement evidence."""
    import hashlib

    _, isolated = phase6_3_pg_db
    rt_engine, RtSession, opener = _runtime_session_opener(isolated)
    try:
        off2_id = uuid.uuid4()
        off2_mem = _seed_user_membership(
            isolated,
            user_id=off2_id,
            email="off2-delayed-del@example.invalid",
            display_name="Officer Two Delayed Delete",
        )
        assert off2_mem is not None
        citizen_ctx, sup_ctx, off1_ctx, off2_ctx = _make_ctxs(off2_id=off2_id)
        assert off2_ctx is not None
        settings = Settings(_env_file=None, evidence_enabled=True, evidence_processing_lease_seconds=120)
        now = datetime(2026, 7, 1, 13, 58, tzinfo=UTC)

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
                    title="Delayed stale cleanup vs replacement evidence",
                    description="Verifies stalled HTTP DELETE past lease expiry never deletes replacement evidence.",
                    original_language=PreferredLanguage.ENGLISH,
                    category_id="C001",
                    taluka_name="Hadgaon",
                ),
                idempotency_key=uuid.uuid4(),
            )
            gid = created.grievance_id
            wf = GrievanceWorkflowService(
                GrievanceWorkflowRepository(s),
                GrievanceRepository(s),
                CategoryRepository(s),
                DepartmentRepository(s),
                clock=lambda: now,
            )
            wf.assign_grievance(sup_ctx, gid, GrievanceAssignRequest(officer_membership_id=CI_MEMBERSHIP_ID, expected_version=1), idempotency_key=uuid.uuid4())
            wf.start_work(off1_ctx, gid, GrievanceStartWorkRequest(expected_version=2), idempotency_key=uuid.uuid4())

        upload_entered = threading.Event()
        upload_release = threading.Event()
        delete_entered = threading.Event()
        delete_release = threading.Event()

        class _PauseUploadThenPauseDeleteStorage(InMemoryEvidenceStorageAdapter):
            def __init__(self) -> None:
                super().__init__()
                self._up_paused = False
                self._del_paused = False
                self._g = threading.Lock()

            def upload_object(self, *, bucket, object_key, content, content_type, upsert=False):
                do_pause = False
                with self._g:
                    if not self._up_paused and object_key.endswith("image.webp"):
                        self._up_paused = True
                        do_pause = True
                res = super().upload_object(bucket=bucket, object_key=object_key, content=content, content_type=content_type, upsert=upsert)
                if do_pause:
                    upload_entered.set()
                    if not upload_release.wait(timeout=15):
                        raise RuntimeError("Upload pause timed out")
                return res

            def delete_object(self, *, bucket, object_key):
                do_pause = False
                with self._g:
                    if not self._del_paused and object_key.endswith("image.webp"):
                        self._del_paused = True
                        do_pause = True
                if do_pause:
                    delete_entered.set()
                    if not delete_release.wait(timeout=15):
                        raise RuntimeError("Delete pause timed out")
                return super().delete_object(bucket=bucket, object_key=object_key)

        storage = _PauseUploadThenPauseDeleteStorage()
        p_img = process_uploaded_image(raw_bytes=_jpg_bytes((99, 155, 211)), declared_mime_type="image/jpeg", original_filename="rep.jpg", settings=settings)
        key_a = uuid.uuid4()

        # Worker A starts officer upload -> reassign mid-upload -> Worker A enters compensation DELETE_PENDING & pauses in delete_object
        with ThreadPoolExecutor(max_workers=1) as pool:
            fut_a = pool.submit(
                lambda: EvidenceService(opener, storage=storage, settings=settings, clock=lambda: now).upload_officer_resolution_evidence(
                    off1_ctx, gid, p_img, expected_version=3, idempotency_key=key_a
                )
            )
            try:
                assert upload_entered.wait(timeout=10)
                with RtSession() as s:
                    wf = GrievanceWorkflowService(
                        GrievanceWorkflowRepository(s),
                        GrievanceRepository(s),
                        CategoryRepository(s),
                        DepartmentRepository(s),
                        clock=lambda: now,
                    )
                    wf.reassign_grievance(
                        sup_ctx,
                        gid,
                        GrievanceReassignRequest(
                            officer_membership_id=off2_mem,
                            expected_version=3,
                            reason="Reassigned to trigger Worker A compensation cleanup.",
                        ),
                        idempotency_key=uuid.uuid4(),
                    )
                upload_release.set()

                # Wait until Worker A's compensation DELETE HTTP call is stalled in flight
                assert delete_entered.wait(timeout=10)

                # Advance clock past Worker A's lease expiry while its DELETE is still in flight
                after_lease = now + timedelta(seconds=settings.evidence_processing_lease_seconds + 5)

                # Same-key retry by off1 (or re-use of DELETE_PENDING row) is permanently blocked
                with pytest.raises((IdempotencyConflictError, EvidenceForbiddenError)):
                    EvidenceService(opener, storage=storage, settings=settings, clock=lambda: after_lease).upload_officer_resolution_evidence(
                        off1_ctx, gid, p_img, expected_version=4, idempotency_key=key_a
                    )

                # Replacement upload by off2 with fresh Idempotency-Key gets disjoint keys and finalizes READY
                rep_b = EvidenceService(opener, storage=storage, settings=settings, clock=lambda: after_lease).upload_officer_resolution_evidence(
                    off2_ctx, gid, p_img, expected_version=4, idempotency_key=uuid.uuid4()
                )
                assert rep_b.attachment.upload_status == AttachmentUploadStatus.READY
            finally:
                upload_release.set()
                delete_release.set()

            with pytest.raises(EvidenceForbiddenError):
                fut_a.result(timeout=10)

        # Verify Worker B's replacement attachment + both Storage objects are 100% intact after Worker A's delayed DELETE completes!
        with isolated.engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT id, upload_status, storage_object_key, thumbnail_object_key, content_sha256, thumbnail_sha256, processing_lease_expires_at "
                    "FROM app.grievance_attachments WHERE grievance_id = :gid"
                ),
                {"gid": gid},
            ).all()
            by_id = {r[0]: r for r in rows}
            assert len(by_id) == 2
            b_row = by_id[rep_b.attachment.attachment_id]
            a_row = next(r for aid, r in by_id.items() if aid != rep_b.attachment.attachment_id)
            assert a_row[1] == "DELETED" and a_row[6] is None
            assert b_row[1] == "READY" and b_row[6] is None
            assert a_row[2] != b_row[2] and a_row[3] != b_row[3]
            assert not storage.object_exists(bucket="grievance-evidence", object_key=a_row[2])
            assert not storage.object_exists(bucket="grievance-evidence", object_key=a_row[3])
            assert hashlib.sha256(storage.download_object(bucket="grievance-evidence", object_key=b_row[2])).hexdigest() == b_row[4]
            assert hashlib.sha256(storage.download_object(bucket="grievance-evidence", object_key=b_row[3])).hexdigest() == b_row[5]
            b_comp = int(conn.execute(text("SELECT COUNT(*) FROM app.grievance_attachment_audit WHERE attachment_id = :aid AND event_type = 'UPLOAD_COMPLETED'"), {"aid": b_row[0]}).scalar_one())
            a_fail = int(conn.execute(text("SELECT COUNT(*) FROM app.grievance_attachment_audit WHERE attachment_id = :aid AND event_type = 'UPLOAD_FAILED'"), {"aid": a_row[0]}).scalar_one())
            a_clean = int(conn.execute(text("SELECT COUNT(*) FROM app.grievance_attachment_audit WHERE attachment_id = :aid AND event_type = 'CLEANUP_COMPLETED'"), {"aid": a_row[0]}).scalar_one())
            assert b_comp == 1 and a_fail == 1 and a_clean == 1
    finally:
        rt_engine.dispose()


def test_pg_abandoned_ready_evidence_cleanup_and_role_change(phase6_3_pg_db) -> None:
    _, isolated = phase6_3_pg_db
    rt_engine, RtSession, opener = _runtime_session_opener(isolated)
    try:
        settings = Settings(
            _env_file=None,
            evidence_enabled=True,
            evidence_ready_retention_seconds=300,
        )
        storage = InMemoryEvidenceStorageAdapter()
        now = datetime(2026, 7, 1, 14, 0, tzinfo=UTC)
        citizen_ctx, sup_ctx, off1_ctx, _ = _make_ctxs()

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
                    title="Abandoned READY cleanup and role change",
                    description="Verifies trigger permits cleanup after officer role change.",
                    original_language=PreferredLanguage.ENGLISH,
                    category_id="C001",
                    taluka_name="Hadgaon",
                ),
                idempotency_key=uuid.uuid4(),
            )
            gid = created.grievance_id
            wf = GrievanceWorkflowService(
                GrievanceWorkflowRepository(s),
                GrievanceRepository(s),
                CategoryRepository(s),
                DepartmentRepository(s),
                clock=lambda: now,
            )
            wf.assign_grievance(sup_ctx, gid, GrievanceAssignRequest(officer_membership_id=CI_MEMBERSHIP_ID, expected_version=1), idempotency_key=uuid.uuid4())
            wf.start_work(off1_ctx, gid, GrievanceStartWorkRequest(expected_version=2), idempotency_key=uuid.uuid4())

        svc = EvidenceService(opener, storage=storage, settings=settings, clock=lambda: now)
        p_res = process_uploaded_image(raw_bytes=_jpg_bytes((100, 150, 200)), declared_mime_type="image/jpeg", original_filename="abandoned.jpg", settings=settings)
        up = svc.upload_officer_resolution_evidence(off1_ctx, gid, p_res, expected_version=3, idempotency_key=uuid.uuid4())
        assert up.attachment.upload_status == AttachmentUploadStatus.READY

        # Simulate historical role change from OFFICER -> SUPERVISOR after upload
        with isolated.engine.begin() as conn:
            conn.execute(
                text("UPDATE app.department_memberships SET department_role = 'SUPERVISOR' WHERE id = :mid"),
                {"mid": CI_MEMBERSHIP_ID},
            )

        # Before retention window: not cleaned
        early = svc.cleanup_expired_and_failed(confirm_delete=False)
        assert early["candidates_found"] == 0

        # After retention window: cleanup succeeds cleanly despite role change!
        later = EvidenceService(opener, storage=storage, settings=settings, clock=lambda: now + timedelta(seconds=360))
        done = later.cleanup_expired_and_failed(confirm_delete=True)
        assert done["deleted_count"] == 1
        assert done["storage_errors"] == 0

        with isolated.engine.connect() as conn:
            st = conn.execute(
                text("SELECT upload_status FROM app.grievance_attachments WHERE id = :aid"),
                {"aid": up.attachment.attachment_id},
            ).scalar_one()
            assert st == "DELETED"
    finally:
        rt_engine.dispose()


def test_pg_evidence_privacy_and_authorization_matrix(phase6_3_pg_db) -> None:
    _, isolated = phase6_3_pg_db
    rt_engine, RtSession, opener = _runtime_session_opener(isolated)
    try:
        other_cit_id = uuid.uuid4()
        other_off_id = uuid.uuid4()
        other_dept_sup_id = uuid.uuid4()
        inactive_cit_id = uuid.uuid4()

        _seed_user_membership(isolated, user_id=other_cit_id, email="cit2@example.invalid", display_name="Other Citizen", platform_role="CITIZEN", department_id=None, department_role=None)
        _seed_user_membership(isolated, user_id=other_off_id, email="off-unassigned@example.invalid", display_name="Unassigned Officer", department_id="D001", department_role="OFFICER")
        _seed_user_membership(isolated, user_id=other_dept_sup_id, email="sup-d002@example.invalid", display_name="Other Dept Sup", department_id="D002", department_role="SUPERVISOR")
        _seed_user_membership(isolated, user_id=inactive_cit_id, email="inactive-cit@example.invalid", display_name="Inactive Citizen", platform_role="CITIZEN", department_id=None, department_role=None, is_active=False)

        settings = Settings(_env_file=None, evidence_enabled=True)
        storage = InMemoryEvidenceStorageAdapter()
        now = datetime(2026, 7, 1, 15, 0, tzinfo=UTC)
        citizen_ctx, sup_ctx, off1_ctx, _ = _make_ctxs()
        other_cit_ctx = AuthenticatedUserContext(user_id=other_cit_id, platform_role=PlatformRole.CITIZEN, is_active=True, preferred_language=PreferredLanguage.ENGLISH, department_memberships=())
        other_off_ctx = AuthenticatedUserContext(user_id=other_off_id, platform_role=PlatformRole.STAFF, is_active=True, preferred_language=PreferredLanguage.ENGLISH, department_memberships=(DepartmentMembershipSummary(department_id="D001", department_role=DepartmentRole.OFFICER),))
        other_sup_ctx = AuthenticatedUserContext(user_id=other_dept_sup_id, platform_role=PlatformRole.STAFF, is_active=True, preferred_language=PreferredLanguage.ENGLISH, department_memberships=(DepartmentMembershipSummary(department_id="D002", department_role=DepartmentRole.SUPERVISOR),))

        svc = EvidenceService(opener, storage=storage, settings=settings, clock=lambda: now)
        p_init = process_uploaded_image(raw_bytes=_jpg_bytes((200, 100, 50)), declared_mime_type="image/jpeg", original_filename="priv.jpg", settings=settings)

        # Regular grievance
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
                    title="Privacy matrix regular grievance",
                    description="Verifies cross-actor access matrix in PostgreSQL.",
                    original_language=PreferredLanguage.ENGLISH,
                    category_id="C001",
                    taluka_name="Hadgaon",
                ),
                idempotency_key=uuid.uuid4(),
            )
            gid = created.grievance_id
            wf = GrievanceWorkflowService(
                GrievanceWorkflowRepository(s),
                GrievanceRepository(s),
                CategoryRepository(s),
                DepartmentRepository(s),
                clock=lambda: now,
            )
            wf.assign_grievance(sup_ctx, gid, GrievanceAssignRequest(officer_membership_id=CI_MEMBERSHIP_ID, expected_version=1), idempotency_key=uuid.uuid4())

        up = svc.upload_citizen_attachment(citizen_ctx, gid, p_init, caption="Owner proof", idempotency_key=uuid.uuid4())
        att_id = up.attachment.attachment_id

        # Allowed: owner citizen, assigned officer, same-dept supervisor
        assert svc.get_attachment_access(citizen_ctx, att_id, variant=EvidenceVariant.THUMBNAIL).access_url
        assert svc.get_attachment_access(off1_ctx, att_id, variant=EvidenceVariant.THUMBNAIL).access_url
        assert svc.get_attachment_access(sup_ctx, att_id, variant=EvidenceVariant.THUMBNAIL).access_url

        # Denied: other citizen, unassigned officer, other-dept supervisor
        for denied_ctx in (other_cit_ctx, other_off_ctx, other_sup_ctx):
            with pytest.raises((GrievanceNotFoundError, EvidenceNotFoundError, EvidenceForbiddenError)):
                svc.get_attachment_access(denied_ctx, att_id, variant=EvidenceVariant.THUMBNAIL)

        # Sensitive grievance: find seeded sensitive category, authorize dept supervisor, verify staff restricted & AI empty
        with isolated.engine.connect() as conn:
            sens_row = conn.execute(
                text(
                    "SELECT category_id, responsible_department_id "
                    "FROM app.grievance_category_master "
                    "WHERE sensitive IS TRUE ORDER BY category_id LIMIT 1"
                )
            ).first()
            assert sens_row is not None
            sens_cat_id, sens_dept_id = str(sens_row[0]), str(sens_row[1])

        if sens_dept_id == "D001":
            sens_sup_ctx = sup_ctx
        else:
            sens_sup_id = uuid.uuid4()
            _seed_user_membership(
                isolated,
                user_id=sens_sup_id,
                email="sens-sup@example.invalid",
                display_name="Sensitive Dept Sup",
                department_id=sens_dept_id,
                department_role="SUPERVISOR",
            )
            sens_sup_ctx = AuthenticatedUserContext(
                user_id=sens_sup_id,
                platform_role=PlatformRole.STAFF,
                is_active=True,
                preferred_language=PreferredLanguage.ENGLISH,
                department_memberships=(DepartmentMembershipSummary(department_id=sens_dept_id, department_role=DepartmentRole.SUPERVISOR),),
            )

        with RtSession() as s:
            sens, _ = GrievanceService(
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
                    title="Privacy matrix sensitive grievance",
                    description="Sensitive grievance evidence must be blocked for staff and AI.",
                    original_language=PreferredLanguage.ENGLISH,
                    category_id=sens_cat_id,
                    taluka_name="Hadgaon",
                ),
                idempotency_key=uuid.uuid4(),
            )
            sgid = sens.grievance_id
        s_up = svc.upload_citizen_attachment(citizen_ctx, sgid, p_init, caption="Private sensitive photo", idempotency_key=uuid.uuid4())
        assert svc.get_attachment_access(citizen_ctx, s_up.attachment.attachment_id, variant=EvidenceVariant.FULL).access_url
        with pytest.raises(SensitiveEvidenceRestrictedError):
            svc.get_attachment_access(sens_sup_ctx, s_up.attachment.attachment_id, variant=EvidenceVariant.THUMBNAIL)
        assert svc.list_authorized_ai_evidence(sgid) == []
    finally:
        rt_engine.dispose()
