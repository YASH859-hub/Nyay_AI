"""Offline regression tests for Phase 6.3 FIX-02, FIX-03, FIX-04, FIX-05, E1 & E2."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from io import BytesIO
import uuid

from PIL import Image
import pytest
from sqlalchemy import select

from backend.app.core.config import Settings
from backend.app.models.grievance import Grievance
from backend.app.models.grievance_attachment import GrievanceAttachment, GrievanceAttachmentAudit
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
from backend.app.schemas.evidence import (
    AttachmentUploadStatus,
    EvidenceAuditEventType,
    EvidenceType,
    EvidenceVariant,
)
from backend.app.schemas.grievance import GrievanceCreateRequest
from backend.app.schemas.grievance_feedback import (
    GrievanceConfirmResolutionRequest,
    GrievanceDisputeResolutionRequest,
)
from backend.app.schemas.grievance_workflow import (
    GrievanceAssignRequest,
    GrievanceResolveRequest,
    GrievanceStartWorkRequest,
)
from backend.app.schemas.identity import DepartmentRole, PlatformRole, PreferredLanguage
from backend.app.services.evidence import EvidenceService
from backend.app.services.evidence_image_processing import process_uploaded_image
from backend.app.services.exceptions import (
    DuplicateEvidenceError,
    EvidenceQuotaExceededError,
    EvidenceStorageUnavailableError,
    IdempotencyConflictError,
    SensitiveEvidenceRestrictedError,
)
from backend.app.services.grievance import GrievanceService
from backend.app.services.grievance_feedback import GrievanceFeedbackService
from backend.app.services.grievance_workflow import GrievanceWorkflowService
from backend.app.storage.exceptions import (
    StorageConflictError,
    StorageObjectNotFoundError,
    StorageUnavailableError,
)
from backend.app.storage.memory import InMemoryEvidenceStorageAdapter
from backend.tests.test_evidence_service_and_api import _build_sqlite_env


def _img(color: tuple[int, int, int], *, settings: Settings):
    im = Image.new("RGB", (320, 240), color)
    buf = BytesIO()
    im.save(buf, format="JPEG", quality=88)
    return process_uploaded_image(
        raw_bytes=buf.getvalue(),
        declared_mime_type="image/jpeg",
        original_filename="test.jpg",
        settings=settings,
    )


def _ctxs(ids):
    c1 = AuthenticatedUserContext(
        user_id=ids["c1"],
        platform_role=PlatformRole.CITIZEN,
        is_active=True,
        preferred_language=PreferredLanguage.ENGLISH,
        department_memberships=(),
    )
    sup1 = AuthenticatedUserContext(
        user_id=ids["sup1"],
        platform_role=PlatformRole.STAFF,
        is_active=True,
        preferred_language=PreferredLanguage.ENGLISH,
        department_memberships=(DepartmentMembershipSummary(department_id="D001", department_role=DepartmentRole.SUPERVISOR),),
    )
    off1 = AuthenticatedUserContext(
        user_id=ids["off1"],
        platform_role=PlatformRole.STAFF,
        is_active=True,
        preferred_language=PreferredLanguage.ENGLISH,
        department_memberships=(DepartmentMembershipSummary(department_id="D001", department_role=DepartmentRole.OFFICER),),
    )
    return c1, sup1, off1


def _new_grievance(SessionLocal, c1_ctx, now, *, is_sensitive: bool = False) -> uuid.UUID:
    with SessionLocal() as s:
        created, _ = GrievanceService(
            GrievanceRepository(s),
            GrievanceEventRepository(s),
            ProfileRepository(s),
            CategoryRepository(s),
            DepartmentRepository(s),
            TalukaRepository(s),
            clock=lambda: now,
        ).submit_grievance(
            c1_ctx,
            GrievanceCreateRequest(
                title="Integrity retry regression case",
                description="Offline regression case for storage integrity, retry, lease, and cleanup.",
                original_language=PreferredLanguage.ENGLISH,
                category_id="C017" if is_sensitive else "C001",
                taluka_name="Hadgaon",
            ),
            idempotency_key=uuid.uuid4(),
        )
        return created.grievance_id


def test_fix02_retry_revalidates_quota_and_duplicates_without_self_conflict() -> None:
    engine, SessionLocal, opener_factory, ids = _build_sqlite_env()
    try:
        settings = Settings(
            _env_file=None,
            evidence_enabled=True,
            evidence_max_citizen_images=1,
            evidence_max_additional_images=1,
            evidence_max_resolution_images=1,
            evidence_max_dispute_images=1,
            evidence_max_reopen_images=1,
        )
        now = datetime(2026, 7, 2, 10, 0, tzinfo=UTC)
        storage = InMemoryEvidenceStorageAdapter()
        c1, sup1, off1 = _ctxs(ids)
        gid = _new_grievance(SessionLocal, c1, now)
        svc = EvidenceService(opener_factory(), storage=storage, settings=settings, clock=lambda: now)

        pa = _img((10, 20, 30), settings=settings)
        pb = _img((90, 80, 70), settings=settings)

        # Fail A -> upload B (fills quota=1) -> retry A fails with quota exceeded
        key_a = uuid.uuid4()
        storage.inject_failure("upload_object", StorageUnavailableError("outage"))
        with pytest.raises(EvidenceStorageUnavailableError):
            svc.upload_citizen_attachment(c1, gid, pa, idempotency_key=key_a)
        up_b = svc.upload_citizen_attachment(c1, gid, pb, idempotency_key=uuid.uuid4())
        with pytest.raises(EvidenceQuotaExceededError):
            svc.upload_citizen_attachment(c1, gid, pa, idempotency_key=key_a)

        # Delete B -> retry A succeeds (no self-quota or self-dup!)
        svc.delete_attachment(c1, up_b.attachment.attachment_id)
        ok_a = svc.upload_citizen_attachment(c1, gid, pa, idempotency_key=key_a)
        assert ok_a.attachment.upload_status == AttachmentUploadStatus.LINKED
        assert not ok_a.idempotent_replay

        # Replay returns idempotent_replay=True
        rep_a = svc.upload_citizen_attachment(c1, gid, pa, idempotency_key=key_a)
        assert rep_a.idempotent_replay is True

        # Assign & start work -> test CITIZEN_ADDITIONAL retry after duplicate
        with SessionLocal() as s:
            wf = GrievanceWorkflowService(
                GrievanceWorkflowRepository(s),
                GrievanceRepository(s),
                CategoryRepository(s),
                DepartmentRepository(s),
                clock=lambda: now,
            )
            wf.assign_grievance(sup1, gid, GrievanceAssignRequest(officer_membership_id=ids["off1_mem"], expected_version=1), idempotency_key=uuid.uuid4())
            wf.start_work(off1, gid, GrievanceStartWorkRequest(expected_version=2), idempotency_key=uuid.uuid4())

        p_add = _img((12, 130, 200), settings=settings)
        k_add = uuid.uuid4()
        storage.inject_failure("upload_object", StorageUnavailableError("add fail"))
        with pytest.raises(EvidenceStorageUnavailableError):
            svc.upload_citizen_attachment(c1, gid, p_add, idempotency_key=k_add)
        svc.upload_citizen_attachment(c1, gid, p_add, idempotency_key=uuid.uuid4())
        with pytest.raises(DuplicateEvidenceError):
            svc.upload_citizen_attachment(c1, gid, p_add, idempotency_key=k_add)

        # Resolve with officer evidence -> test CITIZEN_DISPUTE & CITIZEN_REOPEN retry quota
        p_res = _img((40, 200, 40), settings=settings)
        up_res = svc.upload_officer_resolution_evidence(off1, gid, p_res, expected_version=3, idempotency_key=uuid.uuid4())
        with SessionLocal() as s:
            wf = GrievanceWorkflowService(
                GrievanceWorkflowRepository(s),
                GrievanceRepository(s),
                CategoryRepository(s),
                DepartmentRepository(s),
                clock=lambda: now,
            )
            wf.resolve_grievance(
                off1,
                gid,
                GrievanceResolveRequest(
                    expected_version=3,
                    public_resolution_summary="Completed road repair with full compaction.",
                    resolution_attachment_ids=[up_res.attachment.attachment_id],
                ),
                idempotency_key=uuid.uuid4(),
            )
        res_id = svc.get_evidence_comparison(c1, gid).resolution_cycles[0].resolution_id

        p_d1 = _img((210, 50, 50), settings=settings)
        p_d2 = _img((220, 90, 20), settings=settings)
        k_d1 = uuid.uuid4()
        storage.inject_failure("upload_object", StorageUnavailableError("disp fail"))
        with pytest.raises(EvidenceStorageUnavailableError):
            svc.upload_citizen_attachment(c1, gid, p_d1, idempotency_key=k_d1)
        svc.upload_citizen_attachment(c1, gid, p_d2, idempotency_key=uuid.uuid4())
        with pytest.raises(EvidenceQuotaExceededError):
            svc.upload_citizen_attachment(c1, gid, p_d1, idempotency_key=k_d1)

        with SessionLocal() as s:
            GrievanceFeedbackService(
                GrievanceFeedbackRepository(s),
                GrievanceRepository(s),
                clock=lambda: now,
            ).confirm_resolution(
                c1,
                gid,
                GrievanceConfirmResolutionRequest(resolution_id=res_id, expected_version=4, rating=5),
                idempotency_key=uuid.uuid4(),
            )

        p_ro1 = _img((180, 40, 220), settings=settings)
        p_ro2 = _img((140, 40, 200), settings=settings)
        k_ro1 = uuid.uuid4()
        storage.inject_failure("upload_object", StorageUnavailableError("reop fail"))
        with pytest.raises(EvidenceStorageUnavailableError):
            svc.upload_citizen_attachment(c1, gid, p_ro1, idempotency_key=k_ro1)
        svc.upload_citizen_attachment(c1, gid, p_ro2, idempotency_key=uuid.uuid4())
        with pytest.raises(EvidenceQuotaExceededError):
            svc.upload_citizen_attachment(c1, gid, p_ro1, idempotency_key=k_ro1)
    finally:
        engine.dispose()


def test_fix03_active_lease_blocks_retry_delete_and_cleanup() -> None:
    engine, SessionLocal, opener_factory, ids = _build_sqlite_env()
    try:
        settings = Settings(_env_file=None, evidence_enabled=True, evidence_processing_lease_seconds=120)
        now = datetime(2026, 7, 2, 11, 0, tzinfo=UTC)
        storage = InMemoryEvidenceStorageAdapter()
        c1, _, _ = _ctxs(ids)
        gid = _new_grievance(SessionLocal, c1, now)
        svc = EvidenceService(opener_factory(), storage=storage, settings=settings, clock=lambda: now)
        p1 = _img((30, 60, 90), settings=settings)
        key = uuid.uuid4()

        # Fail once to create row, then simulate active lease in PENDING
        storage.inject_failure("upload_object", StorageUnavailableError("boom"))
        with pytest.raises(EvidenceStorageUnavailableError):
            svc.upload_citizen_attachment(c1, gid, p1, idempotency_key=key)

        with SessionLocal() as s:
            att = s.scalar(select(GrievanceAttachment).where(GrievanceAttachment.grievance_id == gid))
            assert att is not None
            att.upload_status = AttachmentUploadStatus.PENDING.value
            att.upload_attempt_id = uuid.uuid4()
            att.processing_lease_expires_at = now + timedelta(seconds=120)
            att.pending_expires_at = now - timedelta(seconds=10)
            att_id = att.id
            s.commit()

        # Retry, delete, and cleanup must all respect the active lease!
        with pytest.raises(IdempotencyConflictError):
            svc.upload_citizen_attachment(c1, gid, p1, idempotency_key=key)
        with pytest.raises(IdempotencyConflictError):
            svc.delete_attachment(c1, att_id)
        dry = svc.cleanup_expired_and_failed(confirm_delete=False)
        assert dry["candidates_found"] == 0
        assert dry["skipped_active"] == 1
    finally:
        engine.dispose()


def test_fix04_conflict_integrity_verification_never_deletes_corrupt_existing_object() -> None:
    engine, SessionLocal, opener_factory, ids = _build_sqlite_env()
    try:
        settings = Settings(_env_file=None, evidence_enabled=True)
        now = datetime(2026, 7, 2, 12, 0, tzinfo=UTC)
        c1, _, _ = _ctxs(ids)
        gid = _new_grievance(SessionLocal, c1, now)
        p1 = _img((55, 66, 77), settings=settings)

        class _ConflictStorage(InMemoryEvidenceStorageAdapter):
            def __init__(self, mode: str) -> None:
                super().__init__()
                self.mode = mode
                self.deleted_keys: list[str] = []

            def upload_object(self, *, bucket, object_key, content, content_type, upsert=False):
                if self.mode == "matching":
                    self._objects[(bucket, object_key)] = (bytes(content), content_type, "fake-etag")
                    raise StorageConflictError("exists matching")
                if self.mode == "corrupt":
                    self._objects[(bucket, object_key)] = (b"X" * len(content), content_type, "fake-etag")
                    raise StorageConflictError("exists corrupt")
                if self.mode == "wrong_size":
                    self._objects[(bucket, object_key)] = (content + b"extra", content_type, "fake-etag")
                    raise StorageConflictError("exists oversized")
                if self.mode == "unavailable":
                    raise StorageConflictError("exists unreadable")
                if self.mode == "missing_then_ok":
                    self.mode = "normal"
                    raise StorageConflictError("vanished")
                return super().upload_object(bucket=bucket, object_key=object_key, content=content, content_type=content_type, upsert=upsert)

            def download_object(self, *, bucket, object_key, max_bytes=None):
                if self.mode == "unavailable":
                    raise StorageUnavailableError("get 503")
                return super().download_object(bucket=bucket, object_key=object_key, max_bytes=max_bytes)

            def delete_object(self, *, bucket, object_key):
                self.deleted_keys.append(object_key)
                return super().delete_object(bucket=bucket, object_key=object_key)

        # 1. Corrupt same-size object -> fails closed with STORAGE_OBJECT_INTEGRITY_MISMATCH and NEVER deletes
        s_corrupt = _ConflictStorage("corrupt")
        svc_corrupt = EvidenceService(opener_factory(), storage=s_corrupt, settings=settings, clock=lambda: now)
        with pytest.raises(EvidenceStorageUnavailableError):
            svc_corrupt.upload_citizen_attachment(c1, gid, p1, idempotency_key=uuid.uuid4())
        assert s_corrupt.deleted_keys == []
        with SessionLocal() as s:
            att = s.scalar(select(GrievanceAttachment).where(GrievanceAttachment.grievance_id == gid))
            assert att is not None and att.failure_code == "STORAGE_OBJECT_INTEGRITY_MISMATCH"

        # 2. Oversized object -> fails closed without deleting
        gid2 = _new_grievance(SessionLocal, c1, now)
        s_size = _ConflictStorage("wrong_size")
        with pytest.raises(EvidenceStorageUnavailableError):
            EvidenceService(opener_factory(), storage=s_size, settings=settings, clock=lambda: now).upload_citizen_attachment(c1, gid2, p1, idempotency_key=uuid.uuid4())
        assert s_size.deleted_keys == []

        # 3. Unreadable download on conflict -> fails closed with STORAGE_INTEGRITY_CHECK_FAILED
        gid3 = _new_grievance(SessionLocal, c1, now)
        s_unavail = _ConflictStorage("unavailable")
        with pytest.raises(EvidenceStorageUnavailableError):
            EvidenceService(opener_factory(), storage=s_unavail, settings=settings, clock=lambda: now).upload_citizen_attachment(c1, gid3, p1, idempotency_key=uuid.uuid4())
        with SessionLocal() as s:
            att3 = s.scalar(select(GrievanceAttachment).where(GrievanceAttachment.grievance_id == gid3))
            assert att3 is not None and att3.failure_code == "STORAGE_INTEGRITY_CHECK_FAILED"

        # 4. Matching SHA-256 on conflict -> succeeds cleanly!
        gid4 = _new_grievance(SessionLocal, c1, now)
        s_match = _ConflictStorage("matching")
        res_match = EvidenceService(opener_factory(), storage=s_match, settings=settings, clock=lambda: now).upload_citizen_attachment(c1, gid4, p1, idempotency_key=uuid.uuid4())
        assert res_match.attachment.upload_status == AttachmentUploadStatus.LINKED

        # 5. Missing on conflict -> uploads cleanly once!
        gid5 = _new_grievance(SessionLocal, c1, now)
        s_miss = _ConflictStorage("missing_then_ok")
        res_miss = EvidenceService(opener_factory(), storage=s_miss, settings=settings, clock=lambda: now).upload_citizen_attachment(c1, gid5, p1, idempotency_key=uuid.uuid4())
        assert res_miss.attachment.upload_status == AttachmentUploadStatus.LINKED

        # 6. skip_storage_upload=True with corrupted stored object -> fails closed without deleting!
        gid6 = _new_grievance(SessionLocal, c1, now)
        mem6 = InMemoryEvidenceStorageAdapter()
        svc6 = EvidenceService(opener_factory(), storage=mem6, settings=settings, clock=lambda: now)
        k6 = uuid.uuid4()
        mem6.inject_failure("upload_object", StorageUnavailableError("fail"))
        with pytest.raises(EvidenceStorageUnavailableError):
            svc6.upload_citizen_attachment(c1, gid6, p1, idempotency_key=k6)
        with SessionLocal() as s:
            att6 = s.scalar(select(GrievanceAttachment).where(GrievanceAttachment.grievance_id == gid6))
            assert att6 is not None
            att6.storage_object_written = True
            att6.thumbnail_object_written = True
            ik6, tk6 = att6.storage_object_key, att6.thumbnail_object_key
            s.commit()
        mem6._objects[("grievance-evidence", ik6)] = (b"corrupted-bytes", "image/webp", "etag")
        mem6._objects[("grievance-evidence", tk6)] = (p1.thumbnail_bytes, "image/webp", "etag")
        with pytest.raises(EvidenceStorageUnavailableError):
            svc6.upload_citizen_attachment(c1, gid6, p1, idempotency_key=k6)
        assert mem6.object_exists(bucket="grievance-evidence", object_key=ik6)
    finally:
        engine.dispose()


def test_fix05_abandoned_ready_cleanup_and_partial_failure_recovery() -> None:
    engine, SessionLocal, opener_factory, ids = _build_sqlite_env()
    try:
        settings = Settings(_env_file=None, evidence_enabled=True, evidence_ready_retention_seconds=600)
        now = datetime(2026, 7, 2, 13, 0, tzinfo=UTC)
        storage = InMemoryEvidenceStorageAdapter()
        c1, sup1, off1 = _ctxs(ids)
        gid = _new_grievance(SessionLocal, c1, now)

        with SessionLocal() as s:
            wf = GrievanceWorkflowService(
                GrievanceWorkflowRepository(s),
                GrievanceRepository(s),
                CategoryRepository(s),
                DepartmentRepository(s),
                clock=lambda: now,
            )
            wf.assign_grievance(sup1, gid, GrievanceAssignRequest(officer_membership_id=ids["off1_mem"], expected_version=1), idempotency_key=uuid.uuid4())
            wf.start_work(off1, gid, GrievanceStartWorkRequest(expected_version=2), idempotency_key=uuid.uuid4())

        svc = EvidenceService(opener_factory(), storage=storage, settings=settings, clock=lambda: now)
        up = svc.upload_officer_resolution_evidence(off1, gid, _img((10, 120, 40), settings=settings), expected_version=3, idempotency_key=uuid.uuid4())
        att_id = up.attachment.attachment_id

        # Fresh READY is NOT cleaned
        assert svc.cleanup_expired_and_failed(confirm_delete=False)["candidates_found"] == 0

        # After retention: partial delete failure (thumb fails) leaves DELETE_PENDING with img flag false and ZERO CLEANUP_COMPLETED audit
        class _FailThumbOnceStorage(InMemoryEvidenceStorageAdapter):
            def __init__(self, base: InMemoryEvidenceStorageAdapter) -> None:
                super().__init__()
                self._objects = base._objects
                self.failed = False

            def delete_object(self, *, bucket, object_key):
                if not self.failed and object_key.endswith("thumbnail.webp"):
                    self.failed = True
                    raise StorageUnavailableError("thumb delete 503")
                return super().delete_object(bucket=bucket, object_key=object_key)

        wrap = _FailThumbOnceStorage(storage)
        later = EvidenceService(opener_factory(), storage=wrap, settings=settings, clock=lambda: now + timedelta(seconds=700))
        first = later.cleanup_expired_and_failed(confirm_delete=True)
        assert first["candidates_found"] == 1
        assert first["deleted_count"] == 0
        assert first["storage_errors"] == 1

        with SessionLocal() as s:
            att = s.get(GrievanceAttachment, att_id)
            assert att is not None
            assert att.upload_status == AttachmentUploadStatus.DELETE_PENDING.value
            assert att.storage_object_written is False
            assert att.thumbnail_object_written is True
            aud_cnt = s.query(GrievanceAttachmentAudit).filter_by(attachment_id=att_id, event_type=EvidenceAuditEventType.CLEANUP_COMPLETED.value).count()
            assert aud_cnt == 0

        # Second cleanup pass succeeds and writes exactly ONE CLEANUP_COMPLETED audit row
        second = later.cleanup_expired_and_failed(confirm_delete=True)
        assert second["deleted_count"] == 1
        assert second["storage_errors"] == 0
        third = later.cleanup_expired_and_failed(confirm_delete=True)
        assert third["candidates_found"] == 0
        with SessionLocal() as s:
            aud_cnt = s.query(GrievanceAttachmentAudit).filter_by(attachment_id=att_id, event_type=EvidenceAuditEventType.CLEANUP_COMPLETED.value).count()
            assert aud_cnt == 1
    finally:
        engine.dispose()


def test_e2_post_sign_sensitivity_revocation_blocks_url_release() -> None:
    engine, SessionLocal, opener_factory, ids = _build_sqlite_env()
    try:
        settings = Settings(_env_file=None, evidence_enabled=True)
        now = datetime(2026, 7, 2, 14, 0, tzinfo=UTC)
        c1, sup1, _ = _ctxs(ids)
        gid = _new_grievance(SessionLocal, c1, now)

        class _MutateSensitivityOnSignStorage(InMemoryEvidenceStorageAdapter):
            def create_signed_url(self, *, bucket, object_key, expires_in_seconds):
                url = super().create_signed_url(bucket=bucket, object_key=object_key, expires_in_seconds=expires_in_seconds)
                with SessionLocal() as s:
                    g = s.get(Grievance, gid)
                    assert g is not None
                    g.is_sensitive = True
                    g.auto_resolution_allowed = False
                    s.commit()
                return url

        storage = _MutateSensitivityOnSignStorage()
        svc = EvidenceService(opener_factory(), storage=storage, settings=settings, clock=lambda: now)
        up = svc.upload_citizen_attachment(c1, gid, _img((20, 40, 60), settings=settings), idempotency_key=uuid.uuid4())

        with pytest.raises(SensitiveEvidenceRestrictedError):
            svc.get_attachment_access(sup1, up.attachment.attachment_id, variant=EvidenceVariant.THUMBNAIL)

        with SessionLocal() as s:
            denied = s.query(GrievanceAttachmentAudit).filter_by(
                attachment_id=up.attachment.attachment_id,
                event_type=EvidenceAuditEventType.ACCESS_DENIED.value,
            ).count()
            issued = s.query(GrievanceAttachmentAudit).filter_by(
                attachment_id=up.attachment.attachment_id,
                event_type=EvidenceAuditEventType.SIGNED_ACCESS_ISSUED.value,
            ).count()
            assert denied == 1
            assert issued == 0
    finally:
        engine.dispose()
