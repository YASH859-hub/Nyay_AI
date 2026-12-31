"""Offline end-to-end tests for Phase 6.3 evidence service, RBAC, lifecycle, API & cleanup."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from io import BytesIO
import uuid

from fastapi.testclient import TestClient
from PIL import Image
import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.api.auth_dependencies import get_current_user
from backend.app.api.dependencies import get_reference_db, get_writable_db
from backend.app.api.v1 import evidence as evidence_api_mod
from backend.app.core.config import Settings
from backend.app.database.base import Base
from backend.app.main import app
from backend.app.models import (  # noqa: F401
    Department,
    DepartmentMembership,
    Grievance,
    GrievanceAssignment,
    GrievanceAttachment,
    GrievanceAttachmentAudit,
    GrievanceCategory,
    GrievanceEvent,
    GrievanceFeedback,
    GrievanceFeedbackRequest,
    GrievanceReopening,
    GrievanceResolution,
    GrievanceWorkflowAudit,
    GrievanceWorkflowRequest,
    NotificationCallbackReceipt,
    NotificationDelivery,
    NotificationDeliveryAttempt,
    NotificationOutbox,
    Profile,
    SlaAlertClaim,
    Taluka,
)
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
from backend.app.schemas.grievance_feedback import GrievanceConfirmResolutionRequest, GrievanceDisputeResolutionRequest, GrievanceReopenRequest
from backend.app.schemas.grievance_workflow import GrievanceAssignRequest, GrievanceReassignRequest, GrievanceResolveRequest, GrievanceStartWorkRequest
from backend.app.schemas.identity import DepartmentRole, PlatformRole, PreferredLanguage
from backend.app.services.evidence import EvidenceService
from backend.app.services.exceptions import (
    DuplicateEvidenceError,
    EvidenceFeatureDisabledError,
    EvidenceForbiddenError,
    EvidenceNotFoundError,
    EvidenceQuotaExceededError,
    EvidenceStorageUnavailableError,
    GrievanceNotFoundError,
    IdempotencyConflictError,
    InvalidEvidenceAssociationError,
    SensitiveEvidenceRestrictedError,
)
from backend.app.services.grievance import GrievanceService
from backend.app.services.grievance_feedback import GrievanceFeedbackService
from backend.app.services.grievance_workflow import GrievanceWorkflowService
from backend.app.services.notification_outbox import NotificationOutboxService
from backend.app.storage.exceptions import StorageUnavailableError
from backend.app.storage.memory import InMemoryEvidenceStorageAdapter


def _build_sqlite_env():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        execution_options={"schema_translate_map": {"app": None}},
    )

    @event.listens_for(engine, "connect")
    def _fk_on(dbapi_conn, _):
        dbapi_conn.create_function("btrim", 1, lambda v: v.strip() if v is not None else None)
        dbapi_conn.create_function("gen_random_uuid", 0, lambda: uuid.uuid4().hex)
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    Base.metadata.create_all(
        engine,
        tables=[
            Taluka.__table__,
            Department.__table__,
            GrievanceCategory.__table__,
            Profile.__table__,
            DepartmentMembership.__table__,
            Grievance.__table__,
            GrievanceEvent.__table__,
            GrievanceAssignment.__table__,
            GrievanceResolution.__table__,
            GrievanceWorkflowAudit.__table__,
            GrievanceWorkflowRequest.__table__,
            GrievanceFeedback.__table__,
            GrievanceFeedbackRequest.__table__,
            GrievanceReopening.__table__,
            NotificationOutbox.__table__,
            NotificationDelivery.__table__,
            NotificationDeliveryAttempt.__table__,
            NotificationCallbackReceipt.__table__,
            SlaAlertClaim.__table__,
            GrievanceAttachment.__table__,
            GrievanceAttachmentAudit.__table__,
        ],
    )
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)

    citizen1_id = uuid.uuid4()
    citizen2_id = uuid.uuid4()
    inactive_cit_id = uuid.uuid4()
    sup1_id = uuid.uuid4()
    off1_id = uuid.uuid4()
    off2_id = uuid.uuid4()
    sup_other_id = uuid.uuid4()
    sup1_mem = uuid.uuid4()
    off1_mem = uuid.uuid4()
    off2_mem = uuid.uuid4()
    sup_other_mem = uuid.uuid4()

    with SessionLocal() as s:
        s.add_all(
            [
                Taluka(name="Hadgaon"),
                Department(
                    department_id="D001",
                    department_name="Public Works Department",
                    service_scope="Roads",
                    jurisdiction_type="District-wide",
                    jurisdiction_mapping="All 1 talukas: Hadgaon",
                    is_real_contact=False,
                ),
                Department(
                    department_id="D017",
                    department_name="Women Support Cell",
                    service_scope="Safety",
                    jurisdiction_type="District-wide",
                    jurisdiction_mapping="All 1 talukas: Hadgaon",
                    is_real_contact=False,
                ),
                GrievanceCategory(
                    category_id="C001",
                    category="Roads",
                    subcategory="Potholes",
                    responsible_department_id="D001",
                    responsible_department="Public Works Department",
                    default_assignee="Duty Officer",
                    sla_days=5,
                    sensitive=False,
                    identity_hiding=False,
                    default_priority="HIGH",
                    auto_resolution_allowed=True,
                    policy_note="Standard",
                ),
                GrievanceCategory(
                    category_id="C017",
                    category="Women Welfare",
                    subcategory="Safety",
                    responsible_department_id="D017",
                    responsible_department="Women Support Cell",
                    default_assignee="Cell Officer",
                    sla_days=1,
                    sensitive=True,
                    identity_hiding=True,
                    default_priority="CRITICAL",
                    auto_resolution_allowed=False,
                    policy_note="Sensitive",
                ),
                Profile(id=citizen1_id, display_name="Citizen One", taluka_name="Hadgaon", preferred_language="mr", platform_role="CITIZEN", is_active=True),
                Profile(id=citizen2_id, display_name="Citizen Two", taluka_name="Hadgaon", preferred_language="en", platform_role="CITIZEN", is_active=True),
                Profile(id=inactive_cit_id, display_name="Inactive Citizen", taluka_name="Hadgaon", preferred_language="en", platform_role="CITIZEN", is_active=False),
                Profile(id=sup1_id, display_name="Sup One", taluka_name="Hadgaon", preferred_language="en", platform_role="STAFF", is_active=True),
                Profile(id=off1_id, display_name="Off One", taluka_name="Hadgaon", preferred_language="en", platform_role="STAFF", is_active=True),
                Profile(id=off2_id, display_name="Off Two", taluka_name="Hadgaon", preferred_language="en", platform_role="STAFF", is_active=True),
                Profile(id=sup_other_id, display_name="Other Sup", taluka_name="Hadgaon", preferred_language="en", platform_role="STAFF", is_active=True),
                DepartmentMembership(id=sup1_mem, user_id=sup1_id, department_id="D001", department_role="SUPERVISOR", is_active=True),
                DepartmentMembership(id=off1_mem, user_id=off1_id, department_id="D001", department_role="OFFICER", is_active=True),
                DepartmentMembership(id=off2_mem, user_id=off2_id, department_id="D001", department_role="OFFICER", is_active=True),
                DepartmentMembership(id=sup_other_mem, user_id=sup_other_id, department_id="D017", department_role="SUPERVISOR", is_active=True),
            ]
        )
        s.commit()

    def opener():
        @contextmanager
        def _ctx():
            sess = SessionLocal()
            try:
                yield sess
            except BaseException:
                sess.rollback()
                raise
            finally:
                sess.close()
        return _ctx

    ids = {
        "c1": citizen1_id,
        "c2": citizen2_id,
        "c_inactive": inactive_cit_id,
        "sup1": sup1_id,
        "sup1_mem": sup1_mem,
        "off1": off1_id,
        "off1_mem": off1_mem,
        "off2": off2_id,
        "off2_mem": off2_mem,
        "sup_other": sup_other_id,
        "sup_other_mem": sup_other_mem,
    }
    return engine, SessionLocal, opener, ids


def _ctx_citizen(uid: uuid.UUID, *, active: bool = True) -> AuthenticatedUserContext:
    return AuthenticatedUserContext(
        user_id=uid,
        platform_role=PlatformRole.CITIZEN,
        is_active=active,
        preferred_language=PreferredLanguage.ENGLISH,
        department_memberships=(),
    )


def _ctx_staff(uid: uuid.UUID, dept_id: str, role: DepartmentRole, mem_id: uuid.UUID) -> AuthenticatedUserContext:
    del mem_id
    return AuthenticatedUserContext(
        user_id=uid,
        platform_role=PlatformRole.STAFF,
        is_active=True,
        preferred_language=PreferredLanguage.ENGLISH,
        department_memberships=(DepartmentMembershipSummary(department_id=dept_id, department_role=role),),
    )


def _sample_jpg(color: tuple[int, int, int] = (20, 120, 200)) -> bytes:
    img = Image.new("RGB", (300, 200), color)
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def test_full_evidence_lifecycle_rbac_privacy_notification_and_workflow_atomicity(
    monkeypatch,
) -> None:
    engine, SessionLocal, opener_factory, ids = _build_sqlite_env()
    try:
        storage = InMemoryEvidenceStorageAdapter()
        settings = Settings(
            _env_file=None,
            evidence_enabled=True,
            notifications_enabled=True,
            n8n_base_url="http://n8n:5678",
            n8n_event_secret="ev-test-secret",
            n8n_callback_secret="cb-test-secret",
        )
        now = datetime(2026, 6, 1, 10, 0, tzinfo=UTC)
        c1_ctx = _ctx_citizen(ids["c1"])
        c2_ctx = _ctx_citizen(ids["c2"])
        sup1_ctx = _ctx_staff(ids["sup1"], "D001", DepartmentRole.SUPERVISOR, ids["sup1_mem"])
        off1_ctx = _ctx_staff(ids["off1"], "D001", DepartmentRole.OFFICER, ids["off1_mem"])
        off2_ctx = _ctx_staff(ids["off2"], "D001", DepartmentRole.OFFICER, ids["off2_mem"])
        sup_other_ctx = _ctx_staff(ids["sup_other"], "D017", DepartmentRole.SUPERVISOR, ids["sup_other_mem"])

        # 1. Citizen creates regular grievance (text-only remains untouched)
        with SessionLocal() as s:
            g_svc = GrievanceService(
                GrievanceRepository(s),
                GrievanceEventRepository(s),
                ProfileRepository(s),
                CategoryRepository(s),
                DepartmentRepository(s),
                TalukaRepository(s),
                notification_outbox=NotificationOutboxService(s, enabled=True, settings=settings, clock=lambda: now),
                clock=lambda: now,
            )
            receipt, _ = g_svc.submit_grievance(
                c1_ctx,
                GrievanceCreateRequest(
                    title="Deep pothole near bus stand",
                    description="Road surface broken for 50 meters causing accidents.",
                    original_language=PreferredLanguage.ENGLISH,
                    category_id="C001",
                    taluka_name="Hadgaon",
                ),
                idempotency_key=uuid.uuid4(),
            )
            gid = receipt.grievance_id

        ev_svc = EvidenceService(opener_factory(), storage=storage, settings=settings, clock=lambda: now)
        from backend.app.services.evidence_image_processing import process_uploaded_image

        p1 = process_uploaded_image(raw_bytes=_sample_jpg((200, 30, 30)), declared_mime_type="image/jpeg", original_filename="c1.jpg", settings=settings)
        idem1 = uuid.uuid4()
        up1 = ev_svc.upload_citizen_attachment(c1_ctx, gid, p1, caption="Initial pothole photo", idempotency_key=idem1)
        assert up1.attachment.evidence_type == EvidenceType.CITIZEN_INITIAL
        assert up1.attachment.upload_status == AttachmentUploadStatus.LINKED

        # Idempotent replay
        replay = ev_svc.upload_citizen_attachment(c1_ctx, gid, p1, caption="Initial pothole photo", idempotency_key=idem1)
        assert replay.idempotent_replay is True and replay.attachment.attachment_id == up1.attachment.attachment_id

        # Same key + different photo -> 409 conflict
        p_diff = process_uploaded_image(raw_bytes=_sample_jpg((10, 10, 10)), declared_mime_type="image/jpeg", original_filename="d.jpg", settings=settings)
        with pytest.raises(IdempotencyConflictError):
            ev_svc.upload_citizen_attachment(c1_ctx, gid, p_diff, caption="Initial pothole photo", idempotency_key=idem1)

        # Duplicate normalized image under new key -> 409 DuplicateEvidenceError
        with pytest.raises(DuplicateEvidenceError):
            ev_svc.upload_citizen_attachment(c1_ctx, gid, p1, caption="Duplicate", idempotency_key=uuid.uuid4())

        # RBAC: Different citizen 404, wrong dept supervisor 404, unassigned officer 404
        with pytest.raises(GrievanceNotFoundError):
            ev_svc.get_attachment_access(c2_ctx, up1.attachment.attachment_id, variant=EvidenceVariant.FULL)
        with pytest.raises(GrievanceNotFoundError):
            ev_svc.get_attachment_access(sup_other_ctx, up1.attachment.attachment_id, variant=EvidenceVariant.FULL)
        with pytest.raises(GrievanceNotFoundError):
            ev_svc.get_attachment_access(off1_ctx, up1.attachment.attachment_id, variant=EvidenceVariant.FULL)

        # Supervisor assigns off1 -> off1 can view, off2 cannot; reassign to off2 -> off1 revoked!
        with SessionLocal() as s:
            wf_svc = GrievanceWorkflowService(
                GrievanceWorkflowRepository(s),
                GrievanceRepository(s),
                CategoryRepository(s),
                DepartmentRepository(s),
                clock=lambda: now,
                notification_outbox=NotificationOutboxService(s, enabled=True, settings=settings, clock=lambda: now),
            )
            wf_svc.assign_grievance(sup1_ctx, gid, GrievanceAssignRequest(officer_membership_id=ids["off1_mem"], expected_version=1), idempotency_key=uuid.uuid4())
            assert ev_svc.get_attachment_access(off1_ctx, up1.attachment.attachment_id, variant=EvidenceVariant.THUMBNAIL).variant == EvidenceVariant.THUMBNAIL
            wf_svc.reassign_grievance(sup1_ctx, gid, GrievanceReassignRequest(officer_membership_id=ids["off2_mem"], expected_version=2, reason="Reassigned to field inspection officer"), idempotency_key=uuid.uuid4())
            with pytest.raises(GrievanceNotFoundError):
                ev_svc.get_attachment_access(off1_ctx, up1.attachment.attachment_id, variant=EvidenceVariant.THUMBNAIL)
            wf_svc.start_work(off2_ctx, gid, GrievanceStartWorkRequest(expected_version=3), idempotency_key=uuid.uuid4())

        # Officer 2 uploads prepared resolution evidence -> invisible/inaccessible to citizen until /resolve!
        p_res = process_uploaded_image(raw_bytes=_sample_jpg((30, 200, 30)), declared_mime_type="image/jpeg", original_filename="repaired.jpg", settings=settings)
        res_ev = ev_svc.upload_officer_resolution_evidence(
            off2_ctx,
            gid,
            p_res,
            expected_version=4,
            caption="Repaired road inspected",
            idempotency_key=uuid.uuid4(),
        )
        assert res_ev.attachment.upload_status == AttachmentUploadStatus.READY
        with pytest.raises(EvidenceForbiddenError):
            ev_svc.get_attachment_access(c1_ctx, res_ev.attachment.attachment_id, variant=EvidenceVariant.FULL)

        # Cross-attachment invalid association (citizen initial id in resolution) rolls back resolve atomically!
        with SessionLocal() as s:
            wf_svc = GrievanceWorkflowService(
                GrievanceWorkflowRepository(s),
                GrievanceRepository(s),
                CategoryRepository(s),
                DepartmentRepository(s),
                clock=lambda: now,
                notification_outbox=NotificationOutboxService(s, enabled=True, settings=settings, clock=lambda: now),
            )
            with pytest.raises(InvalidEvidenceAssociationError):
                wf_svc.resolve_grievance(
                    off2_ctx,
                    gid,
                    GrievanceResolveRequest(
                        expected_version=4,
                        public_resolution_summary="Road repaired cleanly and inspected on site.",
                        resolution_attachment_ids=[up1.attachment.attachment_id],
                    ),
                    idempotency_key=uuid.uuid4(),
                )
            # Duplicate attachment IDs rejected cleanly
            with pytest.raises(InvalidEvidenceAssociationError):
                wf_svc.resolve_grievance(
                    off2_ctx,
                    gid,
                    GrievanceResolveRequest(
                        expected_version=4,
                        public_resolution_summary="Road repaired cleanly and inspected on site.",
                        resolution_attachment_ids=[res_ev.attachment.attachment_id, res_ev.attachment.attachment_id],
                    ),
                    idempotency_key=uuid.uuid4(),
                )
            res_out = wf_svc.resolve_grievance(
                off2_ctx,
                gid,
                GrievanceResolveRequest(
                    expected_version=4,
                    public_resolution_summary="Road repaired cleanly and inspected on site.",
                    internal_resolution_notes="Synthetic note: repair inspected at the location.",
                    resolution_attachment_ids=[res_ev.attachment.attachment_id],
                ),
                idempotency_key=uuid.uuid4(),
            )
            assert res_out.status == GrievanceStatus.RESOLVED

        # Citizen can now view & compare resolution evidence, and cannot delete linked resolution evidence
        with pytest.raises(EvidenceForbiddenError):
            ev_svc.delete_attachment(off2_ctx, res_ev.attachment.attachment_id)
        with pytest.raises(EvidenceForbiddenError):
            ev_svc.delete_attachment(c1_ctx, up1.attachment.attachment_id)

        comp1 = ev_svc.get_evidence_comparison(c1_ctx, gid)
        assert len(comp1.original_evidence) == 1
        assert len(comp1.resolution_cycles) == 1
        assert len(comp1.resolution_cycles[0].resolution_evidence) == 1
        assert "Synthetic note: repair inspected at the location." not in comp1.model_dump_json()
        assessments = ev_svc.assess_grievance_evidence(sup1_ctx, gid)
        assert len(assessments) == 1
        assert assessments[0].before_attachment_id == up1.attachment.attachment_id
        assert assessments[0].after_attachment_id == res_ev.attachment.attachment_id
        assert assessments[0].officer_note == "Synthetic note: repair inspected at the location."
        assert assessments[0].result.repair_proven is False

        def _override_reference_db():
            s = SessionLocal()
            try:
                yield s
            except BaseException:
                s.rollback()
                raise
            finally:
                s.close()

        try:
            app.dependency_overrides[get_current_user] = lambda: sup1_ctx
            app.dependency_overrides[get_reference_db] = _override_reference_db
            app.dependency_overrides[evidence_api_mod.get_evidence_storage] = lambda: storage
            monkeypatch.setattr(evidence_api_mod, "get_settings", lambda: settings)

            with TestClient(app) as client:
                assessment_resp = client.get(
                    f"/api/v1/staff/grievances/{gid}/evidence-assessment"
                )
            assert assessment_resp.status_code == 200
            assessment_body = assessment_resp.json()
            assert assessment_body["grievance_id"] == str(gid)
            assert len(assessment_body["pairs"]) == 1
            pair = assessment_body["pairs"][0]
            assert pair["before_attachment_id"] == str(up1.attachment.attachment_id)
            assert pair["after_attachment_id"] == str(res_ev.attachment.attachment_id)
            assert pair["repair_proven"] is False
            assert pair["officer_note"] == "Synthetic note: repair inspected at the location."
        finally:
            app.dependency_overrides.clear()

        res_id = comp1.resolution_cycles[0].resolution_id

        # Citizen uploads dispute evidence -> links atomically in /dispute -> preserves cycle history
        p_disp = process_uploaded_image(raw_bytes=_sample_jpg((240, 120, 0)), declared_mime_type="image/jpeg", original_filename="still_broken.jpg", settings=settings)
        disp_ev = ev_svc.upload_citizen_attachment(c1_ctx, gid, p_disp, caption="Still leaking after rain", idempotency_key=uuid.uuid4())
        assert disp_ev.attachment.evidence_type == EvidenceType.CITIZEN_DISPUTE
        assert disp_ev.attachment.upload_status == AttachmentUploadStatus.READY

        with SessionLocal() as s:
            fb_svc = GrievanceFeedbackService(
                GrievanceFeedbackRepository(s),
                GrievanceRepository(s),
                clock=lambda: now,
                notification_outbox=NotificationOutboxService(s, enabled=True, settings=settings, clock=lambda: now),
            )
            disp_res = fb_svc.dispute_resolution(
                c1_ctx,
                gid,
                GrievanceDisputeResolutionRequest(
                    resolution_id=res_id,
                    expected_version=5,
                    reason="Pothole reopened within 2 hours of rain.",
                    dispute_attachment_ids=[disp_ev.attachment.attachment_id],
                ),
                idempotency_key=uuid.uuid4(),
            )
            assert disp_res.status == GrievanceStatus.REOPENED

        comp2 = ev_svc.get_evidence_comparison(c1_ctx, gid)
        assert len(comp2.resolution_cycles[0].dispute_evidence) == 1

        # Verify ZERO storage keys or signed URLs in NotificationOutbox payloads (Section J4)
        with SessionLocal() as s:
            outboxes = s.scalars(select(NotificationOutbox)).all()
            assert len(outboxes) >= 3
            for ob in outboxes:
                assert "grievance-evidence" not in ob.action_key and "sign/" not in ob.action_key

        # Future AI read projection excludes sensitive and exposes non-sensitive LINKED items cleanly
        ai_items = ev_svc.list_authorized_ai_evidence(gid)
        assert len(ai_items) == 3
    finally:
        engine.dispose()


def test_sensitive_grievance_evidence_restricted_for_staff_and_storage_failure_recovery() -> None:
    engine, SessionLocal, opener_factory, ids = _build_sqlite_env()
    try:
        storage = InMemoryEvidenceStorageAdapter()
        settings = Settings(_env_file=None, evidence_enabled=True, evidence_max_citizen_images=2)
        now = datetime(2026, 6, 1, 10, 0, tzinfo=UTC)
        c1_ctx = _ctx_citizen(ids["c1"])
        sup_other_ctx = _ctx_staff(ids["sup_other"], "D017", DepartmentRole.SUPERVISOR, ids["sup_other_mem"])

        with SessionLocal() as s:
            g_svc = GrievanceService(
                GrievanceRepository(s),
                GrievanceEventRepository(s),
                ProfileRepository(s),
                CategoryRepository(s),
                DepartmentRepository(s),
                TalukaRepository(s),
                clock=lambda: now,
            )
            sens, _ = g_svc.submit_grievance(
                c1_ctx,
                GrievanceCreateRequest(
                    title="Confidential safety report",
                    description="Sensitive grievance needing privacy protection.",
                    original_language=PreferredLanguage.ENGLISH,
                    category_id="C017",
                    taluka_name="Hadgaon",
                ),
                idempotency_key=uuid.uuid4(),
            )
            gid = sens.grievance_id

        ev_svc = EvidenceService(opener_factory(), storage=storage, settings=settings, clock=lambda: now)
        from backend.app.services.evidence_image_processing import process_uploaded_image

        # Inject transient storage failure, verify safe failure & retry recovery
        p1 = process_uploaded_image(raw_bytes=_sample_jpg((100, 50, 200)), declared_mime_type="image/jpeg", original_filename="s1.jpg", settings=settings)
        idem = uuid.uuid4()
        storage.inject_failure("upload_object", StorageUnavailableError("transient timeout"))
        with pytest.raises(EvidenceStorageUnavailableError):
            ev_svc.upload_citizen_attachment(c1_ctx, gid, p1, caption="Private evidence", idempotency_key=idem)

        # Retry succeeds with same Idempotency-Key
        recovered = ev_svc.upload_citizen_attachment(c1_ctx, gid, p1, caption="Private evidence", idempotency_key=idem)
        assert recovered.attachment.upload_status == AttachmentUploadStatus.LINKED

        # Quota limit enforced (max 2)
        p2 = process_uploaded_image(raw_bytes=_sample_jpg((120, 60, 210)), declared_mime_type="image/jpeg", original_filename="s2.jpg", settings=settings)
        ev_svc.upload_citizen_attachment(c1_ctx, gid, p2, idempotency_key=uuid.uuid4())
        p3 = process_uploaded_image(raw_bytes=_sample_jpg((140, 70, 220)), declared_mime_type="image/jpeg", original_filename="s3.jpg", settings=settings)
        with pytest.raises(EvidenceQuotaExceededError):
            ev_svc.upload_citizen_attachment(c1_ctx, gid, p3, idempotency_key=uuid.uuid4())

        # Sensitive grievance staff listing masks caption/thumbnail and signed access fails closed with 403 + audit
        from backend.app.schemas.common import PaginationParams

        staff_list = ev_svc.list_grievance_attachments(sup_other_ctx, gid, pagination=PaginationParams(page=1, page_size=20))
        assert len(staff_list.items) == 2
        assert all(item.caption is None and item.restricted_by_privacy and not item.access_allowed for item in staff_list.items)

        with pytest.raises(SensitiveEvidenceRestrictedError):
            ev_svc.get_attachment_access(sup_other_ctx, recovered.attachment.attachment_id, variant=EvidenceVariant.THUMBNAIL)

        with SessionLocal() as s:
            denied_audits = s.scalars(
                select(GrievanceAttachmentAudit).where(GrievanceAttachmentAudit.event_type == "ACCESS_DENIED")
            ).all()
            assert len(denied_audits) == 1

        # Future AI evidence returns empty list for sensitive grievances!
        assert ev_svc.list_authorized_ai_evidence(gid) == []

        # Authorized initial deletion while SUBMITTED removes storage objects & marks DELETED
        del_res = ev_svc.delete_attachment(c1_ctx, recovered.attachment.attachment_id)
        assert del_res.upload_status == AttachmentUploadStatus.DELETED
        with pytest.raises(EvidenceNotFoundError):
            ev_svc.get_attachment_access(c1_ctx, recovered.attachment.attachment_id, variant=EvidenceVariant.FULL)
    finally:
        engine.dispose()


def test_evidence_api_endpoints_disabled_and_enabled_fastapi_roundtrip(monkeypatch) -> None:
    engine, SessionLocal, _, ids = _build_sqlite_env()
    storage = InMemoryEvidenceStorageAdapter()
    c1_ctx = _ctx_citizen(ids["c1"])
    sup1_ctx = _ctx_staff(ids["sup1"], "D001", DepartmentRole.SUPERVISOR, ids["sup1_mem"])

    def _override_db():
        s = SessionLocal()
        try:
            yield s
        except BaseException:
            s.rollback()
            raise
        finally:
            s.close()

    with SessionLocal() as s:
        g_svc = GrievanceService(
            GrievanceRepository(s),
            GrievanceEventRepository(s),
            ProfileRepository(s),
            CategoryRepository(s),
            DepartmentRepository(s),
            TalukaRepository(s),
        )
        grv, _ = g_svc.submit_grievance(
            c1_ctx,
            GrievanceCreateRequest(
                title="HTTP API multipart test grievance",
                description="Testing FastAPI multipart upload, access signed URL, and comparison.",
                original_language=PreferredLanguage.ENGLISH,
                category_id="C001",
                taluka_name="Hadgaon",
            ),
            idempotency_key=uuid.uuid4(),
        )
        gid = grv.grievance_id

    try:
        app.dependency_overrides[get_current_user] = lambda: c1_ctx
        app.dependency_overrides[get_writable_db] = _override_db
        app.dependency_overrides[get_reference_db] = _override_db
        app.dependency_overrides[evidence_api_mod.get_evidence_storage] = lambda: storage

        with TestClient(app) as client:
            # 1. Feature disabled -> clean HTTP 503
            monkeypatch.setattr(
                evidence_api_mod,
                "get_settings",
                lambda: Settings(_env_file=None, evidence_enabled=False),
            )
            disabled_resp = client.post(
                f"/api/v1/grievances/{gid}/attachments",
                headers={"Idempotency-Key": str(uuid.uuid4())},
                files={"file": ("pothole.jpg", _sample_jpg(), "image/jpeg")},
            )
            assert disabled_resp.status_code == 503

            # 2. Feature enabled -> HTTP 201 + 200 idempotent replay + signed URL + delete
            monkeypatch.setattr(
                evidence_api_mod,
                "get_settings",
                lambda: Settings(_env_file=None, evidence_enabled=True),
            )
            idem_key = str(uuid.uuid4())
            up_resp = client.post(
                f"/api/v1/grievances/{gid}/attachments",
                headers={"Idempotency-Key": idem_key},
                data={"caption": "रस्त्यावरील खड्डा"},
                files={"file": ("pothole.jpg", _sample_jpg(), "image/jpeg")},
            )
            assert up_resp.status_code == 201
            body = up_resp.json()
            assert "storage_object_key" not in body and "thumbnail_object_key" not in body
            att_id = body["attachment_id"]

            replay_resp = client.post(
                f"/api/v1/grievances/{gid}/attachments",
                headers={"Idempotency-Key": idem_key},
                data={"caption": "रस्त्यावरील खड्डा"},
                files={"file": ("pothole.jpg", _sample_jpg(), "image/jpeg")},
            )
            assert replay_resp.status_code == 200
            assert replay_resp.headers.get("Idempotency-Replayed") == "true"

            acc_resp = client.get(f"/api/v1/attachments/{att_id}/access", params={"variant": "thumbnail"})
            assert acc_resp.status_code == 200
            assert "private" in acc_resp.headers["cache-control"] and "no-store" in acc_resp.headers["cache-control"]
            assert acc_resp.json()["expires_in_seconds"] == 120

            comp_resp = client.get(f"/api/v1/grievances/{gid}/evidence-comparison")
            assert comp_resp.status_code == 200
            assert len(comp_resp.json()["original_evidence"]) == 1

            app.dependency_overrides[get_current_user] = lambda: sup1_ctx
            assessment_resp = client.get(
                f"/api/v1/staff/grievances/{gid}/evidence-assessment"
            )
            assert assessment_resp.status_code == 200
            assert assessment_resp.json()["grievance_id"] == str(gid)
            assert assessment_resp.json()["pairs"] == []
            app.dependency_overrides[get_current_user] = lambda: c1_ctx

            del_resp = client.delete(f"/api/v1/attachments/{att_id}")
            assert del_resp.status_code == 200 and del_resp.json()["upload_status"] == "DELETED"
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
